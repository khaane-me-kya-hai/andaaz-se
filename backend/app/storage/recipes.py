"""Durable clarification ledgers and immutable recipe revision history."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from app.processing.clarification.models import ClarificationItem, ClarificationSession, RecipeRevision
from app.schemas import ContractModel
from app.schemas import ConfirmedUtensilCapacity
from app.storage.artifacts import ArtifactReference, OwnerStorage, digest, json_bytes, token
from app.storage.dynamodb import ABSENT, PersistenceConflict, PersistenceError


class ClarificationLedger(ContractModel):
    id: str
    recipe_id: str
    source_video_id: str
    status: str
    workflow_version: int = Field(ge=1)
    current_revision_id: str
    revision_ids: list[str]
    items: list[ClarificationItem] = Field(default_factory=list)
    approved_utensil_capacities: list[ConfirmedUtensilCapacity] = Field(default_factory=list)


class StoredRecipeRevision(ContractModel):
    recipe_id: str
    revision_id: str
    revision_number: int = Field(ge=1)
    source_video_id: str
    artifact: ArtifactReference
    draft_sha256: str
    graph_sha256: str
    validation_sha256: str


class StoredRecipeHead(ContractModel):
    recipe_id: str
    source_video_id: str
    current_revision_id: str
    workflow_version: int = Field(ge=1)
    write_version: int = Field(ge=1)
    validation_status: str
    ledger: ArtifactReference


class RecipeHeadPage(ContractModel):
    items: list[StoredRecipeHead]
    next_cursor: str | None = None


class DynamoRecipeRepository:
    """Owner-scoped recipe persistence. Revision artifacts never mutate."""

    def __init__(self, owner: OwnerStorage) -> None:
        self.owner = owner
        self.table = owner.table

    @staticmethod
    def head_key(recipe_id: str) -> str:
        return f"RECIPE#{token(recipe_id)}"

    @staticmethod
    def revision_key(recipe_id: str, revision_id: str) -> str:
        return f"REV#{token(recipe_id)}#{token(revision_id)}"

    @staticmethod
    def ledger_key(recipe_id: str, workflow_version: int) -> str:
        return f"CLARIFICATION#{token(recipe_id)}#{workflow_version:020d}"

    @staticmethod
    def _ledger(session: ClarificationSession) -> ClarificationLedger:
        return ClarificationLedger(
            id=session.id, recipe_id=session.recipe_id, source_video_id=session.source_video_id,
            status=session.status.value, workflow_version=session.workflow_version,
            current_revision_id=session.current_revision_id,
            revision_ids=[revision.revision_id for revision in session.revisions],
            items=session.items,
            approved_utensil_capacities=session.approved_utensil_capacities,
        )

    def _write_revision(self, recipe_id: str, revision: RecipeRevision, source_key: str) -> StoredRecipeRevision:
        if revision.draft.source_video_id not in {source_key.split("/")[1]}:
            raise PermissionError("Recipe revision belongs to a different registered video")
        if revision.graph.source_video_id != revision.draft.source_video_id or revision.verification.source_video_id != revision.draft.source_video_id:
            raise PermissionError("Recipe revision graph or validation belongs to another source")
        if revision.graph.draft_recipe_id != revision.draft.id or revision.verification.draft_recipe_id != revision.draft.id:
            raise PermissionError("Recipe revision graph or validation does not match its draft")
        self.owner.check_evidence(revision.draft.source_video_id, source_key, revision)
        payload = json_bytes(revision)
        scope = f"drafts/{token(recipe_id)}/revisions/{token(revision.revision_id)}"
        ref = self.owner.reference(scope, payload)
        self.owner.write(ref, payload)
        return StoredRecipeRevision(
            recipe_id=recipe_id, revision_id=revision.revision_id,
            revision_number=revision.revision_number, source_video_id=revision.draft.source_video_id,
            artifact=ref, draft_sha256=digest(json_bytes(revision.draft)),
            graph_sha256=digest(json_bytes(revision.graph)),
            validation_sha256=digest(json_bytes(revision.verification)),
        )

    def _load_revision(self, recipe_id: str, revision_id: str) -> tuple[StoredRecipeRevision, RecipeRevision] | None:
        item = self.table.get(self.owner.pk, self.revision_key(recipe_id, revision_id))
        if item is None:
            return None
        try:
            stored = StoredRecipeRevision.model_validate_json(item["revision"])
        except (KeyError, ValueError) as exc:
            raise PersistenceError("The recipe revision metadata is invalid") from exc
        if stored.recipe_id != recipe_id or stored.revision_id != revision_id:
            raise PersistenceError("The recipe revision metadata has a mismatched identity")
        revision = self.owner.read_model(stored.artifact, RecipeRevision)
        if (
            revision.revision_id != revision_id
            or revision.draft.source_video_id != stored.source_video_id
            or revision.graph.source_video_id != stored.source_video_id
            or digest(json_bytes(revision.draft)) != stored.draft_sha256
            or digest(json_bytes(revision.graph)) != stored.graph_sha256
            or digest(json_bytes(revision.verification)) != stored.validation_sha256
        ):
            raise PersistenceError("The recipe revision artifact failed its identity or digest checks")
        return stored, revision

    def save(
        self, session: ClarificationSession, *, expected_workflow_version: int | None = None,
    ) -> ClarificationSession:
        """Commit a new ledger checkpoint and any newly approved immutable revision."""
        self.owner.original_key(session.source_video_id)
        if session.recipe_id != session.current_draft.source_draft_id and session.current_draft.source_draft_id:
            raise PermissionError("Recipe session draft identity does not match the recipe")
        if session.current_draft.source_video_id != session.source_video_id:
            raise PermissionError("Recipe session belongs to a different source video")
        if not session.revisions or session.current_revision_id not in {r.revision_id for r in session.revisions}:
            raise ValueError("The current recipe revision is missing from the immutable history")
        if len(session.revisions) > 90:
            raise ValueError("A session cannot commit more than 90 revision references in one checkpoint")
        head_key = self.head_key(session.recipe_id)
        current_item = self.table.get(self.owner.pk, head_key)
        current = StoredRecipeHead.model_validate_json(current_item["head"]) if current_item else None
        expected = expected_workflow_version
        if current is None:
            if expected not in (None, 0):
                raise PersistenceConflict("Recipe session does not exist at the expected workflow version")
            write_version = 1
        else:
            if current.recipe_id != session.recipe_id or current.source_video_id != session.source_video_id:
                raise PermissionError("A recipe head cannot change owner or source")
            if expected is None:
                raise ValueError("expected_workflow_version is required when updating a recipe session")
            if current.workflow_version != expected:
                # Exact replay after a lost successful response is safe.
                if session.workflow_version == current.workflow_version:
                    recovered = self.get(session.recipe_id)
                    if recovered == session:
                        return recovered
                raise PersistenceConflict("Clarification workflow changed. Reload before saving.")
            if session.workflow_version != expected + 1:
                raise PersistenceConflict("Clarification workflow must advance exactly one version")
            write_version = current.write_version + 1

        original_key = self.owner.original_key(session.source_video_id)
        current_revision = next(r for r in session.revisions if r.revision_id == session.current_revision_id)
        revision_records: list[StoredRecipeRevision] = []
        new_revision_item: dict[str, Any] | None = None
        for revision in session.revisions:
            existing = self._load_revision(session.recipe_id, revision.revision_id)
            if existing is not None:
                existing_stored, existing_revision = existing
                if existing_revision != revision:
                    raise PersistenceConflict("An immutable recipe revision ID already contains different content")
                revision_records.append(existing_stored)
                continue
            if revision.revision_id != session.current_revision_id:
                raise PersistenceError("An earlier immutable recipe revision is missing")
            stored = self._write_revision(session.recipe_id, revision, original_key)
            if revision.revision_id == session.current_revision_id:
                new_revision_item = {
                    "PK": self.owner.pk, "SK": self.revision_key(session.recipe_id, revision.revision_id),
                    "recipe_id": session.recipe_id, "revision_id": revision.revision_id,
                    "revision": stored.model_dump_json(),
                }
            revision_records.append(stored)
        if not any(item.revision_id == session.current_revision_id for item in revision_records):
            raise PersistenceError("The current revision was not durably staged")

        self.owner.check_evidence(session.source_video_id, original_key, session)
        ledger = self._ledger(session)
        ledger_payload = json_bytes(ledger)
        ledger_ref = self.owner.reference(f"drafts/{token(session.recipe_id)}/clarification", ledger_payload)
        self.owner.write(ledger_ref, ledger_payload)
        head = StoredRecipeHead(
            recipe_id=session.recipe_id, source_video_id=session.source_video_id,
            current_revision_id=session.current_revision_id,
            workflow_version=session.workflow_version, write_version=write_version,
            validation_status=session.current_verification.status.value, ledger=ledger_ref,
        )
        head_item = {
            "PK": self.owner.pk, "SK": head_key, "recipe_id": session.recipe_id,
            "source_video_id": session.source_video_id, "current_revision_id": session.current_revision_id,
            "write_version": write_version, "workflow_version": session.workflow_version,
            "validation_status": session.current_verification.status.value,
            "head": head.model_dump_json(),
        }
        ledger_item = {
            "PK": self.owner.pk, "SK": self.ledger_key(session.recipe_id, session.workflow_version),
            "recipe_id": session.recipe_id, "workflow_version": session.workflow_version,
            "ledger": ledger_ref.model_dump_json(),
        }
        operations: list[dict[str, Any]] = []
        if current is None:
            operations.append(self.table.put(head_item))
        else:
            operations.append(self.table.put(
                head_item, "write_version = :version AND current_revision_id = :revision",
                {":version": current.write_version, ":revision": current.current_revision_id},
            ))
        operations.append(self.table.put(ledger_item))
        if new_revision_item is not None:
            operations.append(self.table.put(new_revision_item))
        try:
            self.table.commit(*operations)
        except PersistenceConflict:
            current_after = self.get(session.recipe_id)
            if current_after == session:
                return current_after
            raise PersistenceConflict("The recipe revision or clarification ledger changed before commit") from None
        except PersistenceError:
            current_after = self.get(session.recipe_id)
            if current_after == session:
                return current_after
            raise
        return session

    def get(self, recipe_id: str) -> ClarificationSession | None:
        item = self.table.get(self.owner.pk, self.head_key(recipe_id))
        if item is None:
            return None
        try:
            head = StoredRecipeHead.model_validate_json(item["head"])
        except (KeyError, ValueError) as exc:
            raise PersistenceError("The recipe head metadata is invalid") from exc
        if head.recipe_id != recipe_id:
            raise PersistenceError("Recipe head identity does not match its requested ID")
        ledger = self.owner.read_model(head.ledger, ClarificationLedger)
        if ledger.recipe_id != recipe_id or ledger.source_video_id != head.source_video_id:
            raise PersistenceError("Clarification ledger identity does not match its recipe head")
        revisions: list[RecipeRevision] = []
        for revision_id in ledger.revision_ids:
            found = self._load_revision(recipe_id, revision_id)
            if found is None:
                raise PersistenceError(f"Committed recipe revision is missing: {revision_id}")
            revisions.append(found[1])
        current = next((r for r in revisions if r.revision_id == head.current_revision_id), None)
        if current is None:
            raise PersistenceError("The current recipe revision is missing from its immutable history")
        if (ledger.workflow_version != head.workflow_version
                or ledger.current_revision_id != head.current_revision_id
                or current.verification.status.value != head.validation_status):
            raise PersistenceError("Recipe head and clarification ledger point to different revisions")
        try:
            return ClarificationSession.model_validate({
                "id": ledger.id, "recipe_id": ledger.recipe_id, "source_video_id": ledger.source_video_id,
                "status": ledger.status, "workflow_version": ledger.workflow_version,
                "current_revision_id": ledger.current_revision_id, "current_draft": current.draft,
                "current_graph": current.graph, "current_verification": current.verification,
                "items": ledger.items, "revisions": revisions,
                "approved_utensil_capacities": ledger.approved_utensil_capacities,
            })
        except ValueError as exc:
            raise PersistenceError("Clarification ledger cannot be restored to its shared contract") from exc

    def get_revision(self, recipe_id: str, revision_id: str) -> RecipeRevision | None:
        found = self._load_revision(recipe_id, revision_id)
        return found[1] if found else None

    def list_recipes(self, *, limit: int = 50, after: str | None = None) -> RecipeHeadPage:
        """List owner-scoped cookbook metadata without loading large S3 artifacts."""
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        rows, cursor = self.table.query_page(self.owner.pk, "RECIPE#", start_after=after, limit=limit)
        heads = [StoredRecipeHead.model_validate_json(row["head"]) for row in rows]
        return RecipeHeadPage(items=heads, next_cursor=cursor)

    def list_revisions(self, recipe_id: str, *, limit: int = 100) -> list[RecipeRevision]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        prefix = f"REV#{token(recipe_id)}#"
        output = []
        for item in self.table.query(self.owner.pk, prefix):
            stored = StoredRecipeRevision.model_validate_json(item["revision"])
            found = self._load_revision(recipe_id, stored.revision_id)
            if found is not None:
                output.append(found[1])
                if len(output) >= limit:
                    break
        return sorted(output, key=lambda revision: revision.revision_number)
