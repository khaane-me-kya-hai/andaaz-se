"""Revision-bound expert answers, explicit review, and atomic revalidation."""

from collections.abc import Callable, Iterable
from datetime import datetime, timezone

from pydantic import TypeAdapter

from app.agents.contracts import ExtractionOutcome
from app.processing.graph import build_cookgraph
from app.processing.graph.contracts import stable_id
from app.processing.verification import ExpertClarificationRequest, TacitVerifyResult, validate_cookgraph
from app.schemas import ValidationSeverity

from .contracts import (
    AnswerReview, AnswerSubmission, AppliedCorrection, ClarificationCase, ClarificationDraft,
    ClarificationLifecycle as Status, DraftRevision, ExpertAnswer, Operation, Wording,
)
from .corrections import InvalidCorrection, plan_correction
from .repository import ClarificationRepository


class StaleDraftRevision(ValueError):
    """The operation targets an outdated recipe draft."""


class InvalidClarificationTransition(ValueError):
    """The case is not in a state that permits this operation."""


Authorization = Callable[[str, str, Operation], bool]
_ANSWER = TypeAdapter(ExpertAnswer)
_ACTIVE = {Status.PENDING, Status.ANSWERED, Status.APPROVED}


def _case_for(revision: DraftRevision, request: ExpertClarificationRequest, attempt: int = 1) -> ClarificationCase:
    return ClarificationCase(
        id=stable_id("clarification-case-v1", [revision.id, request.id, attempt]),
        revision_id=revision.id, request=request, attempt=attempt,
    )


def _resolved(
    case: ClarificationCase, correction: AppliedCorrection, previous: TacitVerifyResult,
    revalidation: TacitVerifyResult,
) -> bool:
    request = case.request
    changed = {request.claim_id, *[item.after.id for item in correction.changes]}
    issue_rules = {issue.rule_id for issue in previous.issues if issue.id in request.issue_ids}
    if any(
        pending.id == request.id or (pending.claim_id in changed and pending.expected_answer_type == request.expected_answer_type)
        for pending in revalidation.clarification_requests
    ):
        return False
    return not any(
        issue.id in request.issue_ids
        or set(issue.related_entity_ids).intersection(changed)
        and (issue.rule_id in issue_rules or issue.severity == ValidationSeverity.ERROR)
        for issue in revalidation.issues
    )


def apply_claim_changes(extraction: ExtractionOutcome, corrections: list[AppliedCorrection]) -> ExtractionOutcome:
    updated = extraction.model_copy(deep=True)
    patches = {}
    for correction in corrections:
        for change in correction.changes:
            if change.after.id in patches:
                raise InvalidCorrection("The approved answers conflict because they edit the same claim")
            patches[change.after.id] = change.after
    evidence = {ref.id: ref for ref in updated.evidence}
    for claim in patches.values():
        for ref in claim.evidence:
            if ref.id not in evidence and ref.source_kind == "human":
                updated.evidence.append(ref)
                evidence[ref.id] = ref
            elif ref.id in evidence and evidence[ref.id] != ref:
                raise InvalidCorrection("A correction cannot overwrite a source evidence record")
    updated.claims = [patches.pop(claim.id, claim) for claim in updated.claims]
    updated.claims.extend(patches.values())
    return updated


