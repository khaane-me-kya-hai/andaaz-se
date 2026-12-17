"""Deterministic validation, clarification handoff and upstream integration."""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.agents import ExtractionService
from app.agents.contracts import ExtractedClaim, ExtractionOutcome
from app.processing.alignment import AlignmentResult
from app.processing.evidence import ClarificationCandidate
from app.processing.graph import ProceduralCookGraph, build_cookgraph
from app.processing.orchestration import ProcessingFailure, ProcessingOutcome
from app.processing.transcription import TranscriptionResult
from app.processing.verification import TacitVerifyResult, validate_cookgraph
from app.schemas import AlignedEvent, EvidenceReference, ProcessingJob, Quantity, SpeechEvent


def item(key, kind, text, links=(), *, basis="stated", ref_kind=None, excerpt=None, time=1.0, quantity=None, gap=None):
    record = EvidenceReference(
        id=f"ref-{key}", source_id="video", source_kind=ref_kind or ("visual" if basis == "observed" else "speech"),
        start_seconds=time, end_seconds=time + 0.25, excerpt=text if excerpt is None else excerpt,
        uri=f"s3://family-private/{key}",
    )
    return ExtractedClaim(
        id=key, kind=kind, basis=basis, source_text=text, related_claim_ids=list(links), quantity=quantity, gap_kind=gap,
        evidence_ids=[record.id], evidence=[record], source_event_ids=[f"source-{key}"],
        start_seconds=time, end_seconds=time + 0.25,
    )


def extraction(*claims, **fields):
    return ExtractionOutcome(
        job_id="job", source_video_id="video", status=fields.pop("status", "draft"), claims=list(claims),
        evidence=[ref.model_copy(deep=True) for claim in claims for ref in claim.evidence], **fields,
    )


def check(*claims, **fields):
    return validate_cookgraph(build_cookgraph(extraction(*claims, **fields)))


def rules(result):
    return {issue.rule_id for issue in result.issues}


def quantity(amount, unit, text, qualifier="exact"):
    return Quantity(amount=Decimal(amount), unit=unit, source_text=text, qualifier=qualifier)


def test_supported_procedure_passes_and_keeps_draft_unvalidated():
    raw = item("raw", "ingredient_state", "raw onions", ["onion"], basis="observed", time=0)
    soft = item("soft", "ingredient_state", "soft onions", ["onion"], basis="observed", time=4)
    supported = build_cookgraph(extraction(
        item("onion", "ingredient", "onions"),
        raw, soft, item("stir", "action", "Stir the onions for five minutes", time=1),
        item("change", "state_transition", "onions soften", ["raw", "soft", "stir"], basis="inferred", time=3),
        item("cue", "checkpoint", "edges turn golden", ["stir"], basis="observed", time=4),
    ))
    original = supported.to_json()

    result = validate_cookgraph(supported)

    assert result.status == "passed"
    assert not result.issues and not result.clarification_requests
    assert result.checkpoints[0].classification == "visually_observable"
    assert result.scope == "deterministic"
    assert supported.document.status == "unvalidated"
    assert supported.to_json() == original
    assert TacitVerifyResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("alteration", ["missing", "changed", "foreign", "time"])
def test_reference_missing_changed_foreign_or_mistimed(alteration):
    action = item("stir", "action", "Stir the onions")
    draft = extraction(action)
    if alteration == "missing":
        draft.evidence.clear()
    elif alteration == "changed":
        draft.evidence[0].uri = "changed-reference"
    elif alteration == "foreign":
        action.evidence[0].source_id = "another-source"
        draft.evidence[0].source_id = "another-source"
    else:
        action.start_seconds = 0.5
    result = validate_cookgraph(build_cookgraph(draft))
    assert result.status == "failed"
    assert {
        "missing": "graph.missing_evidence", "changed": "graph.conflicting_evidence",
        "foreign": "graph.foreign_evidence", "time": "evidence.timestamp_mismatch",
    }[alteration] in rules(result)
    assert not result.clarification_requests


def test_speech_modality_and_literal_are_independent_from_reference_integrity():
    result = check(
        item("bad-mode", "action", "Stir the onions", ref_kind="visual"),
        item("bad-quote", "action", "Fry the onions", excerpt="Chop the onions"),
    )
    assert result.status == "failed"
    assert rules(result) == {"evidence.modality_mismatch", "evidence.statement_mismatch"}
    assert all(issue.category == "support" and issue.evidence for issue in result.issues)


