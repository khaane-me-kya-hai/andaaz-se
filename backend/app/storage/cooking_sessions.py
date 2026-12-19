"""Owner-scoped CookSync persistence using the existing DynamoDB table."""

from uuid import UUID

from app.processing.cooksync.contracts import SessionRecord
from app.processing.cooksync.tracker import InvalidProgress
from app.storage.artifacts import OwnerStorage


class CookingSessions:
    def __init__(self, owner: OwnerStorage) -> None:
        self.owner = owner

    def get(self, session_id: UUID) -> SessionRecord:
        row = self.owner.table.get(self.owner.pk, f"COOKSYNC#{session_id}")
        if row is None:
            raise KeyError("Cooking session not found")
        record = SessionRecord.model_validate_json(row["session"])
        if record.cook_id != self.owner.owner_id or record.id != session_id:
            raise KeyError("Cooking session not found")
        return record

    def save(self, record: SessionRecord, *, previous: int | None = None) -> None:
        if record.cook_id != self.owner.owner_id:
            raise PermissionError("Cooking session owner mismatch")
        payload = record.model_dump_json()
        # Keep room for a terminal event even if the cook fills the progress log.
        closing = bool(record.events and record.events[-1].observation.source == "manual_confirmation"
                       and record.events[-1].observation.value.kind in {"complete", "abandon"})
        if len(payload.encode("utf-8")) > (320 if closing else 318) * 1024:
            raise InvalidProgress("This session has reached its observation capacity.")
        item = {"PK": self.owner.pk, "SK": f"COOKSYNC#{record.id}", "session": payload,
                "write_version": record.version}
        table = self.owner.table
        write = table.put(item) if previous is None else table.put(
            item, "write_version = :version", {":version": previous},
        )
        table.commit(write)
