"""Personal calibration commands and the shareable publication snapshot."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StringConstraints, model_validator

from app.schemas.base import ContractId, ContractModel

VolumeUnit = Literal["ml", "l"]
UtensilName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Provenance = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Capacity = Annotated[Decimal, Field(gt=0, le=100_000, max_digits=9, decimal_places=3, allow_inf_nan=False)]
CalibrationVersion = Annotated[int, Field(gt=0, strict=True)]


class CalibrationInput(ContractModel):
    name: UtensilName
    aliases: list[UtensilName] = Field(default_factory=list, max_length=12)
    capacity: Capacity
    unit: VolumeUnit
    method: Provenance
    confirmed: StrictBool

    @model_validator(mode="after")
    def unique_names(self) -> "CalibrationInput":
        names = [" ".join(name.casefold().split()) for name in [self.name, *self.aliases]]
        if len(set(names)) != len(names):
            raise ValueError("Utensil name and aliases must be distinct")
        return self


class Calibration(CalibrationInput):
    id: UUID
    version: CalibrationVersion
    updated_at: AwareDatetime


class CalibrationUpdate(CalibrationInput):
    version: CalibrationVersion


class CalibrationRef(ContractModel):
    utensil_id: UUID
    version: CalibrationVersion


class SourceSelection(CalibrationRef):
    claim_id: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class CalibrationBasis(CalibrationRef):
    name: UtensilName
    capacity: Capacity
    unit: VolumeUnit
    method: Provenance
    confirmed_by: ContractId
    confirmed_at: AwareDatetime

    @classmethod
    def from_confirmed(cls, item: Calibration, owner_id: str) -> "CalibrationBasis":
        if not item.confirmed:
            raise ValueError("Confirm the utensil calibration before using it")
        return cls(utensil_id=item.id, version=item.version, name=item.name, capacity=item.capacity,
                   unit=item.unit, method=item.method, confirmed_by=owner_id, confirmed_at=item.updated_at)


class SourceBinding(ContractModel):
    claim_id: ContractId
    calibration: CalibrationBasis
