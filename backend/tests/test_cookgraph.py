"""Procedural graph construction, queries, round trips, and extraction handoff."""

import json
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal

import networkx as nx
import pytest

from app.agents import ExtractionService
from app.agents.contracts import ExtractedClaim, ExtractionOutcome
from app.processing.alignment import AlignmentResult
from app.processing.evidence import ClarificationCandidate
from app.processing.graph import ProceduralCookGraph, build_cookgraph
from app.processing.orchestration import ProcessingFailure, ProcessingOutcome
from app.processing.transcription import TranscriptionResult
from app.schemas import AlignedEvent, EvidenceReference, ProcessingJob, Quantity, SpeechEvent


def test_production_imports_resolve_to_the_integrated_cookgraph_package():
    import app.api.workflow as workflow
    import app.processing.clarification.service as clarification
    import app.processing.graph as graph
    import app.processing.verification.service as verification
    import app.storage.publication as publication

    package_path = Path(graph.__file__).parent
    assert graph.build_cookgraph.__module__ == "app.processing.graph.builder"
    assert graph.CookGraphDocument.__module__ == "app.processing.graph.contracts"
    assert graph.ProceduralCookGraph.__module__ == "app.processing.graph.queries"
    assert not (package_path / "cookgraph.py").exists()
    assert clarification.build_cookgraph is graph.build_cookgraph
    assert publication.build_cookgraph is graph.build_cookgraph
    assert verification.ProceduralCookGraph is graph.ProceduralCookGraph
    assert workflow.ExtractionService is ExtractionService


def _claim(key, kind, text=None, links=(), *, time=0.5, basis="stated", quantity=None, gap_kind=None):
    ref = EvidenceReference(
        id=f"ref-{key}", source_id="video-1", source_kind="visual" if basis == "observed" else "speech",
        start_seconds=time, end_seconds=time + 0.25, uri=f"s3://family-private/evidence/{key}",
        excerpt=text or key,
    )
    return ExtractedClaim(
        id=key, kind=kind, basis=basis, source_text=text or key, related_claim_ids=list(links),
        evidence_ids=[ref.id], evidence=[ref], source_event_ids=[f"event-{key}"],
        start_seconds=time, end_seconds=time + 0.25, quantity=quantity, gap_kind=gap_kind,
    )


@pytest.fixture
def draft():
    claims = [
        _claim("onion", "ingredient"),
        _claim("salt", "ingredient"),
        _claim("salt-qty", "quantity", "andaaz se", ["salt"],
               basis="unresolved", quantity=Quantity(source_text="andaaz se")),
        _claim("onion-qty", "quantity", "2 onions", ["onion"],
               quantity=Quantity(amount=Decimal(2), qualifier="exact", source_text="2 onions")),
        _claim("raw", "ingredient_state", "raw onions", ["onion"], basis="observed", time=0.625),
        _claim("soft", "ingredient_state", "soft onions", ["onion"], basis="observed", time=7.125),
        _claim("spoon", "utensil"),
        _claim("prep", "action", "chop", ["onion"]),
        _claim("stir-first", "action", "stir", ["spoon"], time=3.25),
        _claim("stir-again", "action", "stir", time=9.5),
        _claim("toast", "action", "toast spices"),
        _claim("hold", "action", "hold the heat"),
        _claim("finish", "action", "take off the heat"),
        _claim("use-spoon", "utensil_use", "stir with the spoon", ["spoon", "stir-first"]),
        _claim("soften", "state_transition", "onions soften", ["raw", "soft", "stir-first"], basis="inferred"),
        _claim("order-prep", "action_dependency", "after chopping", ["prep", "stir-first"]),
        _claim("order-repeat", "action_dependency", "stir again", ["stir-first", "stir-again"]),
        _claim("visible", "checkpoint", "edges are translucent", ["stir-first"], basis="observed", time=6.75),
        _claim("hidden", "checkpoint", "under the lid", ["stir-first"], basis="unobservable"),
        _claim("simmer", "condition", "if the sauce is simmering", basis="observed"),
        _claim("dry", "condition", "if the pan is dry", basis="unresolved"),
        _claim("hidden-condition", "condition", "steam behind the lid", basis="unobservable"),
        _claim("keep-stirring", "conditional", links=["simmer", "stir-again"]),
        _claim("when-dry", "conditional", links=["dry", "hold"]),
        _claim("wait-for-steam", "precondition", links=["hidden-condition", "finish"]),
        _claim("finish-condition", "conditional", links=["hidden-condition", "finish"]),
        _claim("together", "parallel", "stir while the spices toast", ["stir-first", "toast"]),
        _claim("gap", "knowledge_gap", "steam behind the lid", ["finish"], basis="unobservable", gap_kind="state"),
    ]
    refs = [ref.model_copy(deep=True) for claim in claims for ref in claim.evidence]
    gap = ClarificationCandidate(aligned_event_id="align-1", reason="Steam cannot be seen",
                                 evidence=[refs[-1].model_copy(deep=True)])
    return ExtractionOutcome(
        job_id="job-1", source_video_id="video-1", status="draft", claims=claims, evidence=refs,
        aligned_events=[AlignedEvent(
            id="align-1", start_seconds=0.5, end_seconds=9.75, speech_event_ids=["event-gap"],
            visual_event_ids=["event-visible"], evidence=[refs[-1]], confidence=0.8,
        )],
        unresolved_candidates=[gap],
    )