def test_known_alignment_must_link_to_the_claims_evidence():
    first = item("first", "action", "Stir")
    second = item("second", "action", "Chop")
    first.source_event_ids = second.source_event_ids
    aligned = AlignedEvent(id="alignment", start_seconds=1, end_seconds=1.25,
                           speech_event_ids=second.source_event_ids, evidence=second.evidence, confidence=0.9)
    result = check(first, second, aligned_events=[aligned])
    assert "evidence.source_relationship" in rules(result)


def test_unsupported_numeric_and_changed_quantity_are_not_accepted():
    result = check(
        item("salt", "ingredient", "salt"),
        item("add", "action", "Add the salt", ["salt"]),
        item("amount", "quantity", "2 tsp", ["salt"], quantity=quantity("3", "tsp", "2 tsp")),
        item("guess", "quantity", "some salt", ["salt"], quantity=quantity("10", "g", "some salt")),
    )
    assert result.status == "failed"
    assert {"measurement.invalid_conversion", "measurement.unsupported_quantity"} <= rules(result)


def test_missing_unit_asks_only_when_source_does_not_already_resolve_it():
    base = [item("salt", "ingredient", "salt"), item("add", "action", "Add salt", ["salt"])]
    ambiguous = check(*base, item("amount", "quantity", "2", ["salt"], quantity=quantity("2", None, "2")))
    assert ambiguous.status == "requires_clarification"
    assert ambiguous.clarification_requests[0].expected_answer_type == "quantity"
    known = check(*base, item("amount", "quantity", "2 g", ["salt"], quantity=quantity("2", None, "2 g")))
    assert known.status == "failed"
    assert "measurement.missing_unit" in rules(known) and not known.clarification_requests


def test_unit_conversions_compare_dimensions_and_precision():
    result = check(
        item("flour", "ingredient", "flour"), item("add", "action", "Add flour", ["flour"]),
        item("scaled", "quantity", "0.5 kg", ["flour"], quantity=quantity("500", "g", "0.5 kg")),
        item("wrong-dimension", "quantity", "0.5 kg", ["flour"], quantity=quantity("500", "ml", "0.5 kg")),
        item("lost-approximation", "quantity", "about 2 g", ["flour"], quantity=quantity("2", "g", "about 2 g")),
    )
    assert {issue.related_entity_ids[0] for issue in result.issues} == {"wrong-dimension", "lost-approximation"}


def test_quantity_conflict_requires_shared_usage_and_generates_a_single_question():
    one = item("first", "quantity", "2 tsp", ["salt"], quantity=quantity("2", "tsp", "2 tsp"))
    two = item("second", "quantity", "3 tsp", ["salt"], quantity=quantity("3", "tsp", "3 tsp"))
    rest = [item("salt", "ingredient", "salt"), item("use", "action", "Add salt", ["salt"])]
    separate = check(*rest, one, two)
    assert separate.status == "passed"
    usage = AlignedEvent(id="usage", start_seconds=1, end_seconds=1.25,
                         speech_event_ids=["source-first", "source-second"], evidence=one.evidence + two.evidence,
                         confidence=0.8)
    result = check(*rest, one, two, aligned_events=[usage])
    assert result.status == "requires_clarification"
    assert rules(result) == {"measurement.conflicting_quantities"}
    request, = result.clarification_requests
    assert {"first", "second", "salt"} <= set(request.related_entity_ids)
    assert {ref.id for ref in request.evidence} == {"ref-first", "ref-second"}


@pytest.mark.parametrize("expression", ["Andaaz se", "Thoda sa", "Ek mutthi"])
def test_traditional_amounts_remain_usable(expression):
    result = check(
        item("cumin", "ingredient", "cumin"), item("add", "action", "Add cumin", ["cumin"]),
        item("measure", "quantity", expression, ["cumin"], basis="unresolved", quantity=Quantity(source_text=expression)),
    )
    assert result.status == "passed"
    assert rules(result) == {"measurement.traditional_expression"}
    assert not result.clarification_requests


