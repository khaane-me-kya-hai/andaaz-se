"""Amazon Transcribe integration."""

from .service import (
    AudioDurationLimitError,
    AudioInputError,
    TranscriptionError,
    TranscriptionJobFailedError,
    TranscriptionResult,
    TranscriptionResultError,
    TranscriptionService,
    TranscriptionTimeoutError,
    transcribe_audio,
    transcribe_video,
)

__all__ = [
    "AudioInputError",
    "AudioDurationLimitError",
    "TranscriptionError",
    "TranscriptionJobFailedError",
    "TranscriptionResult",
    "TranscriptionResultError",
    "TranscriptionService",
    "TranscriptionTimeoutError",
    "transcribe_audio",
    "transcribe_video",
]