def _ids(claims):
    return [claim.id for claim in claims]


def _append(draft, *claims):
    draft.claims.extend(claims)
    draft.evidence.extend(ref.model_copy(deep=True) for claim in claims for ref in claim.evidence)


def test_build_keeps_typed_claims_and_evidence_in_a_directed_multigraph(draft):
    result = build_cookgraph(draft)
    assert result.document.status == "unvalidated"
    assert result.document.extraction_status == "draft"
    assert not result.document.issues
    graph = result.to_networkx()
    assert isinstance(graph, nx.MultiDiGraph)
    assert graph.graph["id"] == result.document.id
    assert graph.nodes["claim:onion"]["record"].claim == draft.claims[0]
    assert graph.nodes["evidence:ref-onion"]["record"].reference == draft.evidence[0]
    assert {
        edge.relation for edge in result.document.edges if edge.source == "claim:stir-first"
    } >= {"uses_utensil", "consumes_state", "produces_state", "transforms_ingredient", "has_checkpoint", "supports"}
    utensil_edges = graph.get_edge_data("claim:stir-first", "claim:spoon")
    assert len(utensil_edges) == 2
    assert {item["record"].claim_id for item in utensil_edges.values()} == {"stir-first", "use-spoon"}


def test_stable_ids_and_construction_for_reordered_input(draft):
    original = build_cookgraph(draft)
    draft.claims.reverse()
    draft.evidence.reverse()
    assert build_cookgraph(draft).to_json() == original.to_json()
    draft.claims[0].source_text = "an updated phrase in the same job"
    changed = build_cookgraph(draft)
    assert changed.document.id != original.document.id
    assert [edge.id for edge in changed.document.edges] == [edge.id for edge in original.document.edges]


def test_preserves_original_evidence_and_timestamps(draft):
    graph = build_cookgraph(draft)
    ref, = graph.evidence_for("soft")
    assert ref.id == "ref-soft"
    assert ref.uri == "s3://family-private/evidence/soft"
    assert (ref.start_seconds, ref.end_seconds) == (7.125, 7.375)
    assert graph.document.aligned_events == draft.aligned_events
    assert "ref-visible" in {ref.id for ref in graph.evidence_for("stir-first", include_relationships=True)}
    assert {ref.id for ref in graph.evidence_for("stir-first")} == {"ref-stir-first"}


def test_transition_types_and_associated_states(draft):
    graph = build_cookgraph(draft)
    transition, = graph.permitted_transitions("stir-first")
    assert transition.claim_id == "soften" and transition.action_id == "stir-first"
    assert (transition.prior_state_id, transition.resulting_state_id) == ("raw", "soft")
    assert _ids(graph.ingredient_states("onion")) == ["raw", "soft"]
    assert _ids(graph.associated_states("stir-first")) == ["raw", "soft"]
    assert graph.prerequisites("stir-first").input_state_ids == ["raw"]
    assert graph.prerequisites("stir-first").action_ids == ["prep"]