def test_traditional_guess_is_rejected_and_time_cue_has_no_invented_number():
    result = check(
        item("spice", "ingredient", "spice"), item("add", "action", "Add spice"),
        item("measure", "quantity", "Thoda sa", ["spice"], quantity=quantity("5", "g", "Thoda sa")),
        item("cue", "checkpoint", "jab tak ho jaye", ["add"], basis="stated"),
    )
    assert rules(result) == {"measurement.traditional_exactification"}
    assert result.checkpoints[0].classification == "user_confirmation"


def test_distinct_uses_in_one_alignment_do_not_create_a_quantity_conflict():
    one = item("first", "quantity", "2 tsp", ["salt"], quantity=quantity("2", "tsp", "2 tsp"), time=1)
    two = item("second", "quantity", "3 tsp", ["salt"], quantity=quantity("3", "tsp", "3 tsp"), time=3)
    usage = AlignedEvent(id="usage", start_seconds=1, end_seconds=3.25,
                         speech_event_ids=["source-first", "source-second"], evidence=one.evidence + two.evidence,
                         confidence=0.8)
    result = check(item("salt", "ingredient", "salt"), one, two, item("add", "action", "Add salt"),
                   aligned_events=[usage])
    assert "measurement.conflicting_quantities" not in rules(result)


def test_negative_or_truncated_literals_do_not_support_a_number():
    result = check(
        item("stir", "action", "Stir 5 minutes", excerpt="Stir 2.5 minutes"),
        item("warm", "action", "180°C", excerpt="Not 180°C"),
    )
    assert {"measurement.unsupported_duration", "measurement.unsupported_temperature"} <= rules(result)


def test_numeric_time_and_temperature_require_a_statement():
    result = check(
        item("stir", "action", "Stir for 5 minutes at 180°C", basis="observed"),
        item("warm", "action", "Warm at 180°C for 5 minutes", basis="stated"),
    )
    assert result.status == "failed"
    assert rules(result) == {"measurement.unsupported_duration", "measurement.unsupported_temperature"}
    assert all(issue.related_entity_ids == ["stir"] for issue in result.issues)


def test_procedural_cycles_missing_references_and_parallel_conflicts():
    result = check(
        item("stir-first", "action", "Stir"), item("stir-again", "action", "Stir again"),
        item("forward", "action_dependency", "After the first stir", ["stir-first", "stir-again"]),
        item("backward", "action_dependency", "After the second stir", ["stir-again", "stir-first"]),
        item("parallel", "parallel", "At the same time", ["stir-first", "stir-again"]),
        item("absent", "action_dependency", "After grinding", ["grind", "stir-first"]),
    )
    assert result.status == "failed"
    assert {"graph.dependency_cycle", "graph.parallel_dependency_conflict", "graph.missing_claim"} <= rules(result)


def test_same_action_cannot_require_a_condition_and_its_negation():
    result = check(
        item("cook", "action", "Cook"),
        item("hot", "condition", "If the pan is hot"),
        item("cold", "condition", "If the pan is not hot"),
        item("gate-one", "precondition", "Check the pan", ["hot", "cook"]),
        item("gate-two", "conditional", "Check the pan again", ["cold", "cook"]),
    )
    assert result.status == "failed" and "procedure.contradictory_condition" in rules(result)


def test_required_action_unreachable_when_state_is_only_produced_after_use():
    result = check(
        item("onion", "ingredient", "onion"), item("mix", "action", "Mix", time=1),
        item("ready", "ingredient_state", "soft", ["onion"], time=8, basis="inferred"),
        item("raw", "ingredient_state", "raw", ["onion"], time=8, basis="inferred"),
        item("t1", "state_transition", "softens", ["raw", "ready", "mix"], basis="inferred"),
        item("t2", "state_transition", "uncovers", ["ready", "raw", "mix"], basis="inferred"),
    )
    assert result.status == "failed"
    assert "procedure.unreachable_action" in rules(result)


