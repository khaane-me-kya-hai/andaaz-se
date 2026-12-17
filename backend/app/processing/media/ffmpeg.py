"""Deterministic FFmpeg and FFprobe helpers for local cooking-video media."""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any, Sequence

from .models import ExtractedFrame, PreprocessingResult, VideoMetadata

_CACHE_SCHEMA_VERSION = 1
_FRAME_TIME_PATTERN = re.compile(r"\bpts_time:([+-]?(?:\d+(?:\.\d*)?|\.\d+))")


class MediaProcessingError(RuntimeError):
    """Raised when a media source or FFmpeg operation cannot be processed."""


class MediaBinaryNotFoundError(MediaProcessingError):
    """Raised when the required FFmpeg or FFprobe binary is not on PATH."""


def _source_file(video_path: str | Path) -> Path:
    path = Path(video_path).expanduser()
    if not path.is_file():
        raise MediaProcessingError(f"Video file does not exist or is not a file: {path}")
    if path.stat().st_size == 0:
        raise MediaProcessingError(f"Video file is empty: {path}")
    return path.resolve()


def _resolve_binary(binary: str | Path | None, name: str) -> str:
    candidate = str(binary) if binary is not None else name
    resolved = shutil.which(candidate)
    if resolved is None:
        raise MediaBinaryNotFoundError(
            f"{name} was not found. Install FFmpeg and ensure {name} is available on PATH."
        )
    return resolved


def _run(
    binary: str,
    arguments: Sequence[str],
    *,
    operation: str,
    timeout_seconds: float,
) -> subprocess.CompletedProcess[str]:
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be a positive finite number")
    try:
        result = subprocess.run(
            [binary, *arguments],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            shell=False,
        )
    except FileNotFoundError as exc:
        raise MediaBinaryNotFoundError(
            f"Required media binary could not be started for {operation}: {binary}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaProcessingError(
            f"{operation} exceeded the {timeout_seconds:g}-second timeout"
        ) from exc
    except OSError as exc:
        raise MediaProcessingError(f"Could not run {operation}: {exc}") from exc

    if result.returncode != 0:
        details = (result.stderr or result.stdout or "No diagnostic output").strip()
        if len(details) > 1200:
            details = details[-1200:]
        raise MediaProcessingError(f"{operation} failed: {details}")
    return result


def _parse_rate(value: Any) -> float | None:
    if not isinstance(value, str) or value in {"", "N/A", "0/0"}:
        return None
    try:
        rate = float(Fraction(value))
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    return rate if math.isfinite(rate) and rate > 0 else None


