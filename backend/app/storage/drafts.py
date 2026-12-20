"""Owner-scoped durable implementation of the clarification repository."""

from datetime import datetime, timezone

from pydantic import RootModel

from app.agents.contracts import ClaimDraft, ExtractionOutcome, ModelDraft
from app.agents.grounding import collect_evidence, ground_claims
from app.processing.clarification import (
    AppliedCorrection, ClarificationCase, ClarificationDraft, ClarificationLifecycle as Status,
    ConcurrentDraftUpdate, DraftRevision, UnknownAnswer,
)
from app.processing.clarification.corrections import plan_correction
from app.processing.clarification.service import _case_for, apply_claim_changes
from app.processing.graph import CookGraphDocument, build_cookgraph
from app.processing.graph.contracts import stable_id
from app.processing.verification import TacitVerifyResult, TacitVerifyStatus, validate_cookgraph
from app.schemas import ContractId, ContractModel, ProcessingJobStatus, ProcessingStage
from .jobs import DynamoProcessingJobRepository, StoredProcessingJob

from .artifacts import ArtifactReference, OwnerStorage, digest, json_bytes, token
from .dynamodb import ABSENT, PersistenceConflict, PersistenceError


class RecipeDraftMetadata(ContractModel):
    draft_id: ContractId
    owner_id: ContractId
    source_video_id: ContractId
    current_revision_id: ContractId
    version: int


class RevisionMetadata(ContractModel):
    id: ContractId
    parent_id: ContractId | None
    created_at: datetime
    graph_id: ContractId
    validation_graph_id: ContractId
    validation_status: TacitVerifyStatus
    correction_case_ids: list[ContractId]
    body: ArtifactReference
    graph: ArtifactReference
    validation: ArtifactReference


class _RevisionBody(ContractModel):
    extraction: ExtractionOutcome
    corrections: list[AppliedCorrection]


_Cases = RootModel[list[ClarificationCase]]
_ALLOWED = {
    Status.PENDING: {Status.ANSWERED, Status.SUPERSEDED},
    Status.ANSWERED: {Status.APPROVED, Status.REJECTED, Status.SUPERSEDED},
    Status.APPROVED: {Status.APPLIED, Status.SUPERSEDED},
}


def _hash(model: ContractModel | None) -> str | None:
    return digest(json_bytes(model.model_dump(mode="json"))) if model else None


def _case_index(cases: list[ClarificationCase]) -> dict:
    return {
        case.id: {
            "revision_id": case.revision_id, "status": case.status.value, "request_id": case.request.id,
            "request_hash": _hash(case.request), "submission_hash": _hash(case.submission),
            "review_hash": _hash(case.review), "case_hash": _hash(case),
            "answer_id": case.submission.id if case.submission else None,
            "expert_id": case.submission.expert_id if case.submission else None,
            "submitted_at": case.submission.submitted_at.isoformat() if case.submission else None,
            "reviewer_id": case.review.reviewer_id if case.review else None,
            "reviewed_at": case.review.reviewed_at.isoformat() if case.review else None,
            "approved": case.review.approved if case.review else None,
            "applied_revision_id": case.applied_revision_id,
        }
        for case in cases
    }