class ClarificationService:
    """Application service behind a future API. Actor IDs come from a trusted caller."""

    def __init__(
        self, repository: ClarificationRepository, *, authorize: Authorization,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._repository = repository
        self._authorize = authorize
        self._clock = clock

    def _now(self) -> datetime:
        value = self._clock()
        if value.utcoffset() is None:
            raise ValueError("The clarification clock must be timezone aware")
        return value.astimezone(timezone.utc)

    def _access(self, actor_id: str, draft_id: str, operation: Operation) -> None:
        if (
            not actor_id or actor_id.strip() != actor_id or not draft_id or draft_id.strip() != draft_id
            or not self._authorize(actor_id, draft_id, operation)
        ):
            raise PermissionError("This actor is not authorized for the requested draft operation")

    def _load(self, actor_id: str, draft_id: str, operation: Operation) -> ClarificationDraft:
        self._access(actor_id, draft_id, operation)
        draft = self._repository.load(draft_id)
        if draft is None:
            raise KeyError("Clarification draft does not exist")
        return draft

    def get_draft(self, draft_id: str, *, actor_id: str) -> ClarificationDraft:
        return self._load(actor_id, draft_id, "read")

    def create_draft(self, draft_id: str, extraction: ExtractionOutcome, *, actor_id: str) -> ClarificationDraft:
        self._access(actor_id, draft_id, "create")
        if self._repository.load(draft_id) is not None:
            raise InvalidClarificationTransition("A clarification draft already exists for this ID")
        extraction = extraction.model_copy(deep=True)
        graph = build_cookgraph(extraction)
        revision = DraftRevision(
            id=stable_id("clarification-revision-v1", [draft_id, graph.document.id]),
            created_at=self._now(), extraction=extraction, graph=graph.document, validation=validate_cookgraph(graph),
        )
        draft = ClarificationDraft(
            id=draft_id, current_revision_id=revision.id, revisions=[revision],
            cases=[_case_for(revision, request) for request in revision.validation.clarification_requests],
        )
        self._repository.save(draft, expected_version=None)
        return draft

    def _require_revision(self, draft: ClarificationDraft, revision_id: str) -> DraftRevision:
        if draft.current_revision_id != revision_id:
            raise StaleDraftRevision("The draft revision changed. Use the pending requests from the current revision.")
        return draft.current_revision

    def _case(self, draft: ClarificationDraft, revision_id: str, case_id: str) -> ClarificationCase:
        self._require_revision(draft, revision_id)
        record = next((case for case in draft.cases if case.id == case_id), None)
        if record is None:
            raise KeyError("The clarification case does not belong to this draft")
        if record.revision_id != revision_id:
            raise StaleDraftRevision("The clarification case targets an earlier draft revision")
        return record

    def _store(self, draft: ClarificationDraft) -> None:
        expected = draft.version
        draft.version += 1
        self._repository.save(draft, expected_version=expected)

    def submit_answer(
        self, draft_id: str, revision_id: str, case_id: str, *, actor_id: str, answer: ExpertAnswer, reason: str,
    ) -> ClarificationCase:
        draft = self._load(actor_id, draft_id, "submit")
        case = self._case(draft, revision_id, case_id)
        answer = _ANSWER.validate_python(answer.model_dump() if hasattr(answer, "model_dump") else answer)
        submission = AnswerSubmission(
            id=stable_id("clarification-answer-v1", [case.id, actor_id, answer.model_dump(mode="json"), reason.strip()]),
            expert_id=actor_id, submitted_at=self._now(), reason=reason, answer=answer,
        )
        if case.submission is not None and case.submission.id == submission.id:
            return case
        if case.status != Status.PENDING:
            raise InvalidClarificationTransition("Only a pending case can receive an answer")
        plan_correction(draft.current_revision.extraction, case, submission)
        case.submission = submission
        case.status = Status.ANSWERED
        self._store(draft)
        return case

    def review_answer(
        self, draft_id: str, revision_id: str, case_id: str, *, actor_id: str, approved: bool, reason: str,
    ) -> ClarificationCase:
        if not isinstance(approved, bool):
            raise ValueError("An explicit approval or rejection is required")
        draft = self._load(actor_id, draft_id, "review")
        case = self._case(draft, revision_id, case_id)
        if case.status != Status.ANSWERED or case.submission is None:
            raise InvalidClarificationTransition("Only a submitted answer can be reviewed")
        when = self._now()
        relay = case.request.id.startswith("relay:")
        if relay and case.submission.expert_id == actor_id:
            raise PermissionError("An independent reviewer is required")
        if when < case.submission.submitted_at:
            raise ValueError("A review cannot precede submission")
        case.review = AnswerReview(reviewer_id=actor_id, reviewed_at=when, approved=approved, reason=reason)
        case.status = Status.APPROVED if approved else Status.REJECTED
        if not approved and not relay:
            draft.cases.append(_case_for(draft.current_revision, case.request, case.attempt + 1))
        self._store(draft)
        return case

    def supersede_answer(
        self, draft_id: str, revision_id: str, case_id: str, *, actor_id: str, reason: str,
    ) -> ClarificationCase:
        """Retain an unused answer and explicitly open a new attempt for the same question."""
        draft = self._load(actor_id, draft_id, "review")
        case = self._case(draft, revision_id, case_id)
        if case.status not in {Status.ANSWERED, Status.APPROVED} or case.submission is None:
            raise InvalidClarificationTransition("Only an unused submitted or approved answer can be superseded")
        when = self._now()
        if when < (case.review.reviewed_at if case.review is not None else case.submission.submitted_at):
            raise ValueError("A supersession cannot precede the answer or review")
        self._supersede(case, actor_id, when, TypeAdapter(Wording).validate_python(reason))
        next_case = _case_for(draft.current_revision, case.request, case.attempt + 1)
        draft.cases.append(next_case)
        self._store(draft)
        return next_case

    @staticmethod
    def _supersede(case: ClarificationCase, actor_id: str, when: datetime, reason: str) -> None:
        case.status = Status.SUPERSEDED
        case.superseded_at = when
        case.superseded_by = actor_id
        case.superseded_reason = reason

    def apply_approved(
        self, draft_id: str, revision_id: str, case_ids: Iterable[str], *, actor_id: str,
    ) -> DraftRevision:
        draft = self._load(actor_id, draft_id, "apply")
        ids = sorted(case_ids)
        if not ids or len(set(ids)) != len(ids):
            raise InvalidCorrection("Supply one or more distinct approved case IDs")
        for revision in draft.revisions:
            if revision.parent_id == revision_id and [item.case_id for item in revision.corrections] == ids:
                return revision

        base = self._require_revision(draft, revision_id)
        cases = [self._case(draft, revision_id, key) for key in ids]
        when = self._now()
        corrections = [self._make_correction(base, case, actor_id, when) for case in cases]
        extraction = apply_claim_changes(base.extraction, corrections)
        graph = build_cookgraph(extraction)
        document = graph.document
        original_issues = {item.model_dump_json() for item in base.graph.issues}
        if any(item.model_dump_json() not in original_issues for item in document.issues):
            raise InvalidCorrection("The approved edits introduce an invalid graph structure")
        revised = DraftRevision(
            id=stable_id("clarification-revision-v1", [draft.id, base.id, ids, document.id]),
            parent_id=base.id, created_at=when, extraction=extraction,
            graph=document, validation=validate_cookgraph(graph), corrections=corrections,
        )
        applied = dict(zip(ids, corrections, strict=True))
        for case in draft.cases:
            if case.revision_id != revision_id:
                continue
            if case.id in applied:
                case.status = Status.APPLIED
                case.applied_revision_id = revised.id
                case.resolved_after_revalidation = _resolved(
                    case, applied[case.id], base.validation, revised.validation,
                )
            elif case.status in _ACTIVE:
                self._supersede(case, actor_id, when, "A corrected draft revision replaced this case's source revision.")
        draft.cases.extend(_case_for(revised, request) for request in revised.validation.clarification_requests)
        draft.revisions.append(revised)
        draft.current_revision_id = revised.id
        self._store(draft)
        return revised

    @staticmethod
    def _make_correction(
        revision: DraftRevision, case: ClarificationCase, actor: str, when: datetime,
    ) -> AppliedCorrection:
        if case.status != Status.APPROVED or case.submission is None or case.review is None or not case.review.approved:
            raise InvalidClarificationTransition("Only an explicitly approved answer can be applied")
        if when < case.review.reviewed_at:
            raise ValueError("A correction cannot be applied before review")
        changes = plan_correction(revision.extraction, case, case.submission)
        if not changes:
            raise InvalidCorrection("An explicit unknown answer records uncertainty and does not change the draft")
        return AppliedCorrection(
            case_id=case.id, answer_id=case.submission.id, expert_id=case.submission.expert_id,
            reviewer_id=case.review.reviewer_id, applied_by=actor, applied_at=when,
            reason=case.submission.reason, changes=changes,
        )
