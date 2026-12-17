"""FFmpeg and OpenCV media preprocessing integration point."""
"""Local FFmpeg-based media preprocessing."""

from .ffmpeg import (
    MediaBinaryNotFoundError,
    MediaProcessingError,
    extract_audio,
    extract_frame,
    extract_frames,
    preprocess_video,
    probe_video,
)
from .models import ExtractedFrame, PreprocessingResult, VideoMetadata

__all__ = [
    "ExtractedFrame",
    "MediaBinaryNotFoundError",
    "MediaProcessingError",
    "PreprocessingResult",
    "VideoMetadata",
    "extract_audio",
    "extract_frame",
    "extract_frames",
    "preprocess_video",
    "probe_video",
]