def test_reversible_states_can_cycle_without_a_dependency_issue(draft):
    _append(draft,
            _claim("covered", "ingredient_state", "covered onion", ["onion"]),
            _claim("uncovered", "ingredient_state", "uncovered onion", ["onion"]),
            _claim("cover", "action"), _claim("uncover", "action"),
            _claim("cover-onion", "state_transition", links=["uncovered", "covered", "cover"]),
            _claim("uncover-onion", "state_transition", links=["covered", "uncovered", "uncover"]))
    graph = build_cookgraph(draft)
    assert not graph.document.issues
    assert not nx.is_directed_acyclic_graph(graph.to_networkx())
    assert graph.permitted_transitions("cover")[0].prior_state_id == "uncovered"
    assert graph.permitted_transitions("uncover")[0].prior_state_id == "covered"


def test_transition_origins_are_alternatives_within_each_ingredient(draft):
    _append(draft,
            _claim("parboiled", "ingredient_state", links=["onion"]),
            _claim("wilting", "state_transition", links=["parboiled", "soft", "stir-first"]),
            _claim("salt-dry", "ingredient_state", links=["salt"]),
            _claim("salt-mixed", "ingredient_state", links=["salt"]),
            _claim("mix-salt", "state_transition", links=["salt-dry", "salt-mixed", "stir-first"]))
    graph = build_cookgraph(draft)

    assert graph.prerequisites("stir-first").input_state_groups == {
        "onion": ["parboiled", "raw"], "salt": ["salt-dry"],
    }
    assert "stir-first" not in _ids(graph.candidate_next_actions(
        completed_action_ids=["prep"], current_state_ids=["parboiled"],
    ))
    assert "stir-first" in _ids(graph.candidate_next_actions(
        completed_action_ids=["prep"], current_state_ids=["raw", "salt-dry"],
    ))
    transitions = graph.permitted_transitions("stir-first", current_state_ids=["parboiled", "salt-dry"])
    assert {item.claim_id for item in transitions} == {"wilting", "mix-salt"}


def test_checkpoint_satisfaction_is_supplied_by_the_caller(draft):
    graph = build_cookgraph(draft)
    assert _ids(graph.checkpoints("stir-first")) == ["hidden", "visible"]
    assert _ids(graph.checkpoints("stir-first", observable_only=True)) == ["visible"]
    assert _ids(graph.pending_checkpoints("stir-first")) == ["hidden", "visible"]
    assert _ids(graph.pending_checkpoints("stir-first", satisfied_checkpoint_ids=["visible"])) == ["hidden"]
    assert graph.evidence_for("visible")[0].start_seconds == 6.75


def test_conditional_branches_and_unknown_gates(draft):
    graph = build_cookgraph(draft)
    assert graph.prerequisites("hold").conditional_ids == ["dry"]
    assert {edge.relation for edge in graph.conditional_relationships("finish")} == {"precondition", "conditional"}
    assert "hold" in _ids(graph.entry_actions())
    assert "hold" not in _ids(graph.candidate_next_actions())
    assert "finish" not in _ids(graph.candidate_next_actions())
    assert "hold" in _ids(graph.candidate_next_actions(satisfied_condition_ids={"dry"}))
    assert "finish" in _ids(graph.candidate_next_actions(satisfied_condition_ids={"hidden-condition"}))
    done = ["prep", "stir-first"]
    assert "stir-again" not in _ids(graph.candidate_next_actions(completed_action_ids=done))
    assert "stir-again" in _ids(graph.candidate_next_actions(completed_action_ids=done, satisfied_condition_ids=["simmer"]))


def test_parallel_actions_do_not_imply_dependency(draft):
    graph = build_cookgraph(draft)
    assert _ids(graph.parallel_actions("stir-first")) == ["toast"]
    assert _ids(graph.parallel_actions("toast")) == ["stir-first"]
    assert graph.prerequisites("toast").action_ids == []
    ready = _ids(graph.candidate_next_actions(completed_action_ids=["prep"], current_state_ids=["raw"]))
    assert "stir-first" in ready and "toast" in ready


