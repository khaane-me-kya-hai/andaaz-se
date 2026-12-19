"""Public sampling functions, local cache, and FFmpeg artifact extraction."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Sequence
from uuid import uuid4

import cv2
import numpy as np

from app.processing.media import ExtractedFrame, MediaProcessingError, extract_frames, probe_video
from app.schemas import ContractId

from .models import (
    SampledFrame,
    SamplingConfig,
    SamplingError,
    SamplingResult,
    SamplingStatistics,
)
from .scoring import _Candidate, _analyze_candidates, _choose_candidates, _sha256_file


def _cache_key(
    video_hash: str,
    config: SamplingConfig,
    *,
    mode: str,
    start_seconds: float,
    end_seconds: float,
    excluded_timestamps: Sequence[float],
    excluded_frame_ids: Sequence[str],
    output_dir: Path,
    targets: Sequence[float] = (),
) -> str:
    payload = {
        "schema": 2,
        "video_hash": video_hash,
        "config": config.model_dump(mode="json"),
        "mode": mode,
        "start_seconds": round(start_seconds, 6),
        "end_seconds": round(end_seconds, 6),
        "excluded_timestamps": sorted(round(value, 6) for value in excluded_timestamps),
        "excluded_frame_ids": sorted(excluded_frame_ids),
        "output_dir": str(output_dir),
    }
    if targets:
        payload["retrieval_targets"] = list(targets)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _read_cached_result(cache_file: Path, *, source_video_id: ContractId) -> SamplingResult | None:
    try:
        result = SamplingResult.model_validate_json(cache_file.read_text(encoding="utf-8"))
        if result.source_video_id != source_video_id or any(
            not Path(frame.frame_path).is_file() for frame in result.frames
        ):
            return None
        result.statistics.cache_hit = True
        return result
    except (OSError, ValueError):
        return None


def _build_result(
    *,
    source_video_id: ContractId,
    candidates: Sequence[_Candidate],
    selected: Sequence[tuple[int, str]],
    extracted_frames: Sequence[ExtractedFrame],
    video_hash: str,
    duration_seconds: float,
    requested_interval_seconds: float,
    effective_interval_seconds: float,
    frame_budget: int,
    duplicate_suppressed: int,
    cache_hit: bool,
    window_start: float,
    window_end: float,
) -> SamplingResult:
    frames: list[SampledFrame] = []
    for (candidate_index, reason), extracted in zip(selected, extracted_frames, strict=True):
        candidate = candidates[candidate_index]
        actual_ms = round(extracted.actual_seconds * 1000)
        frame_id = f"frame-{video_hash[:12]}-{actual_ms:012d}"
        frames.append(
            SampledFrame(
                source_video_id=source_video_id,
                requested_seconds=extracted.requested_seconds,
                actual_seconds=extracted.actual_seconds,
                frame_path=extracted.path,
                frame_id=frame_id,
                importance_score=candidate.importance_score,
                selection_reason=reason,  # type: ignore[arg-type]
            )
        )
    scores = [frame.importance_score for frame in frames]
    return SamplingResult(
        source_video_id=source_video_id,
        frames=frames,
        statistics=SamplingStatistics(
            duration_seconds=duration_seconds,
            requested_interval_seconds=requested_interval_seconds,
            effective_interval_seconds=effective_interval_seconds,
            candidate_count=len(candidates),
            selected_count=len(frames),
            frame_budget=frame_budget,
            baseline_count=sum(frame.selection_reason in {"beginning", "ending", "temporal_coverage"} for frame in frames),
            scene_transition_count=sum(candidate.scene_transition for candidate in candidates),
            near_duplicate_suppressed_count=duplicate_suppressed,
            mean_importance_score=float(np.mean(scores)) if scores else 0.0,
            cache_hit=cache_hit,
            analysis_window_start_seconds=window_start,
            analysis_window_end_seconds=window_end,
        ),
    )


def _sample(
    video_path: str | Path,
    source_video_id: ContractId,
    output_dir: str | Path,
    *,
    config: SamplingConfig,
    mode: str,
    start_seconds: float,
    end_seconds: float | None,
    exclude_frame_ids: Sequence[str],
    exclude_timestamps_seconds: Sequence[float],
    ffmpeg_bin: str | Path | None,
    ffprobe_bin: str | Path | None,
    timeout_seconds: float,
    cache_dir: str | Path | None,
    target_seconds: Sequence[float] = (),
) -> SamplingResult:
    source = Path(video_path).expanduser().resolve()
    if not source.is_file():
        raise SamplingError(f"Video does not exist: {source}")
    try:
        metadata = probe_video(source, ffprobe_bin=ffprobe_bin, timeout_seconds=timeout_seconds)
    except MediaProcessingError as exc:
        raise SamplingError(f"Could not inspect video before sampling: {exc}") from exc
    if metadata.duration_seconds <= 0:
        raise SamplingError("Video duration must be positive")
    window_end = metadata.duration_seconds if end_seconds is None else min(end_seconds, metadata.duration_seconds)
    if not math.isfinite(start_seconds) or not math.isfinite(window_end) or start_seconds < 0:
        raise ValueError("sampling window timestamps must be finite and nonnegative")
    if window_end < start_seconds:
        raise ValueError("end_seconds must not precede start_seconds")
    source_hash = _sha256_file(source)
    excluded_times = list(exclude_timestamps_seconds)
    frame_id_exclusions = set(exclude_frame_ids)
    for frame_id in frame_id_exclusions:
        suffix = frame_id.rsplit("-", 1)[-1]
        if suffix.isdigit():
            excluded_times.append(int(suffix) / 1000.0)

    output = Path(output_dir).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    cache_root = Path(cache_dir).expanduser().resolve() if cache_dir is not None else output / ".sampling-cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    cache_file = cache_root / (
        _cache_key(
            source_hash,
            config,
            mode=mode,
            start_seconds=start_seconds,
            end_seconds=window_end,
            excluded_timestamps=excluded_times,
            excluded_frame_ids=exclude_frame_ids,
            targets=target_seconds,
            output_dir=Path(output_dir).expanduser().resolve(),
        )[:32]
        + ".json"
    )
    cached = _read_cached_result(cache_file, source_video_id=source_video_id)
    if cached is not None:
        return cached

    try:
        candidates, effective_interval, _decoded_count = _analyze_candidates(
            source,
            duration_seconds=metadata.duration_seconds,
            frame_rate=metadata.frame_rate,
            interval_seconds=config.interval_seconds,
            max_candidates=config.max_candidates,
            analysis_width=config.analysis_width,
            analysis_height=config.analysis_height,
            start_seconds=start_seconds,
            end_seconds=window_end,
        )
        candidates = [
            candidate
            for candidate in candidates
            if start_seconds - 1e-6 <= candidate.requested_seconds <= window_end + 1e-6
        ]
    except (cv2.error, OSError) as exc:
        raise SamplingError(f"OpenCV failed while sampling {source}: {exc}") from exc

    if excluded_times or frame_id_exclusions:
        filtered = []
        for candidate in candidates:
            requested_id = f"frame-{source_hash[:12]}-{round(candidate.requested_seconds * 1000):012d}"
            if requested_id in frame_id_exclusions or any(
                abs(candidate.requested_seconds - timestamp) <= config.min_timestamp_separation_seconds
                for timestamp in excluded_times
            ):
                continue
            filtered.append(candidate)
        candidates = filtered

    if target_seconds and candidates:
        # A merged retrieval window can span most of a clip. Use the nearest
        # available decoded candidates to the narrated gaps, not its edges.
        selected = []
        suppressed = 0
        for target in target_seconds:
            for i in sorted(range(len(candidates)), key=lambda i: (
                abs(candidates[i].requested_seconds - target), -candidates[i].importance_score, i
            )):
                if abs(candidates[i].requested_seconds - target) > effective_interval + 1e-6:
                    break
                if all(abs(candidates[i].requested_seconds - candidates[j].requested_seconds)
                       > config.min_timestamp_separation_seconds for j, _ in selected):
                    selected.append((i, "temporal_coverage"))
                    break
            if len(selected) == config.frame_budget:
                break
        selected.sort()
    else:
        selected, suppressed = _choose_candidates(
            candidates,
            frame_budget=config.frame_budget,
            baseline_fraction=config.baseline_fraction,
            duplicate_distance=config.near_duplicate_hamming_distance,
            min_timestamp_separation_seconds=config.min_timestamp_separation_seconds,
        )
    if not selected:
        result = _build_result(
            source_video_id=source_video_id,
            candidates=[],
            selected=[],
            extracted_frames=[],
            video_hash=source_hash,
            duration_seconds=metadata.duration_seconds,
            requested_interval_seconds=config.interval_seconds,
            effective_interval_seconds=effective_interval,
            frame_budget=config.frame_budget,
            duplicate_suppressed=suppressed,
            cache_hit=False,
            window_start=start_seconds,
            window_end=window_end,
        )
    else:
        requested = [candidates[index].requested_seconds for index, _ in selected]
        try:
            decoded = extract_frames(
                source,
                requested,
                output,
                max_width=config.max_output_width,
                max_height=config.max_output_height,
                ffmpeg_bin=ffmpeg_bin,
                ffprobe_bin=ffprobe_bin,
                timeout_seconds=timeout_seconds,
                cache_dir=cache_dir,
            )
        except MediaProcessingError as exc:
            raise SamplingError(f"FFmpeg could not extract selected frames: {exc}") from exc
        # Collapse frames that resolve to the same actual decoded timestamp.
        unique: list[tuple[tuple[int, str], ExtractedFrame]] = []
        seen_actual: set[int] = set()
        for choice, frame in zip(selected, decoded, strict=True):
            actual_ms = round(frame.actual_seconds * 1000)
            if actual_ms in seen_actual:
                suppressed += 1
                continue
            seen_actual.add(actual_ms)
            unique.append((choice, frame))
        result = _build_result(
            source_video_id=source_video_id,
            candidates=candidates,
            selected=[choice for choice, _ in unique],
            extracted_frames=[frame for _, frame in unique],
            video_hash=source_hash,
            duration_seconds=metadata.duration_seconds,
            requested_interval_seconds=config.interval_seconds,
            effective_interval_seconds=effective_interval,
            frame_budget=config.frame_budget,
            duplicate_suppressed=suppressed,
            cache_hit=False,
            window_start=start_seconds,
            window_end=window_end,
        )

    temporary_cache = cache_file.with_name(f"{cache_file.stem}.{uuid4().hex[:6]}.tmp")
    try:
        cache_root.mkdir(parents=True, exist_ok=True)
        temporary_cache.write_text(result.model_dump_json(), encoding="utf-8")
        temporary_cache.replace(cache_file)
    except OSError:
        # Sampling is useful even when a cache location is transient or read-only.
        # A cache write must never turn successfully decoded frames into a job failure.
        pass
    finally:
        temporary_cache.unlink(missing_ok=True)
    return result


def sample_video(
    video_path: str | Path,
    source_video_id: ContractId,
    output_dir: str | Path,
    *,
    config: SamplingConfig | None = None,
    ffmpeg_bin: str | Path | None = None,
    ffprobe_bin: str | Path | None = None,
    timeout_seconds: float = 120,
    cache_dir: str | Path | None = None,
) -> SamplingResult:
    """Choose a sparse, budgeted frame set from one local video."""
    return _sample(
        video_path,
        source_video_id,
        output_dir,
        config=config or SamplingConfig(),
        mode="video",
        start_seconds=0.0,
        end_seconds=None,
        exclude_frame_ids=(),
        exclude_timestamps_seconds=(),
        ffmpeg_bin=ffmpeg_bin,
        ffprobe_bin=ffprobe_bin,
        timeout_seconds=timeout_seconds,
        cache_dir=cache_dir,
    )


def sample_timestamp_window(
    video_path: str | Path,
    source_video_id: ContractId,
    output_dir: str | Path,
    start_seconds: float,
    end_seconds: float,
    *,
    interval_seconds: float = 0.5,
    frame_budget: int = 8,
    exclude_frame_ids: Sequence[str] = (),
    exclude_timestamps_seconds: Sequence[float] = (),
    target_seconds: Sequence[float] = (),
    config: SamplingConfig | None = None,
    ffmpeg_bin: str | Path | None = None,
    ffprobe_bin: str | Path | None = None,
    timeout_seconds: float = 120,
    cache_dir: str | Path | None = None,
) -> SamplingResult:
    """Select sparse additional frames inside a time window, honoring exclusions."""
    if not math.isfinite(interval_seconds) or interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive and finite")
    if not math.isfinite(start_seconds) or not math.isfinite(end_seconds):
        raise ValueError("sampling window timestamps must be finite")
    if start_seconds < 0 or end_seconds < start_seconds:
        raise ValueError("sampling window must be nonnegative and ordered")
    if any(not math.isfinite(t) or not start_seconds <= t <= end_seconds for t in target_seconds):
        raise ValueError("Targets must be finite and inside the window")
    if frame_budget < 1:
        raise ValueError("frame_budget must be at least one")
    if any(not math.isfinite(timestamp) or timestamp < 0 for timestamp in exclude_timestamps_seconds):
        raise ValueError("excluded timestamps must be finite and nonnegative")
    active_config = config or SamplingConfig(
        interval_seconds=interval_seconds,
        frame_budget=frame_budget,
    )
    return _sample(
        video_path,
        source_video_id,
        output_dir,
        config=active_config,
        mode="window",
        start_seconds=start_seconds,
        end_seconds=end_seconds,
        exclude_frame_ids=exclude_frame_ids,
        exclude_timestamps_seconds=exclude_timestamps_seconds,
        target_seconds=target_seconds,
        ffmpeg_bin=ffmpeg_bin,
        ffprobe_bin=ffprobe_bin,
        timeout_seconds=timeout_seconds,
        cache_dir=cache_dir,
    )


__all__ = [
    "SampledFrame",
    "SamplingConfig",
    "SamplingError",
    "SamplingResult",
    "SamplingStatistics",
    "sample_timestamp_window",
    "sample_video",
]
