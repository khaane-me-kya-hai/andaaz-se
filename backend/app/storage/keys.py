"""Safe S3 object key generation for Andaaz Se media and recipe artifacts."""

import math
import re
import uuid
from pathlib import PurePosixPath

VIDEO_EXTENSIONS = {
    ".mp4": "video/mp4",
    ".m4v": "video/x-m4v",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
}


def _safe_segment(value: str, *, fallback: str = "item") -> str:
    segment = re.sub(r"[^A-Za-z0-9_-]+", "-", str(value)).strip("-_")
    if segment in {"", ".", ".."}:
        return fallback
    return segment[:80]


def _video_extension(filename: str) -> str:
    basename = str(filename).replace("\\", "/").rsplit("/", 1)[-1]
    extension = PurePosixPath(basename).suffix.lower()
    if extension not in VIDEO_EXTENSIONS:
        raise ValueError("Unsupported video file extension")
    return extension


def generate_original_video_key(source_video_id: str, filename: str) -> str:
    """Return a unique, safe key for an original video upload."""
    extension = _video_extension(filename)
    video_id = _safe_segment(source_video_id, fallback="video")
    return f"videos/{video_id}/{uuid.uuid4().hex}/original{extension}"


def generate_transcription_audio_key(source_video_id: str, processing_id: str) -> str:
    video_id = _safe_segment(source_video_id, fallback="video")
    job_id = _safe_segment(processing_id, fallback="processing")
    return f"audio/{video_id}/{job_id}/transcription.wav"


def generate_evidence_frame_key(
    source_video_id: str,
    processing_id: str,
    timestamp_seconds: float,
    *,
    extension: str = ".jpg",
) -> str:
    if not math.isfinite(timestamp_seconds) or timestamp_seconds < 0:
        raise ValueError("timestamp_seconds must be a nonnegative finite number")
    extension = extension.lower()
    if extension not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise ValueError("Unsupported evidence image extension")
    video_id = _safe_segment(source_video_id, fallback="video")
    job_id = _safe_segment(processing_id, fallback="processing")
    timestamp_ms = round(timestamp_seconds * 1000)
    return f"evidence/{video_id}/{job_id}/frames/{timestamp_ms}-{uuid.uuid4().hex}{extension}"


def generate_intermediate_result_key(
    source_video_id: str,
    processing_id: str,
    artifact_name: str,
) -> str:
    video_id = _safe_segment(source_video_id, fallback="video")
    job_id = _safe_segment(processing_id, fallback="processing")
    basename = str(artifact_name).replace("\\", "/").rsplit("/", 1)[-1]
    suffix = PurePosixPath(basename).suffix.lower()
    stem = PurePosixPath(basename).stem
    safe_name = f"{_safe_segment(stem, fallback='artifact')}{suffix[:12]}"
    return f"intermediate/{video_id}/{job_id}/{safe_name}"


def generate_validated_recipe_key(source_video_id: str, recipe_id: str) -> str:
    video_id = _safe_segment(source_video_id, fallback="video")
    safe_recipe_id = _safe_segment(recipe_id, fallback="recipe")
    return f"recipes/{video_id}/{safe_recipe_id}/validated.json"


def validate_s3_key(key: str) -> str:
    """Reject absolute, empty, or traversal-like S3 keys before using an SDK call."""
    if not key or key.startswith(("/", "\\")) or "\\" in key:
        raise ValueError("S3 object key must be a non-empty relative key")
    if any(part in {"", ".", ".."} for part in key.split("/")):
        raise ValueError("S3 object key contains an invalid path segment")
    if len(key.encode("utf-8")) > 1024:
        raise ValueError("S3 object key exceeds the 1024-byte S3 limit")
    return key