def test_repeated_actions_keep_distinct_ids_and_times(draft):
    graph = build_cookgraph(draft)
    network = graph.to_networkx()
    first, again = (network.nodes[f"claim:{key}"]["record"].claim for key in ("stir-first", "stir-again"))
    assert first.source_text == again.source_text == "stir"
    assert first.start_seconds != again.start_seconds
    assert graph.prerequisites(again.id).action_ids == [first.id]


def test_traditional_quantities_are_preserved_without_conversion(draft):
    graph = build_cookgraph(draft)
    network = graph.to_networkx()
    qty = network.nodes["claim:salt-qty"]["record"].claim.quantity
    assert qty.source_text == "andaaz se" and qty.amount is None
    assert network.nodes["claim:onion-qty"]["record"].claim.quantity.amount == Decimal(2)
    assert network.has_edge("claim:salt", "claim:salt-qty")


def test_unresolved_metadata_and_condition_nodes_survive(draft):
    graph = build_cookgraph(draft)
    assert graph.document.unresolved_candidates == draft.unresolved_candidates
    assert _ids(graph.unresolved_conditions()) == ["dry", "gap", "hidden", "hidden-condition"]
    assert _ids(graph.unresolved_conditions("finish")) == ["gap", "hidden-condition"]
    assert _ids(graph.unresolved_conditions("stir-first")) == ["hidden"]


def test_missing_and_invalid_links_and_citations_are_visible(draft):
    _append(draft,
            _claim("missing-order", "action_dependency", links=["absent", "prep"]),
            _claim("wrong-order", "action_dependency", links=["onion", "hold"]),
            _claim("other-state", "ingredient_state", "dissolved salt", ["salt"]),
            _claim("bad-transition", "state_transition", links=["raw", "other-state", "stir-first"]))
    draft.evidence = [ref for ref in draft.evidence if ref.id != "ref-toast"]
    graph = build_cookgraph(draft)
    issues = graph.document.issues
    assert {issue.code for issue in issues} == {"missing_claim", "invalid_relationship", "missing_evidence"}
    assert any(issue.claim_ids == ["absent", "missing-order", "prep"] for issue in issues)
    assert "claim:absent" not in graph.to_networkx()
    assert graph.evidence_for("toast") == []
    assert graph.prerequisites("prep").action_ids == []
    assert "prep" not in _ids(graph.candidate_next_actions())
    assert [item.claim_id for item in graph.permitted_transitions("stir-first")] == ["soften"]
    submitted = graph.to_networkx().nodes["claim:missing-order"]["record"].claim
    assert submitted.related_claim_ids == ["absent", "prep"]


def test_contradictory_dependencies_are_reported_and_retained(draft):
    _append(draft,
            _claim("loop", "action_dependency", links=["stir-again", "prep"]),
            _claim("ordered-toast", "action_dependency", links=["stir-first", "toast"]))
    graph = build_cookgraph(draft)
    issues = {issue.code: issue for issue in graph.document.issues}
    assert issues["dependency_cycle"].action_ids == ["prep", "stir-again", "stir-first"]
    assert issues["parallel_dependency_conflict"].action_ids == ["stir-first", "toast"]
    assert _ids(graph.parallel_actions("toast")) == ["stir-first"]
    assert graph.prerequisites("toast").action_ids == ["stir-first"]
    assert "toast" not in _ids(graph.candidate_next_actions(completed_action_ids=["stir-first"]))


def test_conflicting_source_records_and_duplicate_claims_are_quarantined(draft):
    draft.evidence.append(draft.evidence[0].model_copy(update={"uri": "evidence/conflict"}))
    draft.claims.append(draft.claims[0].model_copy(update={"source_text": "another onion claim"}))
    graph = build_cookgraph(draft)
    assert {issue.code for issue in graph.document.issues} >= {"duplicate_claim", "conflicting_evidence", "missing_claim"}
    assert "claim:onion" not in graph.to_networkx()
    assert "evidence:ref-onion" not in graph.to_networkx()
    assert len(graph.document.rejected_claims) == 2
    assert all(claim.id == "onion" for claim in graph.document.rejected_claims)


