"""Speech, visual, and aligned multimodal event contracts."""

from enum import StrEnum

from pydantic import Field, model_validator

from .base import Confidence, ContractId, ContractModel, MediaSeconds
from .evidence import EvidenceReference


class GestureKind(StrEnum):
    STIR = "stir"
    POUR = "pour"
    MIX = "mix"
    KNEAD = "knead"
    CHOP = "chop"
    GRIND = "grind"
    FLIP = "flip"
    TASTE = "taste"
    SPRINKLE = "sprinkle"
    OTHER = "other"


class SpeechEvent(ContractModel):
    id: ContractId
    start_seconds: MediaSeconds
    end_seconds: MediaSeconds
    original_text: str
    normalized_text: str | None = None
    speaker_id: ContractId | None = None
    language: str | None = None
    confidence: Confidence | None = None
    evidence: list[EvidenceReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def end_must_not_precede_start(self) -> "SpeechEvent":
        if self.end_seconds < self.start_seconds:
            raise ValueError("end_seconds must be greater than or equal to start_seconds")
        return self


class VisualEvent(ContractModel):
    id: ContractId
    start_seconds: MediaSeconds
    end_seconds: MediaSeconds
    description: str
    gesture: GestureKind | None = None
    objects: list[str] = Field(default_factory=list)
    confidence: Confidence | None = None
    evidence: list[EvidenceReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def end_must_not_precede_start(self) -> "VisualEvent":
        if self.end_seconds < self.start_seconds:
            raise ValueError("end_seconds must be greater than or equal to start_seconds")
        return self


class AlignedEvent(ContractModel):
    id: ContractId
    start_seconds: MediaSeconds
    end_seconds: MediaSeconds
    speech_event_ids: list[ContractId] = Field(default_factory=list)
    visual_event_ids: list[ContractId] = Field(default_factory=list)
    evidence: list[EvidenceReference] = Field(default_factory=list)
    confidence: Confidence

    @model_validator(mode="after")
    def validate_interval_and_sources(self) -> "AlignedEvent":
        if self.end_seconds < self.start_seconds:
            raise ValueError("end_seconds must be greater than or equal to start_seconds")
        if not self.speech_event_ids and not self.visual_event_ids:
            raise ValueError("an aligned event must reference speech, visual, or both")
        return self
