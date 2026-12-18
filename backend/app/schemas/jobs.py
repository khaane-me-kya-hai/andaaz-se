"""Processing job status contract for API and persistence boundaries."""

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from .base import ContractId, ContractModel


class ProcessingStage(StrEnum):
    QUEUED = "queued"
    PREPROCESSING = "preprocessing"
    TRANSCRIBING = "transcribing"
    ANALYZING_VISUALS = "analyzing_visuals"
    ALIGNING = "aligning"
    RETRIEVING_EVIDENCE = "retrieving_evidence"
    EXTRACTING = "extracting"
    VALIDATING = "validating"
    AWAITING_CLARIFICATION = "awaiting_clarification"
    COMPLETED = "completed"
    FAILED = "failed"


class ProcessingJobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_CLARIFICATION = "awaiting_clarification"
    COMPLETED = "completed"
    FAILED = "failed"


class ProcessingJob(ContractModel):
    id: ContractId
    source_video_id: ContractId
    status: ProcessingJobStatus = ProcessingJobStatus.QUEUED
    stage: ProcessingStage = ProcessingStage.QUEUED
    progress_percent: int = Field(default=0, ge=0, le=100)
    created_at: datetime
    updated_at: datetime
    error_message: str | None = None
    attempt: int = Field(default=0, ge=0)
    claim_id: ContractId | None = None
    retryable: bool = False
    error_code: str | None = None
    external_ai_consent: bool = False
    external_ai_consent_provider: Literal["gemini"] | None = None
    external_ai_consent_model: str | None = None
    external_ai_consent_at: datetime | None = None

    @model_validator(mode="after")
    def timestamps_must_be_ordered(self) -> "ProcessingJob":
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must be greater than or equal to created_at")
        if self.status == ProcessingJobStatus.COMPLETED and self.progress_percent != 100:
            raise ValueError("completed jobs must have progress_percent equal to 100")
        if self.status == ProcessingJobStatus.FAILED and not self.error_message:
            raise ValueError("failed jobs must include an error_message")
        consent_metadata = (self.external_ai_consent_provider, self.external_ai_consent_model, self.external_ai_consent_at)
        present = tuple(value is not None for value in consent_metadata)
        if any(present) != all(present) or self.external_ai_consent != all(present):
            raise ValueError("external AI consent and its provider, model, and time must be recorded together")
        return self