def _parse_nonnegative(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def probe_video(
    video_path: str | Path,
    *,
    ffprobe_bin: str | Path | None = None,
    timeout_seconds: float = 30,
) -> VideoMetadata:
    """Read duration, dimensions, frame rate, audio presence, and codecs via FFprobe."""
    source = _source_file(video_path)
    ffprobe = _resolve_binary(ffprobe_bin, "ffprobe")
    result = _run(
        ffprobe,
        [
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate,duration",
            "-of",
            "json",
            str(source),
        ],
        operation=f"FFprobe metadata extraction for {source}",
        timeout_seconds=timeout_seconds,
    )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise MediaProcessingError(f"FFprobe returned invalid JSON for {source}") from exc
    if not isinstance(payload, dict):
        raise MediaProcessingError(f"FFprobe returned an unexpected metadata structure for {source}")

    streams = payload.get("streams")
    if not isinstance(streams, list):
        raise MediaProcessingError(f"FFprobe found no readable streams in {source}")
    streams = [stream for stream in streams if isinstance(stream, dict)]
    video_stream = next(
        (stream for stream in streams if stream.get("codec_type") == "video"), None
    )
    if video_stream is None:
        raise MediaProcessingError(f"No video stream was found in {source}")

    audio_stream = next(
        (stream for stream in streams if stream.get("codec_type") == "audio"), None
    )
    format_info = payload.get("format") or {}
    duration = _parse_nonnegative(video_stream.get("duration"))
    if duration is None:
        duration = _parse_nonnegative(format_info.get("duration"))
    width = video_stream.get("width")
    height = video_stream.get("height")
    if duration is None or duration <= 0:
        raise MediaProcessingError(f"Could not determine a positive video duration for {source}")
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        raise MediaProcessingError(f"FFprobe returned invalid video dimensions for {source}")

    frame_rate = _parse_rate(video_stream.get("avg_frame_rate")) or _parse_rate(
        video_stream.get("r_frame_rate")
    )
    video_codec = video_stream.get("codec_name")
    if not isinstance(video_codec, str) or not video_codec:
        raise MediaProcessingError(f"FFprobe did not return a video codec for {source}")

    return VideoMetadata(
        duration_seconds=duration,
        width=width,
        height=height,
        frame_rate=frame_rate,
        has_audio=audio_stream is not None,
        video_codec=video_codec,
        audio_codec=(audio_stream.get("codec_name") if audio_stream else None),
    )


def _content_hash(source: Path) -> str:
    digest = hashlib.sha256()
    try:
        with source.open("rb") as file:
            for block in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as exc:
        raise MediaProcessingError(f"Could not read source video {source}: {exc}") from exc
    return digest.hexdigest()


def _artifact_path(
    source_hash: str,
    params: dict[str, Any],
    output_dir: Path,
    suffix: str,
    *,
    cache_dir: str | Path | None,
) -> Path:
    canonical = json.dumps(
        {"schema": _CACHE_SCHEMA_VERSION, **params}, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    key = hashlib.sha256(source_hash.encode("ascii") + b"\0" + canonical).hexdigest()
    cache = Path(cache_dir).expanduser() if cache_dir is not None else output_dir / ".cache"
    cache.mkdir(parents=True, exist_ok=True)
    return cache.resolve() / f"{key}{suffix}"


def _temporary_output(destination: Path, staging_dir: Path | None = None) -> Path:
    temporary_dir = staging_dir or destination.parent
    temporary_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=f"{destination.stem}-",
        suffix=destination.suffix,
        dir=temporary_dir,
        delete=False,
    ) as temporary:
        return Path(temporary.name)


def _commit_artifact(temporary: Path, destination: Path) -> Path:
    if not temporary.is_file() or temporary.stat().st_size == 0:
        raise MediaProcessingError(f"FFmpeg produced an empty artifact: {destination.name}")
    temporary.replace(destination)
    return destination


def _extract_audio(
    source: Path,
    metadata: VideoMetadata,
    source_hash: str,
    output_dir: Path,
    *,
    ffmpeg_bin: str | Path | None,
    timeout_seconds: float,
    cache_dir: str | Path | None,
) -> Path | None:
    if not metadata.has_audio:
        return None
    destination = _artifact_path(
        source_hash,
        {"operation": "audio", "sample_rate": 16000, "channels": 1, "sample_format": "s16"},
        output_dir,
        ".wav",
        cache_dir=cache_dir,
    )
    if destination.is_file() and destination.stat().st_size > 44:
        return destination

    ffmpeg = _resolve_binary(ffmpeg_bin, "ffmpeg")
    temporary = _temporary_output(
        destination, output_dir if cache_dir is None else destination.parent
    )
    try:
        _run(
            ffmpeg,
            [
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-copyts",
                "-start_at_zero",
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-vn",
                "-af",
                "aresample=async=1:first_pts=0",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                str(temporary),
            ],
            operation=f"Audio extraction for {source}",
            timeout_seconds=timeout_seconds,
        )
        return _commit_artifact(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def extract_audio(
    video_path: str | Path,
    output_dir: str | Path,
    *,
    ffmpeg_bin: str | Path | None = None,
    ffprobe_bin: str | Path | None = None,
    timeout_seconds: float = 120,
    cache_dir: str | Path | None = None,
) -> Path | None:
    """Extract synchronized 16 kHz mono signed-16-bit PCM WAV, or return None if silent."""
    source = _source_file(video_path)
    output = Path(output_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    metadata = probe_video(source, ffprobe_bin=ffprobe_bin, timeout_seconds=timeout_seconds)
    return _extract_audio(
        source,
        metadata,
        _content_hash(source),
        output,
        ffmpeg_bin=ffmpeg_bin,
        timeout_seconds=timeout_seconds,
        cache_dir=cache_dir,
    )


def _scale_filter(max_width: int | None, max_height: int | None) -> str | None:
    if max_width is None and max_height is None:
        return None
    if max_width is not None and max_width <= 0:
        raise ValueError("max_width must be positive")
    if max_height is not None and max_height <= 0:
        raise ValueError("max_height must be positive")
    if max_width is None:
        return f"scale=-2:'min(ih,{max_height})',showinfo"
    if max_height is None:
        return f"scale='min(iw,{max_width})':-2,showinfo"
    return (
        f"scale='min(iw,{max_width})':'min(ih,{max_height})':"
        "force_original_aspect_ratio=decrease,showinfo"
    )


def _extract_one_frame(
    source: Path,
    timestamp_seconds: float,
    metadata: VideoMetadata,
    source_hash: str,
    output_dir: Path,
    *,
    max_width: int | None,
    max_height: int | None,
    ffmpeg_bin: str | Path | None,
    timeout_seconds: float,
    cache_dir: str | Path | None,
) -> ExtractedFrame:
    if not math.isfinite(timestamp_seconds) or timestamp_seconds < 0:
        raise ValueError("timestamp_seconds must be a nonnegative finite number")
    if timestamp_seconds >= metadata.duration_seconds:
        raise ValueError(
            f"Requested frame timestamp {timestamp_seconds:g}s is outside the "
            f"video duration ({metadata.duration_seconds:g}s)"
        )
    filters = _scale_filter(max_width, max_height)
    params = {
        "operation": "frame",
        "timestamp_seconds": format(timestamp_seconds, ".9f"),
        "max_width": max_width,
        "max_height": max_height,
        "format": "mjpeg",
    }
    destination = _artifact_path(source_hash, params, output_dir, ".jpg", cache_dir=cache_dir)
    if destination.is_file() and destination.stat().st_size > 0:
        # The frame's exact presentation timestamp is stored beside the artifact.
        timestamp_file = destination.with_suffix(".json")
        if timestamp_file.is_file():
            try:
                cached = json.loads(timestamp_file.read_text(encoding="utf-8"))
                actual = float(cached["actual_seconds"])
                last_frame_fallback = bool(cached.get("last_frame_fallback", False))
                if (
                    not math.isfinite(actual)
                    or (actual + 1e-6 < timestamp_seconds and not last_frame_fallback)
                    or actual >= metadata.duration_seconds
                ):
                    raise ValueError("cached frame timestamp is invalid")
                return ExtractedFrame(
                    path=str(destination),
                    requested_seconds=timestamp_seconds,
                    actual_seconds=actual,
                )
            except (OSError, ValueError, KeyError, json.JSONDecodeError):
                pass

    ffmpeg = _resolve_binary(ffmpeg_bin, "ffmpeg")
    temporary = _temporary_output(
        destination, output_dir if cache_dir is None else destination.parent
    )
    try:
        arguments = [
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "info",
            "-y",
            "-copyts",
            "-start_at_zero",
            "-ss",
            format(timestamp_seconds, ".9f"),
            "-i",
            str(source),
            "-map",
            "0:v:0",
        ]
        if filters is not None:
            arguments.extend(["-vf", filters])
        else:
            arguments.extend(["-vf", "showinfo"])
        arguments.extend(
            ["-frames:v", "1", "-fps_mode", "passthrough", "-q:v", "2", str(temporary)]
        )
        operation = f"Frame extraction at {timestamp_seconds:g}s from {source}"
        last_frame_fallback = False
        try:
            result = _run(
                ffmpeg,
                arguments,
                operation=operation,
                timeout_seconds=timeout_seconds,
            )
            matches = _FRAME_TIME_PATTERN.findall(result.stderr)
            if not matches:
                raise MediaProcessingError(
                    f"FFmpeg returned no decoded frame timestamp for {timestamp_seconds:g}s"
                )
            # showinfo observes decoded frames before the output frame limit is applied.
            # The image written by -frames:v 1 is the first logged frame in this pass.
            actual_seconds = float(matches[0])
            if actual_seconds < 0 and actual_seconds > -1e-6:
                actual_seconds = 0.0
            if actual_seconds + 1e-6 < timestamp_seconds:
                raise MediaProcessingError(
                    f"No decoded frame was available at or after {timestamp_seconds:g}s"
                )
            if actual_seconds < 0 or actual_seconds >= metadata.duration_seconds:
                raise MediaProcessingError(
                    f"FFmpeg returned an invalid frame timestamp ({actual_seconds:g}s)"
                )
        except MediaProcessingError as primary_error:
            end_window_seconds = max(
                1.0,
                (2.0 / metadata.frame_rate) if metadata.frame_rate and metadata.frame_rate > 0 else 0.0,
            )
            if metadata.duration_seconds - timestamp_seconds > end_window_seconds:
                raise
            temporary.unlink(missing_ok=True)
            fallback_arguments = [
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "info",
                "-y",
                "-copyts",
                "-start_at_zero",
                "-sseof",
                "-1",
                "-i",
                str(source),
                "-map",
                "0:v:0",
            ]
            if filters is not None:
                scale_filter = filters.removesuffix(",showinfo")
                fallback_arguments.extend(["-vf", f"showinfo,reverse,{scale_filter}"])
            else:
                fallback_arguments.extend(["-vf", "showinfo,reverse"])
            fallback_arguments.extend(
                ["-frames:v", "1", "-fps_mode", "passthrough", "-q:v", "2", str(temporary)]
            )
            try:
                fallback = _run(
                    ffmpeg,
                    fallback_arguments,
                    operation=f"Last-frame fallback for {source}",
                    timeout_seconds=timeout_seconds,
                )
            except MediaProcessingError as fallback_error:
                raise MediaProcessingError(
                    f"{primary_error}; the final-frame fallback also failed: {fallback_error}"
                ) from fallback_error
            fallback_matches = _FRAME_TIME_PATTERN.findall(fallback.stderr)
            if not fallback_matches:
                raise MediaProcessingError(
                    f"The final-frame fallback returned no decoded timestamp for {source}"
                ) from primary_error
            actual_seconds = float(fallback_matches[-1])
            if actual_seconds < 0 and actual_seconds > -1e-6:
                actual_seconds = 0.0
            if actual_seconds < 0 or actual_seconds >= metadata.duration_seconds:
                raise MediaProcessingError(
                    f"The final-frame fallback returned an invalid timestamp ({actual_seconds:g}s)"
                ) from primary_error
            last_frame_fallback = True
        _commit_artifact(temporary, destination)
        timestamp_file = destination.with_suffix(".json")
        timestamp_file.write_text(
            json.dumps(
                {
                    "actual_seconds": actual_seconds,
                    "last_frame_fallback": last_frame_fallback,
                },
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        return ExtractedFrame(
            path=str(destination),
            requested_seconds=timestamp_seconds,
            actual_seconds=actual_seconds,
        )
    finally:
        temporary.unlink(missing_ok=True)


def extract_frame(
    video_path: str | Path,
    timestamp_seconds: float,
    output_dir: str | Path,
    *,
    max_width: int | None = None,
    max_height: int | None = None,
    ffmpeg_bin: str | Path | None = None,
    ffprobe_bin: str | Path | None = None,
    timeout_seconds: float = 60,
    cache_dir: str | Path | None = None,
) -> ExtractedFrame:
    """Extract one frame at/after the requested time and report its decoded PTS."""
    source = _source_file(video_path)
    output = Path(output_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    metadata = probe_video(source, ffprobe_bin=ffprobe_bin, timeout_seconds=timeout_seconds)
    return _extract_one_frame(
        source,
        timestamp_seconds,
        metadata,
        _content_hash(source),
        output,
        max_width=max_width,
        max_height=max_height,
        ffmpeg_bin=ffmpeg_bin,
        timeout_seconds=timeout_seconds,
        cache_dir=cache_dir,
    )


def extract_frames(
    video_path: str | Path,
    timestamps_seconds: Sequence[float],
    output_dir: str | Path,
    *,
    max_width: int | None = None,
    max_height: int | None = None,
    ffmpeg_bin: str | Path | None = None,
    ffprobe_bin: str | Path | None = None,
    timeout_seconds: float = 60,
    cache_dir: str | Path | None = None,
) -> list[ExtractedFrame]:
    """Extract only the requested frames in order, reusing identical cached frames."""
    source = _source_file(video_path)
    output = Path(output_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    metadata = probe_video(source, ffprobe_bin=ffprobe_bin, timeout_seconds=timeout_seconds)
    source_hash = _content_hash(source)
    return [
        _extract_one_frame(
            source,
            timestamp,
            metadata,
            source_hash,
            output,
            max_width=max_width,
            max_height=max_height,
            ffmpeg_bin=ffmpeg_bin,
            timeout_seconds=timeout_seconds,
            cache_dir=cache_dir,
        )
        for timestamp in timestamps_seconds
    ]


def preprocess_video(
    source_video_id: str,
    video_path: str | Path,
    output_dir: str | Path,
    *,
    frame_timestamps_seconds: Sequence[float] = (),
    max_width: int | None = None,
    max_height: int | None = None,
    ffmpeg_bin: str | Path | None = None,
    ffprobe_bin: str | Path | None = None,
    timeout_seconds: float = 120,
    cache_dir: str | Path | None = None,
) -> PreprocessingResult:
    """Probe a video and produce cached transcription audio and only requested frames."""
    source = _source_file(video_path)
    output = Path(output_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    metadata = probe_video(source, ffprobe_bin=ffprobe_bin, timeout_seconds=timeout_seconds)
    source_hash = _content_hash(source)
    audio_path = _extract_audio(
        source,
        metadata,
        source_hash,
        output,
        ffmpeg_bin=ffmpeg_bin,
        timeout_seconds=timeout_seconds,
        cache_dir=cache_dir,
    )
    frames = [
        _extract_one_frame(
            source,
            timestamp,
            metadata,
            source_hash,
            output,
            max_width=max_width,
            max_height=max_height,
            ffmpeg_bin=ffmpeg_bin,
            timeout_seconds=timeout_seconds,
            cache_dir=cache_dir,
        )
        for timestamp in frame_timestamps_seconds
    ]
    artifact_paths = ([str(audio_path)] if audio_path is not None else []) + [
        frame.path for frame in frames
    ]
    return PreprocessingResult(
        source_video_id=source_video_id,
        original_video_path=str(source),
        audio_path=str(audio_path) if audio_path is not None else None,
        video_metadata=metadata,
        generated_artifact_paths=artifact_paths,
        frames=frames,
    )
