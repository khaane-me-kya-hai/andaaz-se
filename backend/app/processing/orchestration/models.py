"""Serializable checkpoints and results for a processing job."""

from datetime import datetime

from pydantic import Field

from app.processing.alignment import AlignmentResult
from app.processing.clarification import ClarificationSession
from app.processing.evidence import EvidenceRetrievalOutcome
from app.processing.extraction import ExtractionResult
from app.processing.graph import CookGraphBuildResult
from app.processing.media import PreprocessingResult
from app.processing.sampling import SamplingResult
from app.processing.transcription import TranscriptionResult
from app.processing.verification import VerificationOutcome
from app.processing.vision import VisionAnalysisResult
from app.schemas import (
    ContractId, ContractModel, MediaSeconds, ProcessingJob, ProcessingStage, ProcessingStageEvent,
)


class ProcessingError(ContractModel):
    stage: ProcessingStage
    code: str
    message: str
    retryable: bool = False


class ProcessingUsage(ContractModel):
    source_duration_seconds: MediaSeconds = 0
    transcription_duration_limit_seconds: MediaSeconds = 300
    frame_budget: int = Field(default=30, ge=1)
    inference_request_budget: int = Field(default=10, ge=0)
    retrieval_attempt_limit: int = Field(default=2, ge=0, le=2)
    extraction_turn_limit: int = Field(default=2, ge=1)
    extraction_token_budget: int = Field(default=6000, ge=1)
    initial_frames: int = Field(default=0, ge=0)
    additional_retrieval_frames: int = Field(default=0, ge=0)
    total_frames: int = Field(default=0, ge=0)
    visual_inference_requests: int = Field(default=0, ge=0)
    visual_input_tokens: int = Field(default=0, ge=0)
    visual_output_tokens: int = Field(default=0, ge=0)
    extraction_invocations: int = Field(default=0, ge=0)
    extraction_input_tokens: int = Field(default=0, ge=0)
    extraction_output_tokens: int = Field(default=0, ge=0)
    transcription_cache_hit: bool = False
    sampling_cache_hit: bool = False
    vision_cache_hit: bool = False
    extraction_cache_hit: bool = False


class ProcessingArtifacts(ContractModel):
    """Intermediate outputs remain independently available after a later failure."""

    source_video_id: ContractId
    source_key: str
    source_sha256: str | None = None
    preprocessing: PreprocessingResult | None = None
    sampling: SamplingResult | None = None
    transcription: TranscriptionResult | None = None
    vision: VisionAnalysisResult | None = None
    alignment: AlignmentResult | None = None
    retrieval: EvidenceRetrievalOutcome | None = None
    extraction: ExtractionResult | None = None
    graph: CookGraphBuildResult | None = None
    verification: VerificationOutcome | None = None
    clarification: ClarificationSession | None = None


class ProcessingRun(ContractModel):
    """Job, owner scope, stage history and serializable intermediate artifacts."""

    job: ProcessingJob
    repository_version: int = Field(default=0, ge=0)
    owner_id: ContractId
    idempotency_key: ContractId
    config_fingerprint: ContractId
    artifacts: ProcessingArtifacts
    stage_history: list[ProcessingStageEvent] = Field(default_factory=list)
    errors: list[ProcessingError] = Field(default_factory=list)
    usage: ProcessingUsage = Field(default_factory=ProcessingUsage)

