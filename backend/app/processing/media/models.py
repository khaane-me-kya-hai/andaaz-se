"""Pydantic results returned by local media preprocessing."""

from pydantic import Field, FiniteFloat

from app.schemas import ContractId, ContractModel, MediaSeconds


class VideoMetadata(ContractModel):
    duration_seconds: MediaSeconds
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    frame_rate: FiniteFloat | None = Field(default=None, ge=0)
    has_audio: bool
    video_codec: str
    audio_codec: str | None = None


class ExtractedFrame(ContractModel):
    path: str
    requested_seconds: MediaSeconds
    actual_seconds: MediaSeconds


class PreprocessingResult(ContractModel):
    source_video_id: ContractId
    original_video_path: str
    audio_path: str | None
    video_metadata: VideoMetadata
    generated_artifact_paths: list[str] = Field(default_factory=list)
    frames: list[ExtractedFrame] = Field(default_factory=list)
