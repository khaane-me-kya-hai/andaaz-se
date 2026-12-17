"""Timestamped references that retain source and extraction provenance."""

from enum import StrEnum

from pydantic import model_validator

from .base import ContractId, ContractModel, MediaSeconds


class EvidenceSourceKind(StrEnum):
    SPEECH = "speech"
    VISUAL = "visual"
    VIDEO = "video"
    HUMAN = "human"
    EXTERNAL = "external"


class EvidenceReference(ContractModel):
    id: ContractId
    source_kind: EvidenceSourceKind
    source_id: ContractId
    start_seconds: MediaSeconds | None = None
    end_seconds: MediaSeconds | None = None
    uri: str | None = None
    excerpt: str | None = None

    @model_validator(mode="after")
    def end_must_not_precede_start(self) -> "EvidenceReference":
        if (
            self.start_seconds is not None
            and self.end_seconds is not None
            and self.end_seconds < self.start_seconds
        ):
            raise ValueError("end_seconds must be greater than or equal to start_seconds")
        return self
