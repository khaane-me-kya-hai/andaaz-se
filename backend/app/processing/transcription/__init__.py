"""Amazon Transcribe integration point for timestamped speech events."""
"""Amazon Transcribe integration."""

from .service import (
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
    "TranscriptionError",
    "TranscriptionJobFailedError",
    "TranscriptionResult",
    "TranscriptionResultError",
    "TranscriptionService",
    "TranscriptionTimeoutError",
    "transcribe_audio",
    "transcribe_video",
]
