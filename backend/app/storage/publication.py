"""Explicit owner approval and private publication of immutable recipe versions."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Callable

from pydantic import AwareDatetime

from app.processing.clarification.models import ClarificationSession, RecipeRevision
from app.processing.verification import verify_draft
from app.schemas import ContractId, ContractModel, RecipeValidationStatus
from app.processing.graph import build_cookgraph
from app.storage.artifacts import ArtifactReference, OwnerStorage, json_bytes, token
from app.storage.dynamodb import PersistenceConflict, PersistenceError

from .recipes import DynamoRecipeRepository, StoredRecipeRevision


class PublicationNotReady(RuntimeError):
    """The exact recipe revision is not eligible for private publication."""


class RecipePublicationApproval(ContractModel):
    id: ContractId
    recipe_id: ContractId
    revision_id: ContractId
    owner_id: ContractId
    approved_by: ContractId
    approved_at: AwareDatetime
    revision_sha256: str
    graph_sha256: str
    validation_sha256: str


class PublishedRecipe(ContractModel):
    id: ContractId
    recipe_id: ContractId
    revision_id: ContractId
    source_video_id: ContractId
    owner_id: ContractId
    title: str
    visibility: str = "private"
    revision_artifact: ArtifactReference
    approval_id: ContractId
    approved_by: ContractId
    approved_at: AwareDatetime
    published_by: ContractId
    published_at: AwareDatetime


class RecipePublicationService:
    """Private publication workflow, separate from sharing consent and access APIs."""

    def __init__(
        self, recipes: DynamoRecipeRepository, *,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.recipes = recipes
        self.owner: OwnerStorage = recipes.owner
        self.table = self.owner.table
        self._clock = clock

    @staticmethod
    def _approval_key(recipe_id: str, approval_id: str) -> str:
        return f"APPROVAL#{token(recipe_id)}#{token(approval_id)}"

    @staticmethod
    def _history_key(recipe_id: str, revision_id: str) -> str:
        return f"PUBLICATION#{token(recipe_id)}#{token(revision_id)}"

    @staticmethod
    def _published_key(recipe_id: str) -> str:
        return f"PUBLISHED#{token(recipe_id)}"

    def _session(self, recipe_id: str, owner_id: str) -> ClarificationSession:
        self.owner.require_owner(owner_id)
        session = self.recipes.get(recipe_id)
        if session is None:
            raise PublicationNotReady("The recipe has no persisted clarification and revision record")
        return session

    def _eligible(self, recipe_id: str, owner_id: str) -> tuple[ClarificationSession, RecipeRevision, StoredRecipeRevision]:
        session = self._session(recipe_id, owner_id)
        revision = next((item for item in session.revisions if item.revision_id == session.current_revision_id), None)
        stored_pair = self.recipes._load_revision(recipe_id, session.current_revision_id)
        if revision is None or stored_pair is None:
            raise PublicationNotReady("The current immutable recipe revision is missing")
        stored, durable_revision = stored_pair
        if revision != durable_revision:
            raise PersistenceError("The loaded recipe revision differs from its immutable artifact")
        verification = revision.verification
        if (
            revision.draft.source_video_id != session.source_video_id
            or revision.graph.source_video_id != session.source_video_id
            or revision.graph.draft_recipe_id != revision.draft.id
            or verification.source_video_id != session.source_video_id
            or verification.draft_recipe_id != revision.draft.id
            or verification.graph_id != revision.graph.graph.id
            or verification.status != RecipeValidationStatus.VALIDATED
            or not revision.graph.is_valid
            or any(item.question.classification.value == "essential" and item.status.value == "pending"
                   for item in session.items)
        ):
            raise PublicationNotReady("The current revision has unresolved essential validation or clarification issues")
        rebuilt = build_cookgraph(revision.draft)
        revalidated = verify_draft(revision.draft, rebuilt)
        if rebuilt != revision.graph or revalidated != verification:
            raise PublicationNotReady("The stored graph or validation does not match a fresh deterministic check")
        return session, revision, stored

    def approve(
        self, recipe_id: str, revision_id: str, *, owner_id: str, actor_id: str,
    ) -> RecipePublicationApproval:
        self.owner.require_owner(owner_id)
        if actor_id != owner_id:
            raise PermissionError("Only the authenticated owner can approve private publication")
        session, revision, stored = self._eligible(recipe_id, owner_id)
        if revision.revision_id != revision_id:
            raise PublicationNotReady("Approval must target the current persisted recipe revision")
        identity = [recipe_id, revision_id, session.workflow_version, self.owner.owner_token,
                    stored.artifact.sha256, stored.graph_sha256, stored.validation_sha256]
        approval_id = "approval-" + hashlib.sha256(json_bytes(identity)).hexdigest()[:32]
        key = self._approval_key(recipe_id, approval_id)
        existing = self.table.get(self.owner.pk, key)
        if existing:
            return RecipePublicationApproval.model_validate_json(existing["approval"])
        now = self._clock()
        if now.utcoffset() is None:
            raise ValueError("Approval timestamp must be timezone-aware")
        approval = RecipePublicationApproval(
            id=approval_id, recipe_id=recipe_id, revision_id=revision_id,
            owner_id=owner_id, approved_by=actor_id, approved_at=now,
            revision_sha256=stored.artifact.sha256,
            graph_sha256=stored.graph_sha256, validation_sha256=stored.validation_sha256,
        )
        head_key = self.recipes.head_key(recipe_id)
        head_item = self.table.get(self.owner.pk, head_key)
        if head_item is None:
            raise PublicationNotReady("The recipe current revision pointer is missing")
        try:
            self.table.commit(
                self.table.check(
                    self.owner.pk, head_key,
                    "write_version = :version AND current_revision_id = :revision",
                    {":version": head_item["write_version"], ":revision": revision_id},
                ),
                self.table.put({
                    "PK": self.owner.pk, "SK": key, "approval_id": approval_id,
                    "recipe_id": recipe_id, "revision_id": revision_id,
                    "approval": approval.model_dump_json(),
                }),
            )
        except PersistenceConflict:
            current = self.table.get(self.owner.pk, key)
            if current:
                return RecipePublicationApproval.model_validate_json(current["approval"])
            raise PublicationNotReady("The recipe revision changed during owner approval") from None
        except PersistenceError:
            current = self.table.get(self.owner.pk, key)
            if current:
                return RecipePublicationApproval.model_validate_json(current["approval"])
            raise
        return approval

    def publish(
        self, recipe_id: str, revision_id: str, approval_id: str, *,
        owner_id: str, actor_id: str, title: str,
    ) -> PublishedRecipe:
        self.owner.require_owner(owner_id)
        if actor_id != owner_id:
            raise PermissionError("Only the authenticated owner can publish to the private cookbook")
        if not title.strip() or len(title) > 200:
            raise ValueError("A recipe title of 1 to 200 characters is required")
        publication_key = self._history_key(recipe_id, revision_id)
        existing = self.table.get(self.owner.pk, publication_key)
        if existing:
            receipt = PublishedRecipe.model_validate_json(existing["publication"])
            if receipt.approval_id != approval_id:
                raise PublicationNotReady("This recipe revision already has a different publication approval")
            return receipt
        session, revision, stored = self._eligible(recipe_id, owner_id)
        if revision.revision_id != revision_id:
            raise PublicationNotReady("Only the current validated recipe revision can be published")
        approval_item = self.table.get(self.owner.pk, self._approval_key(recipe_id, approval_id))
        if approval_item is None:
            raise PublicationNotReady("Explicit owner approval for this revision is required")
        approval = RecipePublicationApproval.model_validate_json(approval_item["approval"])
        if (
            approval.id != approval_id or approval.recipe_id != recipe_id
            or approval.revision_id != revision_id or approval.owner_id != owner_id
            or approval.revision_sha256 != stored.artifact.sha256
            or approval.graph_sha256 != stored.graph_sha256
            or approval.validation_sha256 != stored.validation_sha256
        ):
            raise PublicationNotReady("Owner approval is stale or bound to a different draft, graph, or validation")
        published_at = self._clock()
        if published_at.utcoffset() is None or published_at < approval.approved_at:
            raise ValueError("Publication timestamp must be timezone-aware and after owner approval")
        receipt = PublishedRecipe(
            id="published-" + hashlib.sha256(json_bytes([recipe_id, revision_id])).hexdigest()[:32],
            recipe_id=recipe_id, revision_id=revision_id, source_video_id=session.source_video_id,
            owner_id=owner_id, title=title.strip(), visibility="private", revision_artifact=stored.artifact,
            approval_id=approval.id, approved_by=approval.approved_by, approved_at=approval.approved_at,
            published_by=actor_id, published_at=published_at,
        )
        head_key = self.recipes.head_key(recipe_id)
        head_item = self.table.get(self.owner.pk, head_key)
        if head_item is None:
            raise PublicationNotReady("The recipe current revision pointer is missing")
        current_pointer = self.table.get(self.owner.pk, self._published_key(recipe_id))
        pointer_version = int(current_pointer["write_version"]) if current_pointer else 0
        pointer = {
            "PK": self.owner.pk, "SK": self._published_key(recipe_id),
            "write_version": pointer_version + 1, "recipe_id": recipe_id,
            "revision_id": revision_id, "publication": receipt.model_dump_json(),
        }
        history = {
            "PK": self.owner.pk, "SK": publication_key,
            "recipe_id": recipe_id, "revision_id": revision_id,
            "publication": receipt.model_dump_json(),
        }
        pointer_condition = "attribute_not_exists(PK)" if pointer_version == 0 else "write_version = :previous"
        pointer_values = None if pointer_version == 0 else {":previous": pointer_version}
        try:
            self.table.commit(
                self.table.check(
                    self.owner.pk, head_key,
                    "write_version = :version AND current_revision_id = :revision",
                    {":version": head_item["write_version"], ":revision": revision_id},
                ),
                self.table.check(
                    self.owner.pk, self._approval_key(recipe_id, approval_id),
                    "approval_id = :approval AND revision_id = :revision",
                    {":approval": approval_id, ":revision": revision_id},
                ),
                self.table.put(history),
                self.table.put(pointer, pointer_condition, pointer_values),
            )
        except PersistenceConflict:
            published = self.table.get(self.owner.pk, publication_key)
            if published:
                recovered = PublishedRecipe.model_validate_json(published["publication"])
                if recovered.approval_id == approval_id:
                    return recovered
            raise PublicationNotReady("The recipe or approval changed before private publication committed") from None
        except PersistenceError:
            published = self.table.get(self.owner.pk, publication_key)
            if published:
                recovered = PublishedRecipe.model_validate_json(published["publication"])
                if recovered.approval_id == approval_id:
                    return recovered
            raise
        return receipt

    def get_published(
        self, recipe_id: str, *, owner_id: str, revision_id: str | None = None,
    ) -> PublishedRecipe | None:
        self.owner.require_owner(owner_id)
        key = self._history_key(recipe_id, revision_id) if revision_id else self._published_key(recipe_id)
        item = self.table.get(self.owner.pk, key)
        return PublishedRecipe.model_validate_json(item["publication"]) if item else None
