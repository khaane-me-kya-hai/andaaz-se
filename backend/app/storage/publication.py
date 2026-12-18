"""Explicit publication into the owner's private family cookbook."""

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Literal

from pydantic import AwareDatetime, Field

from app.processing.clarification import ClarificationLifecycle as CaseStatus, DraftRevision, UnknownAnswer
from app.processing.clarification.contracts import Wording
from app.processing.graph import ProceduralCookGraph, build_cookgraph
from app.processing.graph.contracts import stable_id
from app.processing.translation import matches_source
from app.processing.verification import TacitVerifyStatus, validate_cookgraph
from app.schemas import ContractId, ContractModel, ValidationSeverity
from app.schemas.calibration import CalibrationBasis, SourceBinding, SourceSelection
from app.storage.artifacts import ArtifactReference, token
from app.storage.calibrations import CalibrationRepository
from app.storage.drafts import DynamoClarificationRepository, RecipeDraftMetadata, RevisionMetadata
from app.storage.dynamodb import PersistenceConflict, PersistenceError

PublicationOperation = Literal["read", "approve", "publish"]
PublicationAuthorization = Callable[[str, str, PublicationOperation], bool]


class PublicationNotReady(ValueError):
    """The persisted revision does not meet private publication requirements."""


class PublicationApproval(ContractModel):
    id: ContractId
    draft_id: ContractId
    revision_id: ContractId
    draft_version: int
    graph_sha256: ContractId
    validation_sha256: ContractId
    title: Wording
    approved_by: ContractId
    approved_at: AwareDatetime
    source_utensils: list[SourceBinding] = Field(default_factory=list)


class PublishedRecipeMetadata(ContractModel):
    id: ContractId
    draft_id: ContractId
    revision_id: ContractId
    source_video_id: ContractId
    owner_id: ContractId
    title: Wording
    visibility: Literal["private"] = "private"
    graph_id: ContractId
    graph_artifact: ArtifactReference
    validation_artifact: ArtifactReference
    approval_id: ContractId
    approved_by: ContractId
    approved_at: AwareDatetime
    published_by: ContractId
    published_at: AwareDatetime
    source_utensils: list[SourceBinding] = Field(default_factory=list)