def test_competing_transitions_parallel_conflict_and_checkpoint_negation():
    result = check(
        item("onion", "ingredient", "onion"), item("cook", "action", "Cook"), item("toast", "action", "Toast"),
        item("raw", "ingredient_state", "raw", ["onion"]),
        item("soft", "ingredient_state", "soft", ["onion"]), item("crisp", "ingredient_state", "crisp", ["onion"]),
        item("to-soft", "state_transition", "softens", ["raw", "soft", "cook"]),
        item("to-crisp", "state_transition", "crisps", ["raw", "crisp", "cook"]),
        item("parallel-to-crisp", "state_transition", "crisps at the same time", ["raw", "crisp", "toast"]),
        item("together", "parallel", "in parallel", ["cook", "toast"]),
        item("yes", "checkpoint", "Onion is soft", ["cook"]),
        item("no", "checkpoint", "Onion is not soft", ["cook"]),
    )
    assert {"procedure.competing_transitions", "procedure.parallel_state_conflict",
            "procedure.contradictory_checkpoint"} <= rules(result)


def test_valid_repeated_actions_parallel_and_reversible_state_cycle():
    result = check(
        item("rice", "ingredient", "rice"),
        item("uncovered", "ingredient_state", "uncovered rice", ["rice"], time=0, basis="observed"),
        item("covered", "ingredient_state", "covered rice", ["rice"], time=2, basis="observed"),
        item("cover", "action", "Cover the rice"), item("uncover", "action", "Uncover the rice", time=3),
        item("cover-again", "action", "Cover the rice", time=5), item("prep", "action", "Set out a bowl"),
        item("cover-rice", "state_transition", "covers the rice", ["uncovered", "covered", "cover"]),
        item("uncover-rice", "state_transition", "uncovers the rice", ["covered", "uncovered", "uncover"]),
        item("parallel", "parallel", "Set the bowl out while covering", ["cover", "prep"]),
        item("order1", "action_dependency", "Then uncover", ["cover", "uncover"]),
        item("order2", "action_dependency", "Then cover again", ["uncover", "cover-again"]),
    )
    assert result.status == "passed"
    assert rules(result) == {"procedure.missing_checkpoint"}
    assert all(issue.severity == "warning" for issue in result.issues)


def test_checkpoints_distinguish_visual_user_expert_and_insufficient_evidence():
    result = check(
        item("cook", "action", "Cook"),
        item("golden", "checkpoint", "Edges turn golden", ["cook"], basis="observed"),
        item("smell", "checkpoint", "Smells nutty", ["cook"], basis="unobservable"),
        item("unknown", "condition", "when ready", basis="stated"),
        item("gate", "precondition", "Check readiness", ["unknown", "cook"]),
        item("unclear", "checkpoint", "A hidden cue", ["cook"], basis="unresolved"),
        item("false-visual", "checkpoint", "Tastes sweet", ["cook"], basis="observed"),
    )
    assert result.status == "failed"
    by_id = {point.claim_id: point.classification for point in result.checkpoints}
    assert by_id == {
        "golden": "visually_observable", "smell": "user_confirmation", "unknown": "expert_clarification",
        "unclear": "insufficient_evidence", "false-visual": "insufficient_evidence",
    }
    assert "checkpoint.nonvisual_from_images" in rules(result)
    assert result.clarification_requests[0].claim_id == "unknown"


def test_clarification_is_deduplicated_and_keeps_reference_timestamps():
    action = item("cook", "action", "Cook")
    first = item("gap1", "knowledge_gap", "Check for doneness", ["cook"], basis="unresolved", gap="state", time=4)
    second = item("gap2", "knowledge_gap", "Check for doneness", ["cook"], basis="unresolved", gap="state", time=5)
    unsupported = item("unclear", "knowledge_gap", "Unscoped cue", basis="unresolved", gap="other")
    candidate = ClarificationCandidate(aligned_event_id="align", reason="uncertain visual observation", evidence=first.evidence)
    result = check(second, unsupported, action, first, unresolved_candidates=[candidate])
    assert result.status == "requires_clarification"
    assert result.unresolved_candidates == [candidate]
    request, = result.clarification_requests
    assert request.claim_id == "gap1" and request.status == "pending"
    assert request.source_text == "Check for doneness"
    assert {ref.start_seconds for ref in request.evidence} >= {4, 5}
    assert request.expected_answer_type == "observable_cue"
    assert len([issue for issue in result.issues if issue.requires_human_clarification]) == 1