class DynamoClarificationRepository:
    """Store immutable revisions while retaining ClarificationRepository load/save semantics."""

    def __init__(self, owner: OwnerStorage) -> None:
        self.owner = owner

    @staticmethod
    def head_key(draft_id: str) -> str:
        return f"RECIPE#{token(draft_id)}"

    @staticmethod
    def _revision_prefix(draft_id: str) -> str:
        return f"REV#{token(draft_id)}#"

    @staticmethod
    def _scope(draft_id: str) -> str:
        return f"drafts/{token(draft_id)}"

    def _revision_scope(self, draft_id: str, revision_id: str) -> str:
        return f"{self._scope(draft_id)}/revisions/{token(revision_id)}"

    def _head(self, draft_id: str) -> dict | None:
        return self.owner.table.get(self.owner.pk, self.head_key(draft_id))

    @staticmethod
    def _summary(item: dict) -> RecipeDraftMetadata:
        return RecipeDraftMetadata(
            draft_id=item["draft_id"], owner_id=item["owner_id"], source_video_id=item["source_id"],
            current_revision_id=item["current_revision_id"], version=item["write_version"],
        )

    def get_metadata(self, draft_id: str) -> RecipeDraftMetadata | None:
        item = self._head(draft_id)
        return self._summary(item) if item else None

    def list_recipes(self) -> list[RecipeDraftMetadata]:
        return [self._summary(item) for item in self.owner.table.query(self.owner.pk, "RECIPE#")]

    def get_revision_metadata(self, draft_id: str, revision_id: str) -> RevisionMetadata | None:
        item = self.owner.table.get(self.owner.pk, self._revision_prefix(draft_id) + token(revision_id))
        return RevisionMetadata.model_validate_json(item["revision"]) if item else None

    def get_revision(self, draft_id: str, revision_id: str) -> DraftRevision | None:
        bundle = self.get_revision_bundle(draft_id, revision_id)
        return bundle[1] if bundle else None

    def get_revision_bundle(self, draft_id: str, revision_id: str) -> tuple[RevisionMetadata, DraftRevision] | None:
        meta = self.get_revision_metadata(draft_id, revision_id)
        return (meta, self._read_revision(draft_id, meta)) if meta else None

    def get_current_revision(self, draft_id: str) -> DraftRevision | None:
        meta = self.get_metadata(draft_id)
        return self.get_revision(draft_id, meta.current_revision_id) if meta else None

    def get_graph(self, draft_id: str, revision_id: str) -> CookGraphDocument | None:
        meta = self.get_revision_metadata(draft_id, revision_id)
        if meta is None:
            return None
        return self.owner.read(f"{self._revision_scope(draft_id, revision_id)}/cookgraph", meta.graph, CookGraphDocument)

    def get_validation(self, draft_id: str, revision_id: str) -> TacitVerifyResult | None:
        meta = self.get_revision_metadata(draft_id, revision_id)
        if meta is None:
            return None
        return self.owner.read(f"{self._revision_scope(draft_id, revision_id)}/validation", meta.validation, TacitVerifyResult)

    def _read_revision(self, draft_id: str, meta: RevisionMetadata) -> DraftRevision:
        scope = self._revision_scope(draft_id, meta.id)
        body = self.owner.read(f"{scope}/extraction", meta.body, _RevisionBody)
        graph = self.owner.read(f"{scope}/cookgraph", meta.graph, CookGraphDocument)
        validation = self.owner.read(f"{scope}/validation", meta.validation, TacitVerifyResult)
        if (
            graph.id != meta.graph_id or validation.graph_id != meta.validation_graph_id
            or validation.status != meta.validation_status
            or [item.case_id for item in body.corrections] != meta.correction_case_ids
        ):
            raise PersistenceError("Revision artifacts do not match their committed metadata")
        return DraftRevision(
            id=meta.id, parent_id=meta.parent_id, created_at=meta.created_at, extraction=body.extraction,
            graph=graph, validation=validation, corrections=body.corrections,
        )

    def _cases(self, head: dict) -> list[ClarificationCase]:
        ref = ArtifactReference.model_validate(head["cases"])
        return self.owner.read(f"{self._scope(head['draft_id'])}/clarification", ref, _Cases).root

    def list_cases(self, draft_id: str, status: Status | None = None) -> list[ClarificationCase]:
        head = self._head(draft_id)
        if head is None:
            return []
        selected = {key for key, item in head["case_index"].items() if status is None or (
            item["status"] == status.value and item["revision_id"] == head["current_revision_id"]
        )}
        return [case for case in self._cases(head) if case.id in selected] if selected else []

    def pending_requests(self, draft_id: str) -> list[ClarificationCase]:
        return self.list_cases(draft_id, Status.PENDING)

    def approved_corrections(self, draft_id: str) -> list[ClarificationCase]:
        return self.list_cases(draft_id, Status.APPROVED)

    def _revisions(self, draft_id: str, version: int) -> dict[str, RevisionMetadata]:
        result = {}
        for item in self.owner.table.query(self.owner.pk, self._revision_prefix(draft_id)):
            if item["committed_version"] <= version:
                meta = RevisionMetadata.model_validate_json(item["revision"])
                result[meta.id] = meta
        return result

    def load(self, draft_id: str) -> ClarificationDraft | None:
        head = self._head(draft_id)
        if head is None:
            return None
        metas = self._revisions(draft_id, head["write_version"])
        lineage = []
        revision_id = head["current_revision_id"]
        while revision_id is not None:
            meta = metas.pop(revision_id, None)
            if meta is None:
                raise PersistenceError("The committed draft revision lineage is incomplete")
            lineage.append(meta)
            revision_id = meta.parent_id
        if metas:
            raise PersistenceError("The committed draft has revisions outside its lineage")
        return ClarificationDraft(
            id=draft_id, version=head["write_version"], current_revision_id=head["current_revision_id"],
            revisions=[self._read_revision(draft_id, meta) for meta in reversed(lineage)], cases=self._cases(head),
        )

    def _plan(self, draft_id: str, revision: DraftRevision) -> tuple[RevisionMetadata, list[tuple[ArtifactReference, bytes]]]:
        scope = self._revision_scope(draft_id, revision.id)
        artifacts = [
            (name, json_bytes(model.model_dump(mode="json"))) for name, model in (
                ("extraction", _RevisionBody(extraction=revision.extraction, corrections=revision.corrections)),
                ("cookgraph", revision.graph), ("validation", revision.validation),
            )
        ]
        writes = [(self.owner.reference(f"{scope}/{name}", payload), payload) for name, payload in artifacts]
        return RevisionMetadata(
            id=revision.id, parent_id=revision.parent_id, created_at=revision.created_at,
            graph_id=revision.graph.id, validation_graph_id=revision.validation.graph_id,
            validation_status=revision.validation.status,
            correction_case_ids=[item.case_id for item in revision.corrections],
            body=writes[0][0], graph=writes[1][0], validation=writes[2][0],
        ), writes

    def _check_cases(self, draft: ClarificationDraft, previous: dict, current: dict, relay_case=None) -> None:
        if len(current) != len(draft.cases) or not previous.keys() <= current.keys():
            raise PersistenceConflict("Clarification history cannot be removed or duplicated")
        requests = {request.id: request for request in draft.current_revision.validation.clarification_requests}
        if len({case.request.id for case in draft.cases if case.id not in previous}) != len(current.keys() - previous.keys()):
            raise PersistenceConflict("A validation request cannot open duplicate cases in the same update")
        for case in draft.cases:
            before = previous.get(case.id)
            after = current[case.id]
            if before is None:
                if relay_case is not None and case == relay_case:
                    continue
                if (case.status != Status.PENDING or case.revision_id != draft.current_revision_id
                    or case.submission is not None or case.review is not None or requests.get(case.request.id) != case.request):
                    raise PersistenceConflict("A new case must be a pending request from the current validation")
                continue
            # Previously committed requests, submissions, and reviews retain their original content.
            if (before["revision_id"] != after["revision_id"] or before["request_hash"] != after["request_hash"]
                or any(before[key] is not None and before[key] != after[key] for key in ("submission_hash", "review_hash"))):
                raise PersistenceConflict("A recorded request, answer, or review cannot be rewritten")
            if before["case_hash"] == after["case_hash"]:
                continue
            if case.status not in _ALLOWED.get(Status(before["status"]), set()):
                raise PersistenceConflict("A case has an invalid lifecycle transition")
            if case.status == Status.ANSWERED and (case.submission is None or case.review is not None):
                raise PersistenceConflict("An answered case requires an unreviewed submission")
            if case.status in {Status.APPROVED, Status.REJECTED, Status.APPLIED} and (
                case.submission is None or case.review is None or case.review.approved != (case.status != Status.REJECTED)
            ):
                raise PersistenceConflict("A reviewed case requires an explicit matching review")

    def _check_corrections(self, draft: ClarificationDraft, head: dict | None) -> None:
        revision = draft.current_revision
        if head is None:
            if revision.corrections:
                raise PersistenceConflict("The initial revision cannot contain applied corrections")
            return
        if head["current_revision_id"] == revision.id:
            if any(case.status == Status.APPLIED and head["case_index"][case.id]["status"] != Status.APPLIED
                   for case in draft.cases if case.id in head["case_index"]):
                raise PersistenceConflict("An application must advance the draft revision")
            return
        parent = draft.revisions[-2]
        previous = {case.id: case for case in self._cases(head)}
        current = {case.id: case for case in draft.cases}
        ids = [item.case_id for item in revision.corrections]
        if not ids or len(set(ids)) != len(ids):
            raise PersistenceConflict("A corrected revision needs distinct approved cases")
        for correction in revision.corrections:
            before = previous.get(correction.case_id)
            after = current.get(correction.case_id)
            if (
                before is None or before.revision_id != parent.id or before.status != Status.APPROVED
                or before.submission is None or isinstance(before.submission.answer, UnknownAnswer)
                or before.review is None or not before.review.approved
                or after is None or after.status != Status.APPLIED or after.applied_revision_id != revision.id
                or correction.answer_id != before.submission.id or correction.expert_id != before.submission.expert_id
                or correction.reviewer_id != before.review.reviewer_id
                or correction.reason != before.submission.reason
                or correction.applied_at < before.review.reviewed_at
                or correction.changes != plan_correction(parent.extraction, before, before.submission)
            ):
                raise PersistenceConflict("The revision must apply the exact previously approved answers")
        if revision.extraction != apply_claim_changes(parent.extraction, revision.corrections):
            raise PersistenceConflict("The revision changes more than its approved corrections")

    def save(self, draft: ClarificationDraft, *, expected_version: int | None) -> None:
        self._save(draft, expected_version=expected_version)

    @staticmethod
    def can_recover_extraction(draft: ClarificationDraft | None) -> bool:
        """Only untouched, unpublished failed extraction revisions are eligible."""
        if draft is None:
            return False
        current = draft.current_revision
        actionless = (current.extraction.status == "draft"
                      and not any(claim.kind == "action" for claim in current.extraction.claims)
                      and any(issue.rule_id == "procedure.no_actions" for issue in current.validation.issues))
        return bool((current.extraction.status in {"partial", "invalid_output"} or actionless)
                    and not draft.current_revision.extraction.processing_failures
                    and draft.current_revision.validation.status == TacitVerifyStatus.FAILED
                    and not any(revision.corrections for revision in draft.revisions)
                    and all(case.submission is None and case.review is None for case in draft.cases))

    def recover_extraction(self, job: StoredProcessingJob) -> DraftRevision | None:
        """Append a validated successor using the exact committed extraction of a running retry.

        No public mutation accepts replacement claims. The job and draft CAS guards
        prevent replacing expert work or publishing a stale recovery.
        """
        jobs = DynamoProcessingJobRepository(self.owner)
        draft = self.load(job.job.id)
        if not self.can_recover_extraction(draft):
            raise PersistenceConflict("The failed draft was reviewed or is not recoverable")
        if (jobs.get(job.job.id) != job or job.job.status != ProcessingJobStatus.RUNNING
                or job.job.stage != ProcessingStage.VALIDATING or job.job.attempt < 2 or job.evidence_job is None
                or job.evidence_job.status != ProcessingJobStatus.COMPLETED):
            raise PersistenceConflict("Recovery requires the current running extraction retry")
        extraction = jobs.get_extraction(job.job.id)
        outcome = jobs.get_outcome(job.job.id)
        if (extraction is None or extraction.status != "draft" or extraction.processing_failures
                or outcome is None or outcome.failures):
            raise PersistenceConflict("Recovery requires complete saved evidence and a grounded draft")
        parent = draft.current_revision
        # A retry may re-extract claims, never replace the underlying recording evidence.
        if any(getattr(parent.extraction, field) != getattr(extraction, field) for field in
               ("job_id", "source_video_id", "evidence", "aligned_events", "unresolved_candidates", "processing_failures")):
            raise PersistenceConflict("Recovery must use the same authoritative evidence")
        refs, records = collect_evidence(outcome)
        try:
            grounded = ground_claims(ModelDraft(claims=[
                ClaimDraft.model_validate(item.model_dump(include=set(ClaimDraft.model_fields)))
                for item in extraction.claims
            ]), refs, records)
        except ValueError as exc:
            raise PersistenceConflict("Recovery claims no longer match the saved evidence") from exc
        if grounded != extraction.claims or {ref.id: ref for ref in extraction.evidence} != refs:
            raise PersistenceConflict("Recovery claims or citations differ from the saved evidence")
        graph = build_cookgraph(extraction)
        validation = validate_cookgraph(graph)
        if validation.status not in {TacitVerifyStatus.PASSED, TacitVerifyStatus.REQUIRES_CLARIFICATION}:
            return None
        now = datetime.now(timezone.utc)
        revision = DraftRevision(
            id=stable_id("extraction-recovery-v1", [draft.id, parent.id, graph.document.id, job.version]),
            parent_id=parent.id, created_at=now, extraction=extraction, graph=graph.document, validation=validation,
        )
        for case in draft.cases:
            if case.status == Status.PENDING:
                case.status = Status.SUPERSEDED
                case.superseded_at = now
                case.superseded_by = revision.id
                case.superseded_reason = "Replaced by a revalidated extraction of the same evidence"
        draft.revisions.append(revision)
        draft.current_revision_id = revision.id
        draft.cases.extend(_case_for(revision, request) for request in validation.clarification_requests)
        draft.version += 1
        guard = self.owner.table.check(self.owner.pk, jobs._head(job.job.id),
                                       "write_version = :version", {":version": job.version})
        self._save(draft, expected_version=draft.version - 1, guard=guard, extraction_recovery=True)
        return revision

    def append_relay(self, draft, case, publication, version):
        """Only this entry point can append a submitted proposal, guarded by live consent."""
        if (draft.id != publication.draft_id or draft.current_revision_id != publication.revision_id
                or draft.current_revision.graph.id != publication.graph_id
                or case.revision_id != draft.current_revision_id or case.status != Status.ANSWERED
                or not case.request.id.startswith("relay:") or case.review or not case.submission
                or not case.request.evidence):
            raise PersistenceConflict("Invalid proposal")
        guard = self.owner.table.check(self.owner.pk, "RELAY#" + token(publication.id),
            "write_version = :v AND relay_enabled = :on", {":v": version, ":on": True})
        draft.cases.append(case)
        draft.version += 1
        self._save(draft, expected_version=draft.version - 1, relay_case=case, guard=guard)

    def _save(self, draft, *, expected_version, relay_case=None, guard=None, extraction_recovery=False):
        if draft.version != (expected_version or 0) + 1 or not draft.revisions:
            raise ConcurrentDraftUpdate("The submitted draft version is invalid")
        ordered = draft.revisions
        if (ordered[-1].id != draft.current_revision_id or len({item.id for item in ordered}) != len(ordered)
            or any(item.parent_id != (ordered[i - 1].id if i else None) for i, item in enumerate(ordered))):
            raise PersistenceConflict("Draft revisions must form a single append-only lineage")
        source_id = ordered[0].extraction.source_video_id
        source_key = self.owner.original_key(source_id)
        for revision in ordered:
            if {revision.extraction.source_video_id, revision.graph.source_video_id, revision.validation.source_video_id} != {source_id}:
                raise PermissionError("The draft contains a revision for a different source")
        case_data = json_bytes([case.model_dump(mode="json") for case in draft.cases])
        cases_ref = self.owner.reference(f"{self._scope(draft.id)}/clarification", case_data)
        planned = {revision.id: self._plan(draft.id, revision) for revision in ordered}
        fingerprint = digest(json_bytes([
            [meta.model_dump(mode="json") for meta, _ in planned.values()], cases_ref.sha256,
        ]))
        head = self._head(draft.id)
        version = head["write_version"] if head else None
        if head and version == draft.version and head["fingerprint"] == fingerprint:
            return
        if version != expected_version:
            raise ConcurrentDraftUpdate("The draft changed. Reload before trying again.")
        committed = self._revisions(draft.id, version) if head else {}
        if any(key not in planned or planned[key][0] != value for key, value in committed.items()):
            raise PersistenceConflict("Committed recipe revisions are immutable")
        new = [revision for revision in ordered if revision.id not in committed]
        if (head and head["source_id"] != source_id) or (
            new and (len(new) != 1 or new[0].parent_id != (head["current_revision_id"] if head else None))
        ) or (head and not new and draft.current_revision_id != head["current_revision_id"]):
            raise PersistenceConflict("Only one successor of the current revision may be saved")

        index = _case_index(draft.cases)
        self._check_cases(draft, head["case_index"] if head else {}, index, relay_case)
        if extraction_recovery:
            if not head or len(new) != 1 or new[0].corrections or guard is None:
                raise PersistenceConflict("Invalid extraction recovery transition")
        else:
            self._check_corrections(draft, head)
        self.owner.check_evidence(source_id, source_key, *draft.cases, *new)
        item = {
            "PK": self.owner.pk, "SK": self.head_key(draft.id), "draft_id": draft.id, "owner_id": self.owner.owner_id,
            "source_id": source_id, "write_version": draft.version, "current_revision_id": draft.current_revision_id,
            "cases": cases_ref.model_dump(mode="json"), "case_index": index, "fingerprint": fingerprint,
        }
        if len(json_bytes(item)) > 350_000:
            raise PersistenceError("Draft lifecycle metadata exceeds the single-item size budget")

        table = self.owner.table
        writes = [table.put(item, ABSENT if head is None else "write_version = :version",
                            None if head is None else {":version": expected_version})]
        for revision in new:
            meta, artifacts = planned[revision.id]
            for ref, payload in artifacts:
                self.owner.write(ref, payload)
            writes.append(table.put({
                "PK": self.owner.pk, "SK": self._revision_prefix(draft.id) + token(revision.id),
                "committed_version": draft.version, "revision": meta.model_dump_json(),
            }))
        if not head or head["cases"] != cases_ref.model_dump(mode="json"):
            self.owner.write(cases_ref, case_data)
        try:
            table.commit(*writes, *([guard] if guard else []))
        except PersistenceConflict as exc:
            observed = self._head(draft.id)
            if not observed or observed["write_version"] != draft.version or observed["fingerprint"] != fingerprint:
                raise ConcurrentDraftUpdate("The draft changed. Reload before trying again.") from exc