class RecipePublicationService:
    """Only trusted actor IDs may be passed after future API authentication."""

    def __init__(
        self, drafts: DynamoClarificationRepository, *, authorize: PublicationAuthorization,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.drafts = drafts
        self._owner = drafts.owner
        self._authorize = authorize
        self._clock = clock

    def _access(self, actor: str, draft: str, operation: PublicationOperation) -> None:
        if not actor or actor.strip() != actor or not self._authorize(actor, draft, operation):
            raise PermissionError("The actor is not authorized for the requested recipe operation")

    def _current(self, draft_id: str, revision_id: str) -> RecipeDraftMetadata:
        head = self.drafts.get_metadata(draft_id)
        if head is None or head.current_revision_id != revision_id:
            raise PublicationNotReady("Only the current persisted draft revision can be approved or published")
        return head

    def _guard(self, head: RecipeDraftMetadata) -> dict:
        return self._owner.table.check(
            self._owner.pk, self.drafts.head_key(head.draft_id),
            "write_version = :version AND current_revision_id = :revision",
            {":version": head.version, ":revision": head.current_revision_id},
        )

    def _eligible(self, head: RecipeDraftMetadata) -> tuple[RevisionMetadata, DraftRevision]:
        bundle = self.drafts.get_revision_bundle(head.draft_id, head.current_revision_id)
        if bundle is None:
            raise PublicationNotReady("The draft revision has no committed artifacts")
        meta, revision = bundle
        validation = revision.validation
        if (
            revision.graph.source_video_id != head.source_video_id or revision.graph.id != validation.graph_id
            or validation.source_video_id != head.source_video_id or validation.status != TacitVerifyStatus.PASSED
            or validation.clarification_requests or validation.processing_failures
            or any(issue.severity == ValidationSeverity.ERROR or issue.requires_human_clarification for issue in validation.issues)
        ):
            raise PublicationNotReady("The exact revision needs successful validation and resolved blocking issues")

        rebuilt = build_cookgraph(revision.extraction).document
        if rebuilt != revision.graph or validate_cookgraph(ProceduralCookGraph(revision.graph)) != validation:
            raise PublicationNotReady("Stored validation does not match the current graph and extraction")
        cases = {case.id: case for case in self.drafts.list_cases(head.draft_id)}
        if any(case.revision_id == revision.id and case.status in {CaseStatus.PENDING, CaseStatus.ANSWERED, CaseStatus.APPROVED}
               for case in cases.values()):
            raise PublicationNotReady("Current clarification or approved corrections remain pending")
        for correction in revision.corrections:
            case = cases.get(correction.case_id)
            if (
                case is None or case.applied_revision_id != revision.id or case.status != CaseStatus.APPLIED
                or case.submission is None or isinstance(case.submission.answer, UnknownAnswer)
                or case.submission.id != correction.answer_id or case.review is None or not case.review.approved
                or case.submission.expert_id != correction.expert_id or case.review.reviewer_id != correction.reviewer_id
            ):
                raise PublicationNotReady("The corrected revision lacks applied approval provenance")
        return meta, revision

    def _source_snapshots(
        self, revision: DraftRevision, selections: tuple[SourceSelection, ...],
    ) -> tuple[list[SourceBinding], list[dict]]:
        claims = {claim.id: claim for claim in revision.extraction.claims}
        linked = {edge.target.removeprefix("claim:") for edge in revision.graph.edges if edge.relation == "has_quantity"}
        if len(selections) > 50 or len({item.claim_id for item in selections}) != len(selections):
            raise PublicationNotReady("Select at most one source utensil per quantity, up to 50")
        repository = CalibrationRepository(self._owner)
        bindings = []
        guards = {}
        for selection in sorted(selections, key=lambda item: item.claim_id):
            item = repository.current(selection.utensil_id, selection.version)
            if (selection.claim_id not in linked or not item.confirmed
                    or not matches_source(claims[selection.claim_id], item)):
                raise PublicationNotReady("A source utensil must have a confirmed calibration and match the quantity wording")
            bindings.append(SourceBinding(
                claim_id=selection.claim_id, calibration=CalibrationBasis.from_confirmed(item, self._owner.owner_id),
            ))
            guards[item.id] = repository.guard(item)
        return bindings, list(guards.values())

    @staticmethod
    def _approval_key(draft: str, key: str) -> str:
        return f"APPROVAL#{token(draft)}#{token(key)}"

    @staticmethod
    def _history_key(draft: str, revision: str) -> str:
        return f"PUBLICATION#{token(draft)}#{token(revision)}"

    @staticmethod
    def _published_key(draft: str) -> str:
        return f"PUBLISHED#{token(draft)}"

    def approve(
        self, draft_id: str, revision_id: str, *, actor_id: str, title: str,
        source_utensils: tuple[SourceSelection, ...] = (),
    ) -> PublicationApproval:
        self._access(actor_id, draft_id, "approve")
        head = self._current(draft_id, revision_id)
        meta, revision = self._eligible(head)
        bindings, calibration_guards = self._source_snapshots(revision, source_utensils) if source_utensils else ([], [])
        identity = [draft_id, revision_id, head.version, actor_id, title.strip()]
        if bindings:
            identity.append([item.model_dump(mode="json") for item in bindings])
        approval = PublicationApproval(
            id=stable_id("publication-approval-v1", identity),
            draft_id=draft_id, revision_id=revision_id, draft_version=head.version, graph_sha256=meta.graph.sha256,
            validation_sha256=meta.validation.sha256, title=title, approved_by=actor_id, approved_at=self._clock(),
            source_utensils=bindings,
        )
        table = self._owner.table
        key = self._approval_key(draft_id, approval.id)
        try:
            table.commit(self._guard(head), *calibration_guards, table.put({
                "PK": self._owner.pk, "SK": key, "approval_id": approval.id, "approval": approval.model_dump_json(),
            }))
        except PersistenceConflict:
            if self._current(draft_id, revision_id) != head:
                raise PublicationNotReady("The draft changed while approval was being recorded") from None
            stored = table.get(self._owner.pk, key)
            if stored is None:
                raise
            return PublicationApproval.model_validate_json(stored["approval"])
        return approval

    def _published(self, draft: str, revision: str | None = None) -> PublishedRecipeMetadata | None:
        key = self._history_key(draft, revision) if revision else self._published_key(draft)
        item = self._owner.table.get(self._owner.pk, key)
        return PublishedRecipeMetadata.model_validate_json(item["publication"]) if item else None

    def publish(
        self, draft_id: str, revision_id: str, approval_id: str, *, actor_id: str,
    ) -> PublishedRecipeMetadata:
        self._access(actor_id, draft_id, "publish")
        existing = self._published(draft_id, revision_id)
        if existing:
            if existing.approval_id != approval_id:
                raise PublicationNotReady("This revision was already published with a different approval")
            return existing

        head = self._current(draft_id, revision_id)
        table = self._owner.table
        key = self._approval_key(draft_id, approval_id)
        item = table.get(self._owner.pk, key)
        if not item:
            raise PublicationNotReady("An explicit revision-bound publication approval is required")
        approval = PublicationApproval.model_validate_json(item["approval"])
        meta, _ = self._eligible(head)
        if (
            approval.id != approval_id or approval.draft_id != draft_id or approval.revision_id != revision_id
            or approval.draft_version != head.version or approval.graph_sha256 != meta.graph.sha256
            or approval.validation_sha256 != meta.validation.sha256
        ):
            raise PublicationNotReady("The publication approval targets a stale or different validation snapshot")
        when = self._clock()
        if when.utcoffset() is None or when < approval.approved_at:
            raise ValueError("Publication must have a timezone-aware time at or after approval")
        published = PublishedRecipeMetadata(
            id=stable_id("published-recipe-v1", [draft_id, revision_id]), draft_id=draft_id, revision_id=revision_id,
            source_video_id=head.source_video_id, owner_id=head.owner_id, title=approval.title,
            graph_id=meta.graph_id, graph_artifact=meta.graph, validation_artifact=meta.validation,
            approval_id=approval.id, approved_by=approval.approved_by, approved_at=approval.approved_at,
            published_by=actor_id, published_at=when,
            source_utensils=approval.source_utensils,
        )
        value = {"PK": self._owner.pk, "publication": published.model_dump_json(), "revision_id": revision_id}
        try:
            table.commit(
                self._guard(head),
                table.check(self._owner.pk, key, "approval_id = :approval", {":approval": approval.id}),
                table.put({**value, "SK": self._history_key(draft_id, revision_id)}),
                table.put({**value, "SK": self._published_key(draft_id)}, condition=None),
            )
        except PersistenceConflict:
            existing = self._published(draft_id, revision_id)
            if existing and existing.approval_id == approval_id:
                return existing
            raise PublicationNotReady("The draft or approval changed before private publication committed") from None
        return published

    def get_published(
        self, draft_id: str, *, actor_id: str, revision_id: str | None = None,
    ) -> PublishedRecipeMetadata | None:
        self._access(actor_id, draft_id, "read")
        return self._published(draft_id, revision_id)

    def get_published_revision(self, draft_id: str, *, actor_id: str) -> DraftRevision | None:
        publication = self.get_published(draft_id, actor_id=actor_id)
        if publication is None:
            return None
        revision = self.drafts.get_revision(draft_id, publication.revision_id)
        if revision is None:
            raise PersistenceError("The published recipe's committed revision is missing")
        return revision

    def list_authorized_recipes(self, *, actor_id: str) -> list[RecipeDraftMetadata]:
        if not actor_id or actor_id.strip() != actor_id:
            raise PermissionError("A trusted actor ID is required")
        return [item for item in self.drafts.list_recipes() if self._authorize(actor_id, item.draft_id, "read")]
