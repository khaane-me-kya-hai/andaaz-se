"""Private, revision-bound expert clarification and deterministic revalidation."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.agents import ExtractionService
from app.agents.contracts import ExtractedClaim, ExtractionOutcome
from app.processing.alignment import AlignmentResult
from app.processing.clarification import (
    ClarificationLifecycle as Status, ClarificationService, ConcurrentDraftUpdate,
    InMemoryClarificationRepository, InvalidClarificationTransition, InvalidCorrection,
    StaleDraftRevision,
)
from app.processing.evidence import ClarificationCandidate
from app.processing.orchestration import ProcessingFailure, ProcessingOutcome
from app.processing.transcription import TranscriptionResult
from app.schemas import AlignedEvent, EvidenceReference, ProcessingJob, Quantity, SpeechEvent

NOW = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
PERMISSIONS = {
    "owner": {"create", "read", "apply"},
    "cook": {"submit"},
    "reviewer": {"review"},
}


def claim(key, kind, text, links=(), *, basis="stated", amount=None, gap_kind=None):
    ref = EvidenceReference(
        id=f"ref-{key}", source_kind="speech", source_id="video", uri=f"s3://private-kitchen/{key}",
        start_seconds=1.25, end_seconds=1.75, excerpt=text,
    )
    return ExtractedClaim(
        id=key, kind=kind, basis=basis, source_text=text, related_claim_ids=list(links), quantity=amount,
        gap_kind=gap_kind, evidence_ids=[ref.id], evidence=[ref], start_seconds=1.25, end_seconds=1.75,
        source_event_ids=[f"event-{key}"],
    )


def extraction(*claims, **fields):
    return ExtractionOutcome(
        job_id="job", source_video_id="video", claims=list(claims), status=fields.pop("status", "draft"),
        evidence=[ref.model_copy(deep=True) for item in claims for ref in item.evidence], **fields,
    )


def rice():
    return extraction(
        claim("rice", "ingredient", "rice"),
        claim("measure", "quantity", "2", ["rice"], amount=Quantity(amount=2, qualifier="exact", source_text="2")),
        claim("add", "action", "Add rice", ["rice"]),
    )


@pytest.fixture
def service():
    now = iter(NOW + timedelta(seconds=i) for i in range(100))
    return ClarificationService(
        InMemoryClarificationRepository(), clock=lambda: next(now),
        authorize=lambda actor, draft, op: draft in {"recipe", "other"} and op in PERMISSIONS.get(actor, set()),
    )


def create(service, source=None, draft_id="recipe"):
    return service.create_draft(draft_id, source if source is not None else rice(), actor_id="owner")


def submit(service, case, answer, *, actor="cook", draft_id="recipe"):
    return service.submit_answer(draft_id, case.revision_id, case.id, actor_id=actor, answer=answer,
                                 reason="The cook checked the family recipe.")


def review(service, case, approved=True, *, draft_id="recipe"):
    return service.review_answer(draft_id, case.revision_id, case.id, actor_id="reviewer", approved=approved,
                                 reason="The answer was reviewed with the cook.")


def apply(service, case, *, draft_id="recipe"):
    return service.apply_approved(draft_id, case.revision_id, [case.id], actor_id="owner")


def test_pending_case_reuses_validation_question_and_evidence(service):
    draft = create(service)
    case, = draft.cases
    request, = draft.current_revision.validation.clarification_requests
    assert case.request == request
    assert case.status == Status.PENDING and case.revision_id == draft.current_revision_id
    assert case.request.expected_answer_type == "quantity"
    assert request.claim_id == "measure" and request.context and request.issue_ids
    assert request.evidence[0].start_seconds == 1.25
    assert not draft.current_revision.ready_for_publication_review


def test_provenance_new_revision_revalidation_and_idempotent_apply(service):
    source = rice()
    draft = create(service, source)
    case, = draft.cases
    original = draft.current_revision.model_dump_json()

    submitted = submit(service, case, {"kind": "quantity", "text": "2 cups"})
    assert submitted.status == Status.ANSWERED and submitted.submission.expert_id == "cook"
    with pytest.raises(InvalidClarificationTransition):
        apply(service, case)
    decision = review(service, case)
    assert decision.status == Status.APPROVED and decision.review.reviewer_id == "reviewer"
    assert decision.review.reviewed_at > submitted.submission.submitted_at

    corrected = apply(service, case)
    assert corrected.id != case.revision_id and corrected.parent_id == case.revision_id
    assert corrected.validation.status == "passed" and corrected.ready_for_publication_review
    assert corrected.graph.status == "unvalidated"
    correction, = corrected.corrections
    change, = correction.changes
    assert change.before == source.claims[1] and change.after.quantity.amount == Decimal("2")
    assert change.after.quantity.unit == "cups"
    assert correction.expert_id == "cook" and correction.reviewer_id == "reviewer"
    assert correction.applied_at > decision.review.reviewed_at and correction.reason == submitted.submission.reason
    assert change.after.evidence[0] == change.before.evidence[0]
    assert change.after.start_seconds == 1.25
    human = change.after.evidence[-1]
    assert human.source_kind == "human" and human.excerpt == "2 cups"
    assert human.start_seconds is None and human.end_seconds is None and human.uri is None
    assert human in corrected.extraction.evidence
    assert any(node.type == "evidence" and node.reference == human for node in corrected.graph.nodes)
    assert not corrected.validation.clarification_requests
    assert corrected.extraction.claims[0] == source.claims[0]

    stored = service.get_draft("recipe", actor_id="owner")
    assert stored.revisions[0].model_dump_json() == original
    assert source.claims[1].source_text == "2"
    assert stored.cases[0].status == Status.APPLIED and stored.cases[0].resolved_after_revalidation is True
    assert apply(service, case) == corrected
    assert len(service.get_draft("recipe", actor_id="owner").revisions) == 2


@pytest.mark.parametrize("answer", [
    {"kind": "temperature", "text": "200 degrees"},
    {"kind": "quantity", "text": " "},
    {"kind": "quantity", "text": "Thoda sa", "amount": {"amount": "3", "unit": "g", "qualifier": "exact"}},
    {"kind": "quantity", "text": "2 tsp", "amount": {"amount": "3", "unit": "tsp", "qualifier": "exact"}},
    {"kind": "quantity", "text": "2 cups", "target_claim_id": "unrelated"},
])
def test_invalid_answers_leave_case_pending(service, answer):
    draft = create(service)
    with pytest.raises(ValueError):
        submit(service, draft.cases[0], answer)
    assert service.get_draft("recipe", actor_id="owner").cases[0].status == Status.PENDING


@pytest.mark.parametrize("expression", ["Thoda sa", "Ek mutthi", "Andaaz se"])
def test_traditional_answer_remains_qualitative_and_can_resolve_question(service, expression):
    case, = create(service).cases
    submit(service, case, {"kind": "quantity", "text": expression})
    review(service, case)
    revised = apply(service, case)
    amount = revised.corrections[0].changes[0].after.quantity
    assert amount.source_text == expression and amount.amount is None and amount.unit is None
    assert revised.ready_for_publication_review


def test_explicit_unknown_stays_unresolved_and_can_be_reopened(service):
    original = create(service)
    case, = original.cases
    submit(service, case, {"kind": "unknown", "reason": "The cook does not remember the amount."})
    review(service, case)
    with pytest.raises(InvalidCorrection, match="explicit unknown"):
        apply(service, case)
    stored = service.get_draft("recipe", actor_id="owner")
    assert stored.current_revision_id == original.current_revision_id
    assert not stored.current_revision.ready_for_publication_review
    assert stored.cases[0].submission.answer.kind == "unknown"
    new = service.supersede_answer("recipe", case.revision_id, case.id, actor_id="reviewer",
                                  reason="A second cook may know the amount.")
    assert new.status == Status.PENDING and new.attempt == 2 and new.request == case.request

    previous = service.get_draft("recipe", actor_id="owner").cases[0]
    assert previous.status == Status.SUPERSEDED and previous.superseded_by == "reviewer"
    assert previous.superseded_at >= previous.review.reviewed_at


def test_rejection_is_audited_and_new_attempt_can_be_reviewed(service):
    case, = create(service).cases
    submit(service, case, {"kind": "quantity", "text": "2 cups"})
    rejected = review(service, case, approved=False)
    assert rejected.status == Status.REJECTED and rejected.review.approved is False
    assert rejected.submission.answer.text == "2 cups"
    with pytest.raises(InvalidClarificationTransition):
        apply(service, case)
    newer = service.get_draft("recipe", actor_id="owner").cases[-1]
    assert newer.attempt == 2 and newer.request == rejected.request
    submit(service, newer, {"kind": "quantity", "text": "3 cups"})
    review(service, newer)
    assert apply(service, newer).ready_for_publication_review


def test_duplicates_and_unauthorized_review_are_prevented(service):
    case, = create(service).cases
    answer = {"kind": "quantity", "text": "2 cups"}
    first = submit(service, case, answer)
    assert submit(service, case, answer) == first
    with pytest.raises(InvalidClarificationTransition):
        submit(service, case, {"kind": "quantity", "text": "3 cups"})
    with pytest.raises(PermissionError):
        service.review_answer("recipe", case.revision_id, case.id, actor_id="cook", approved=True, reason="Self-review")
    with pytest.raises(PermissionError):
        service.get_draft("recipe", actor_id="cook")
    other = create(service, draft_id="other")
    with pytest.raises(KeyError):
        service.submit_answer("other", other.current_revision_id, case.id, actor_id="cook", answer=answer, reason="Wrong recipe")
    assert service.get_draft("recipe", actor_id="owner").cases[0].status == Status.ANSWERED


def test_stale_revision_never_applies_another_case(service):
    source = rice()
    other = claim("hot", "condition", "when ready", basis="unresolved")
    guard = claim("guard", "precondition", "Wait for readiness", ["hot", "add"])
    source.claims.extend([other, guard])
    source.evidence.extend(other.evidence + guard.evidence)
    draft = create(service, source)
    amount = next(case for case in draft.cases if case.request.claim_id == "measure")
    gate = next(case for case in draft.cases if case.request.claim_id == "hot")
    submit(service, gate, {"kind": "observable_cue", "text": "Bubbles are visible"})
    submit(service, amount, {"kind": "quantity", "text": "2 cups"})
    review(service, amount)
    revised = apply(service, amount)

    with pytest.raises(StaleDraftRevision):
        review(service, gate)
    with pytest.raises(StaleDraftRevision):
        service.submit_answer("recipe", revised.id, gate.id, actor_id="cook",
                              answer={"kind": "unknown", "reason": "Not known"}, reason="Asked again")
    stored = service.get_draft("recipe", actor_id="owner")
    assert next(case for case in stored.cases if case.id == gate.id).status == Status.SUPERSEDED
    current, = [case for case in stored.cases if case.revision_id == revised.id]
    assert current.status == Status.PENDING and current.submission is None
    assert current.request.id == gate.request.id
    assert not revised.ready_for_publication_review


def test_approved_change_can_fail_on_new_validation_issue(service):
    draft = create(service, extraction(
        claim("cook", "action", "Cook"),
        claim("unclear", "condition", "when ready", basis="unresolved"),
        claim("block", "precondition", "Wait", ["unclear", "cook"]),
        claim("cold", "condition", "The pan is not hot"),
        claim("cold-gate", "conditional", "Check the cold pan", ["cold", "cook"]),
    ))
    case, = draft.cases
    submit(service, case, {"kind": "observable_cue", "text": "The pan is hot"})
    review(service, case)
    revised = apply(service, case)
    assert revised.validation.status == "failed"
    assert any(issue.rule_id == "procedure.contradictory_condition" for issue in revised.validation.issues)
    assert not revised.ready_for_publication_review
    stored = service.get_draft("recipe", actor_id="owner")
    assert stored.cases[0].status == Status.APPLIED and stored.cases[0].resolved_after_revalidation is False


def test_changed_but_still_unknown_cue_gets_a_fresh_pending_request(service):
    case, = create(service, extraction(
        claim("cook", "action", "Cook"), claim("unclear", "condition", "when ready", basis="unresolved"),
        claim("wait", "precondition", "Wait", ["unclear", "cook"]),
    )).cases
    submit(service, case, {"kind": "observable_cue", "text": "until done"})
    review(service, case)
    revised = apply(service, case)
    assert revised.validation.status == "requires_clarification"
    applied, pending = service.get_draft("recipe", actor_id="owner").cases
    assert not applied.resolved_after_revalidation
    assert pending.request.source_text == "until done" and pending.status == Status.PENDING
    assert pending.id != case.id and pending.revision_id == revised.id


def test_structurally_invalid_approved_edits_are_rejected_atomically(service):
    draft = create(service, extraction(
        claim("prep", "action", "unclear preparation step", basis="unresolved"),
        claim("serve", "action", "Serve"),
        claim("order", "action_dependency", "Prepare before serving", ["prep", "serve"]),
    ))
    case, = draft.cases
    submit(service, case, {"kind": "action_order", "text": "Serve before preparation",
                           "action_id": "prep", "prerequisite_action_id": "serve"})
    review(service, case)
    with pytest.raises(InvalidCorrection, match="invalid graph structure"):
        apply(service, case)
    stored = service.get_draft("recipe", actor_id="owner")
    assert len(stored.revisions) == 1 and stored.cases[0].status == Status.APPROVED
    reopened = service.supersede_answer("recipe", case.revision_id, case.id, actor_id="reviewer",
                                        reason="The proposed ordering introduces a cycle.")
    submit(service, reopened, {"kind": "action", "text": "Rinse the rice"})
    review(service, reopened)
    assert apply(service, reopened).ready_for_publication_review


def test_preserves_upstream_failures_and_unrelated_candidates(service):
    source = rice()
    source.status = "partial"
    source.processing_failures = [ProcessingFailure(stage="analyzing_visuals", error_type="VisionError", message="blocked")]
    source.unresolved_candidates = [
        ClarificationCandidate(aligned_event_id="other", reason="missing visual evidence", evidence=source.claims[2].evidence)
    ]
    case, = create(service, source).cases
    submit(service, case, {"kind": "quantity", "text": "2 cups"})
    review(service, case)
    revised = apply(service, case)
    assert revised.validation.status == "failed" and not revised.ready_for_publication_review
    assert revised.validation.processing_failures == source.processing_failures
    assert revised.validation.unresolved_candidates == source.unresolved_candidates
    assert service.get_draft("recipe", actor_id="owner").cases[0].resolved_after_revalidation is True


@pytest.mark.parametrize(("answer", "added_or_changed"), [
    ({"kind": "ingredient", "text": "basmati rice", "target_claim_id": "rice"}, "ingredient"),
    ({"kind": "action", "text": "Rinse the rice twice"}, "action"),
    ({"kind": "ingredient_state", "text": "rinsed rice", "ingredient_id": "rice", "target_claim_id": "state"},
     "ingredient_state"),
    ({"kind": "prerequisite", "text": "Wait until the pot warms", "action_id": "prep", "condition_text": "Warm pot"},
     "precondition"),
    ({"kind": "conditional", "text": "Stir if there are bubbles", "action_id": "prep", "condition_id": "cue"},
     "conditional"),
    ({"kind": "utensil_usage", "text": "Use a wooden spoon", "action_id": "prep", "utensil_name": "wooden spoon"},
     "utensil_use"),
])
def test_structured_procedure_answers_build_typed_claims(service, answer, added_or_changed):
    case, = create(service, extraction(
        claim("rice", "ingredient", "rice"), claim("state", "ingredient_state", "dry rice", ["rice"]),
        claim("cue", "condition", "Bubbles are visible"),
        claim("prep", "action", "Unclear preparation step", ["rice", "state", "cue"], basis="unresolved"),
    )).cases
    submit(service, case, answer)
    review(service, case)
    revised = apply(service, case)
    assert added_or_changed in {item.after.kind for item in revised.corrections[0].changes}
    assert all(item.after.evidence[-1].source_kind == "human" for item in revised.corrections[0].changes)


@pytest.mark.parametrize(("typed", "text"), [("duration", "5 minutes"), ("temperature", "180°C")])
def test_duration_and_temperature_answers_resolve_typed_gap(service, typed, text):
    case, = create(service, extraction(
        claim("cook", "action", "Cook"),
        claim("gap", "knowledge_gap", "Unclear cooking detail", ["cook"], basis="unresolved", gap_kind=typed),
    )).cases
    assert case.request.expected_answer_type == typed
    with pytest.raises(InvalidCorrection, match="explicit unit"):
        submit(service, case, {"kind": typed, "text": "5"})
    submit(service, case, {"kind": typed, "text": text})
    review(service, case)
    revised = apply(service, case)
    assert revised.validation.status == "passed"
    assert revised.extraction.claims[-1].source_text == text and revised.extraction.claims[-1].kind == "condition"


def test_batch_applies_once_and_revalidates_all_corrections_together(service):
    source = rice()
    condition = claim("ready", "condition", "when ready", basis="unresolved")
    gate = claim("gate", "precondition", "Wait for the cue", ["ready", "add"])
    source.claims.extend([condition, gate])
    source.evidence.extend(condition.evidence + gate.evidence)
    draft = create(service, source)
    for case in draft.cases:
        answer = ({"kind": "quantity", "text": "2 cups"} if case.request.claim_id == "measure"
                  else {"kind": "observable_cue", "text": "Bubbles are visible"})
        submit(service, case, answer)
        review(service, case)

    ids = [case.id for case in draft.cases]
    revised = service.apply_approved("recipe", draft.current_revision_id, ids, actor_id="owner")
    assert revised.ready_for_publication_review and len(revised.corrections) == 2
    assert service.apply_approved("recipe", draft.current_revision_id, reversed(ids), actor_id="owner") == revised
    stored = service.get_draft("recipe", actor_id="owner")
    assert len(stored.revisions) == 2 and all(case.resolved_after_revalidation for case in stored.cases)


def test_batch_rejects_overlapping_approved_claim_edits(service):
    source = rice()
    second = claim("other-measure", "quantity", "3", ["rice"],
                   amount=Quantity(amount=3, qualifier="exact", source_text="3"))
    source.claims.append(second)
    source.evidence.extend(second.evidence)
    source.aligned_events = [AlignedEvent(
        id="use", start_seconds=1.25, end_seconds=1.75, confidence=0.8,
        speech_event_ids=["event-measure", "event-other-measure"], evidence=source.claims[1].evidence + second.evidence,
    )]
    draft = create(service, source)
    same_target = [case for case in draft.cases if case.request.claim_id == "measure"]
    assert len(same_target) == 2
    for case, text in zip(same_target, ["2 cups", "3 cups"], strict=True):
        submit(service, case, {"kind": "quantity", "text": text})
        review(service, case)

    with pytest.raises(InvalidCorrection, match="edit the same claim"):
        service.apply_approved("recipe", draft.current_revision_id, [case.id for case in same_target], actor_id="owner")
    stored = service.get_draft("recipe", actor_id="owner")
    assert len(stored.revisions) == 1
    assert sum(case.status == Status.APPROVED for case in stored.cases) == 2


def test_repository_rejects_a_lost_update():
    repository = InMemoryClarificationRepository()
    service = ClarificationService(repository, authorize=lambda *args: True)
    initial = service.create_draft("recipe", rice(), actor_id="owner")
    first = repository.load("recipe")
    stale = repository.load("recipe")
    first.version += 1
    stale.version += 1
    repository.save(first, expected_version=initial.version)
    with pytest.raises(ConcurrentDraftUpdate):
        repository.save(stale, expected_version=initial.version)


def test_extraction_through_expert_answer_revalidation_with_fake_agent(service):
    ref = EvidenceReference(id="original", source_id="video", source_kind="speech", start_seconds=1.25,
                            end_seconds=1.75, uri="s3://private-kitchen/recording", excerpt="Add some rice")
    speech = SpeechEvent(id="speech", start_seconds=1.25, end_seconds=1.75, original_text="Add some rice", evidence=[ref])
    source = ProcessingOutcome(
        source_key="videos/video/original",
        job=ProcessingJob(id="job", source_video_id="video", status="completed", stage="completed",
                          created_at=NOW, updated_at=NOW, progress_percent=100),
        transcription=TranscriptionResult(source_video_id="video", audio_sha256="test", language="en-IN",
                                          job_name="job", audio_s3_key="audio", result_s3_key="result",
                                          cache_hit=False, speech_events=[speech]),
        alignment=AlignmentResult(source_video_id="video", aligned_events=[
            AlignedEvent(id="alignment", speech_event_ids=["speech"], evidence=[ref], confidence=0.8,
                         start_seconds=1.25, end_seconds=1.75),
        ]),
    )

    def fake_agent(message, *, limits):
        assert limits == {"turns": 1}
        return {"claims": [
            {"id": "rice", "kind": "ingredient", "basis": "stated", "source_text": "rice", "evidence_ids": [ref.id]},
            {"id": "qty", "kind": "quantity", "basis": "unresolved", "source_text": "some",
             "evidence_ids": [ref.id], "related_claim_ids": ["rice"]},
            {"id": "add", "kind": "action", "basis": "stated", "source_text": "Add some rice",
             "evidence_ids": [ref.id], "related_claim_ids": ["rice"]},
        ]}

    original = ExtractionService(agent_factory=lambda _: fake_agent).extract(source)
    draft = create(service, original)
    case, = draft.cases
    assert draft.current_revision.validation.status == "requires_clarification"
    submit(service, case, {"kind": "quantity", "text": "1 cup"})
    review(service, case)
    revised = apply(service, case)
    assert revised.ready_for_publication_review and revised.validation.status == "passed"
    assert revised.graph.aligned_events == original.aligned_events
    assert original.claims[1].source_text == "some"
