"""Version-checked personal utensil mappings in the existing owner partition."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from app.schemas.calibration import Calibration, CalibrationInput
from app.storage.artifacts import OwnerStorage
from app.storage.dynamodb import PersistenceConflict

_PREFIX = "UTENSIL#"
_CURRENT = "write_version = :version AND utensil_active = :active"


class CalibrationRepository:
    def __init__(self, owner: OwnerStorage) -> None:
        self.owner = owner
        self.table = owner.table

    def list(self) -> list[Calibration]:
        return sorted(
            (Calibration.model_validate_json(row["calibration"])
             for row in self.table.query(self.owner.pk, _PREFIX) if row["utensil_active"]),
            key=lambda item: (item.name.casefold(), item.id),
        )

    def get(self, key: UUID) -> Calibration:
        row = self.table.get(self.owner.pk, _PREFIX + str(key))
        if row is None or not row["utensil_active"]:
            raise KeyError("Utensil mapping not found")
        return Calibration.model_validate_json(row["calibration"])

    def current(self, key: UUID, version: int) -> Calibration:
        item = self.get(key)
        if item.version != version:
            raise PersistenceConflict("The calibration was updated")
        return item

    def guard(self, item: Calibration) -> dict:
        return self.table.check(self.owner.pk, _PREFIX + str(item.id), _CURRENT,
                                {":version": item.version, ":active": True})

    def _row(self, item: Calibration) -> dict:
        return {"PK": self.owner.pk, "SK": _PREFIX + str(item.id), "utensil_active": True,
                "write_version": item.version, "calibration": item.model_dump_json()}

    def create(self, command: CalibrationInput) -> Calibration:
        item = Calibration(**command.model_dump(), id=uuid4(), version=1, updated_at=datetime.now(timezone.utc))
        self.table.commit(self.table.put(self._row(item)))
        return item

    def update(self, key: UUID, version: int, command: CalibrationInput) -> Calibration:
        self.current(key, version)
        item = Calibration(**command.model_dump(include=set(CalibrationInput.model_fields)), id=key,
                           version=version + 1, updated_at=datetime.now(timezone.utc))
        self.table.commit(self.table.put(self._row(item), _CURRENT, {":version": version, ":active": True}))
        return item

    def delete(self, key: UUID, version: int) -> None:
        self.current(key, version)
        # A tombstone keeps stale writes from resurrecting a deleted ID. Published copies live in receipts.
        self.table.commit(self.table.put(
            {"PK": self.owner.pk, "SK": _PREFIX + str(key), "utensil_active": False, "write_version": version + 1},
            _CURRENT, {":version": version, ":active": True},
        ))