def test_next_action_queries_require_confirmed_states_and_progress(draft):
    graph = build_cookgraph(draft)
    assert "stir-first" not in _ids(graph.candidate_next_actions(current_state_ids=["raw"]))
    assert "stir-first" not in _ids(graph.candidate_next_actions(completed_action_ids=["prep"]))
    ready = graph.candidate_next_actions(completed_action_ids=["prep"], current_state_ids=["raw"],
                                         active_action_ids=["toast"])
    assert "stir-first" in _ids(ready) and "toast" not in _ids(ready)
    assert "stir-first" not in _ids(graph.candidate_next_actions(completed_action_ids=["prep", "stir-first"],
                                                                current_state_ids=["raw"]))


def test_versioned_json_round_trip_retains_parallel_edges_and_detaches_copies(draft):
    graph = build_cookgraph(draft)
    payload = graph.to_json()
    loaded = ProceduralCookGraph.from_json(payload.encode())
    assert loaded.to_json() == payload
    assert loaded.document.schema_version == 1
    assert loaded.to_networkx().number_of_edges("claim:stir-first", "claim:spoon") == 2
    assert _ids(loaded.parallel_actions("stir-first")) == ["toast"]
    draft.claims[0].source_text = "changed externally"
    copied = loaded.document
    copied.edges.clear()
    assert loaded.to_json() == graph.to_json() == payload

    broken = json.loads(payload)
    broken["edges"][0]["target"] = "claim:missing"
    with pytest.raises(ValueError, match="existing endpoints"):
        ProceduralCookGraph.from_json(json.dumps(broken))
    broken = json.loads(payload)
    broken["schema_version"] = 2
    with pytest.raises(ValueError, match="schema_version"):
        ProceduralCookGraph.from_json(json.dumps(broken))


def test_upstream_failure_survives_even_when_there_are_no_claims(draft):
    failure = ProcessingFailure(stage="analyzing_visuals", error_type="VisionAccessBlockedError",
                                message="ValidationException: Operation not allowed")
    draft.claims = []
    draft.status = "bedrock_blocked"
    draft.issue = failure.message
    draft.processing_failures = [failure]
    graph = ProceduralCookGraph.from_json(build_cookgraph(draft).to_json())
    assert graph.document.extraction_status == "bedrock_blocked"
    assert graph.document.processing_failures == [failure]
    assert graph.document.extraction_issue == failure.message
    assert graph.document.unresolved_candidates == draft.unresolved_candidates
    assert not graph.candidate_next_actions()


def test_builds_the_existing_extraction_service_draft_with_a_fake_agent():
    now = datetime.now(timezone.utc)
    ref = EvidenceReference(id="clip", source_id="video-1", source_kind="speech", start_seconds=1.5,
                            end_seconds=2.0, uri="s3://family-private/audio/clip", excerpt="Stir onions")
    speech = SpeechEvent(id="speech", start_seconds=1.5, end_seconds=2.0, original_text="Stir onions",
                         evidence=[ref])
    outcome = ProcessingOutcome(
        source_key="videos/video-1/example/original.mp4",
        job=ProcessingJob(id="job-1", source_video_id="video-1", status="completed", stage="completed",
                          progress_percent=100, created_at=now, updated_at=now),
        transcription=TranscriptionResult(
            source_video_id="video-1", audio_sha256="example", language="en-IN", job_name="example",
            audio_s3_key="audio/clip", result_s3_key="transcriptions/clip", cache_hit=False, speech_events=[speech],
        ),
        alignment=AlignmentResult(source_video_id="video-1", aligned_events=[
            AlignedEvent(id="alignment", start_seconds=1.5, end_seconds=2.0, speech_event_ids=["speech"],
                         confidence=0.7, evidence=[ref]),
        ]),
    )

    def fake_agent(message, *, limits):
        assert limits == {"turns": 1}
        assert "family-private" not in message
        return {"claims": [{"id": "stir", "kind": "action", "basis": "stated",
                             "source_text": "Stir onions", "evidence_ids": ["clip"]}]}

    extraction = ExtractionService(agent_factory=lambda _: fake_agent).extract(outcome)
    assert extraction.status == "draft"
    graph = build_cookgraph(extraction)
    assert _ids(graph.entry_actions()) == ["stir"]
    assert graph.evidence_for("stir") == [ref]
    assert graph.document.aligned_events == extraction.aligned_events
    assert graph.document.status == "unvalidated"