def test_known_quantity_does_not_generate_an_expert_request():
    amount = item("amount", "quantity", "2 tsp", ["salt"], quantity=quantity("2", "tsp", "2 tsp"))
    gap = item("gap", "knowledge_gap", "The amount", ["amount"], basis="unresolved", gap="quantity")
    candidate = ClarificationCandidate(aligned_event_id="align", reason="unsupported visually inferred quantity",
                                       evidence=amount.evidence)
    result = check(item("salt", "ingredient", "salt"), item("use", "action", "Add salt"), amount, gap,
                   unresolved_candidates=[candidate])
    assert result.status == "passed"
    assert not result.clarification_requests
    assert result.unresolved_candidates == [candidate]


def test_required_unresolved_action_needs_a_procedure_answer():
    result = check(item("stir", "action", "A hidden step", basis="unresolved"))
    assert result.status == "requires_clarification"
    assert result.clarification_requests[0].expected_answer_type == "procedure"


def test_explicit_word_level_measurement_survives_a_serialized_graph():
    snippets = [
        EvidenceReference(id=f"word-{i}", source_id="video", source_kind="speech", excerpt=word,
                          uri="s3://family-private/audio.wav", start_seconds=i / 4, end_seconds=(i + 1) / 4)
        for i, word in enumerate(["Bake", "for", "5", "minutes"])
    ]
    action = item("bake", "action", "Bake for 5 minutes").model_copy(
        update={"evidence": snippets, "evidence_ids": [ref.id for ref in snippets], "start_seconds": 0.0, "end_seconds": 1.0},
    )
    graph = build_cookgraph(extraction(action))
    result = validate_cookgraph(ProceduralCookGraph.from_json(graph.to_json()))
    assert result.status == "passed" and not result.issues


def test_upstream_failures_are_preserved_and_block_a_partial_result():
    failure = ProcessingFailure(stage="analyzing_visuals", error_type="VisionError", message="Operation not allowed")
    result = check(item("stir", "action", "Stir"), status="partial", processing_failures=[failure])
    assert result.status == "failed" and result.processing_failures == [failure]
    assert "upstream.incomplete" in rules(result)


def test_deterministic_revalidation_clears_issue_after_source_based_correction():
    action = item("stir", "action", "Bake for 10 minutes", excerpt="Bake for 5 minutes")
    first = build_cookgraph(extraction(action))
    snapshot = first.to_json()
    initial = validate_cookgraph(first)
    assert initial.status == "failed"
    assert validate_cookgraph(ProceduralCookGraph.from_json(snapshot)).model_dump_json() == initial.model_dump_json()
    action.source_text = "Bake for 5 minutes"
    corrected = validate_cookgraph(build_cookgraph(extraction(action)))
    assert corrected.status == "passed" and corrected.graph_id != initial.graph_id
    assert first.to_json() == snapshot


def test_real_extraction_cookgraph_and_verification_with_a_fake_agent():
    now = datetime.now(timezone.utc)
    record = item("source", "action", "Stir for 4 minutes").evidence[0]
    speech = SpeechEvent(id="speech", start_seconds=1.0, end_seconds=1.25,
                         original_text="Stir for 4 minutes", evidence=[record])
    outcome = ProcessingOutcome(
        source_key="videos/video/upload/original.mp4",
        job=ProcessingJob(id="job", source_video_id="video", status="completed", stage="completed",
                          progress_percent=100, created_at=now, updated_at=now),
        transcription=TranscriptionResult(
            source_video_id="video", audio_sha256="test", language="en-IN", job_name="test",
            audio_s3_key="audio/test", result_s3_key="transcriptions/test", cache_hit=False, speech_events=[speech],
        ),
        alignment=AlignmentResult(source_video_id="video", aligned_events=[
            AlignedEvent(id="aligned", start_seconds=1.0, end_seconds=1.25, speech_event_ids=["speech"],
                         evidence=[record], confidence=0.8),
        ]),
    )

    def fake_agent(message, *, limits):
        assert limits == {"turns": 1}
        return {"claims": [{"id": "stir", "kind": "action", "basis": "stated",
                            "source_text": "Stir for 4 minutes", "evidence_ids": [record.id]}]}

    draft = ExtractionService(agent_factory=lambda _: fake_agent).extract(outcome)
    graph = build_cookgraph(draft)
    result = validate_cookgraph(graph)
    assert result.status == "passed" and not result.issues
    assert graph.document.status == "unvalidated"
