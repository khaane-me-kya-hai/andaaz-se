"""Bounded OpenCV candidate analysis and deterministic frame ranking."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np

from .models import SamplingError


@dataclass(frozen=True)
class _Candidate:
    requested_seconds: float
    importance_score: float
    frame_difference_score: float
    histogram_difference_score: float
    motion_score: float
    scene_transition: bool
    perceptual_hash: int


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as media:
        for block in iter(lambda: media.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _perceptual_hash(gray: np.ndarray) -> int:
    thumb = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = thumb[:, 1:] >= thumb[:, :-1]
    value = 0
    for bit in bits.flat:
        value = (value << 1) | int(bit)
    return value


def _hash_distance(left: int, right: int) -> int:
    return (left ^ right).bit_count()


def _normalized_pixel_difference(left: np.ndarray, right: np.ndarray) -> float:
    mean_delta = float(cv2.absdiff(left, right).mean())
    return min(mean_delta / 48.0, 1.0)


def _histogram_difference(left: np.ndarray, right: np.ndarray) -> float:
    left_hist = cv2.calcHist([left], [0], None, [32], [0, 256])
    right_hist = cv2.calcHist([right], [0], None, [32], [0, 256])
    cv2.normalize(left_hist, left_hist)
    cv2.normalize(right_hist, right_hist)
    distance = float(cv2.compareHist(left_hist, right_hist, cv2.HISTCMP_BHATTACHARYYA))
    return min(max(distance, 0.0), 1.0)


def _motion_score(left: np.ndarray, right: np.ndarray) -> float:
    flow = cv2.calcOpticalFlowFarneback(left, right, None, 0.5, 2, 9, 2, 5, 1.1, 0)
    magnitude = cv2.magnitude(flow[..., 0], flow[..., 1])
    return min(float(magnitude.mean()) / 8.0, 1.0)


def _candidate_schedule(
    duration_seconds: float,
    interval_seconds: float,
    max_candidates: int,
    start_seconds: float,
    end_seconds: float,
) -> tuple[list[float], float]:
    span = max(0.0, end_seconds - start_seconds)
    possible = max(1, math.ceil(span / interval_seconds) + 1)
    effective_interval = max(interval_seconds, span / max(1, max_candidates - 1))
    count = min(max_candidates, possible)
    if count == 1 or span == 0:
        times = [start_seconds]
    else:
        # Anchor both window boundaries and keep deterministic interval coverage.
        times = [start_seconds + index * effective_interval for index in range(count)]
        times = [value for value in times if value < end_seconds]
        times.append(end_seconds)
        if len(times) > max_candidates:
            times = times[: max_candidates - 1] + [end_seconds]
    # Keep end requests strictly inside the probed duration. FFmpeg handles near-EOF fallback.
    times = sorted({round(min(max(value, 0.0), max(duration_seconds - 1e-6, 0.0)), 6) for value in times})
    return times, effective_interval


def _analyze_candidates(
    video_path: Path,
    *,
    duration_seconds: float,
    frame_rate: float | None,
    interval_seconds: float,
    max_candidates: int,
    analysis_width: int,
    analysis_height: int,
    start_seconds: float = 0.0,
    end_seconds: float | None = None,
) -> tuple[list[_Candidate], float, int]:
    end = duration_seconds if end_seconds is None else min(end_seconds, duration_seconds)
    start = min(max(start_seconds, 0.0), end)
    if end < start:
        raise ValueError("end_seconds must not precede start_seconds")
    targets, effective_interval = _candidate_schedule(
        duration_seconds, interval_seconds, max_candidates, start, end
    )
    if not targets:
        return [], effective_interval, 0

    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        raise SamplingError(f"OpenCV could not open video: {video_path}")
    seek_frame_index = -1
    try:
        if start > 0 and capture.set(cv2.CAP_PROP_POS_MSEC, start * 1000.0):
            if frame_rate and frame_rate > 0:
                seek_frame_index = round(start * frame_rate) - 1
    except cv2.error:
        capture.release()
        raise

    candidates: list[_Candidate] = []
    previous_gray: np.ndarray | None = None
    delayed_gray: np.ndarray | None = None
    last_gray: np.ndarray | None = None
    last_previous_gray: np.ndarray | None = None
    previous_time = -1.0
    next_target = 0
    frame_index = seek_frame_index
    decoded_count = 0
    try:
        while next_target < len(targets):
            ok, frame = capture.read()
            if not ok or frame is None:
                break
            frame_index += 1
            decoded_count += 1
            pos_msec = capture.get(cv2.CAP_PROP_POS_MSEC)
            guessed_time = frame_index / frame_rate if frame_rate and frame_rate > 0 else 0.0
            current_time = pos_msec / 1000.0 if math.isfinite(pos_msec) and pos_msec > 0 else guessed_time
            if current_time <= previous_time:
                current_time = guessed_time
            if current_time < start:
                previous_time = current_time
                continue
            small = cv2.resize(frame, (analysis_width, analysis_height), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

            while next_target < len(targets) and current_time + 1e-6 >= targets[next_target]:
                frame_delta = 0.0
                hist_delta = 0.0
                motion = 0.0
                if previous_gray is not None:
                    frame_delta = _normalized_pixel_difference(previous_gray, gray)
                    hist_delta = _histogram_difference(previous_gray, gray)
                    motion = _motion_score(previous_gray, gray)
                # Compare with a short history to retain gradual visual state changes.
                if delayed_gray is not None:
                    frame_delta = max(frame_delta, 0.75 * _normalized_pixel_difference(delayed_gray, gray))
                    hist_delta = max(hist_delta, 0.75 * _histogram_difference(delayed_gray, gray))
                score = min(0.35 * frame_delta + 0.35 * hist_delta + 0.30 * motion, 1.0)
                transition = hist_delta >= 0.55 or score >= 0.78
                candidates.append(
                    _Candidate(
                        requested_seconds=targets[next_target],
                        importance_score=score,
                        frame_difference_score=frame_delta,
                        histogram_difference_score=hist_delta,
                        motion_score=motion,
                        scene_transition=transition,
                        perceptual_hash=_perceptual_hash(gray),
                    )
                )
                next_target += 1
            if frame_index % 3 == 0:
                delayed_gray = gray
            last_previous_gray = previous_gray
            last_gray = gray
            previous_gray = gray
            previous_time = current_time
    finally:
        capture.release()

    # If a backend's millisecond clock never advanced, still retain the first decodable frame.
    if not candidates and decoded_count:
        candidates.append(_Candidate(start, 0.0, 0.0, 0.0, 0.0, False, 0))
    elif next_target < len(targets) and last_gray is not None:
        # The final presentation timestamp often precedes container duration by one frame.
        # Ask FFmpeg for the final requested instant and let its EOF fallback return the true PTS.
        pixel_delta = (
            _normalized_pixel_difference(last_previous_gray, last_gray)
            if last_previous_gray is not None
            else 0.0
        )
        hist_delta = (
            _histogram_difference(last_previous_gray, last_gray)
            if last_previous_gray is not None
            else 0.0
        )
        motion = _motion_score(last_previous_gray, last_gray) if last_previous_gray is not None else 0.0
        score = min(0.35 * pixel_delta + 0.35 * hist_delta + 0.30 * motion, 1.0)
        candidates.append(
            _Candidate(
                requested_seconds=targets[-1],
                importance_score=score,
                frame_difference_score=pixel_delta,
                histogram_difference_score=hist_delta,
                motion_score=motion,
                scene_transition=hist_delta >= 0.55 or score >= 0.78,
                perceptual_hash=_perceptual_hash(last_gray),
            )
        )
    return candidates, effective_interval, decoded_count


def _choose_candidates(
    candidates: Sequence[_Candidate],
    *,
    frame_budget: int,
    baseline_fraction: float,
    duplicate_distance: int,
    min_timestamp_separation_seconds: float,
) -> tuple[list[tuple[int, str]], int]:
    if not candidates:
        return [], 0
    budget = min(frame_budget, len(candidates))
    if budget == 1:
        return [(0, "beginning")], 0

    chosen: dict[int, str] = {0: "beginning"}
    if budget > 1 and len(candidates) > 1:
        chosen[len(candidates) - 1] = "ending"

    baseline_count = min(budget, max(2, math.ceil(budget * baseline_fraction)))
    for slot in range(1, baseline_count - 1):
        anchor_index = round(slot * (len(candidates) - 1) / (baseline_count - 1))
        if anchor_index not in chosen and len(chosen) < budget:
            chosen[anchor_index] = "temporal_coverage"

    ranked = sorted(
        (index for index in range(len(candidates)) if index not in chosen),
        key=lambda index: (-candidates[index].importance_score, candidates[index].requested_seconds, index),
    )
    duplicate_suppressed = 0

    def redundant(index: int) -> bool:
        item = candidates[index]
        return any(
            abs(item.requested_seconds - candidates[other].requested_seconds) < min_timestamp_separation_seconds
            or _hash_distance(item.perceptual_hash, candidates[other].perceptual_hash) <= duplicate_distance
            for other in chosen
        )

    # With only endpoint anchors, reserve one distinct middle-third frame.
    # Fall back to the normal ranking on static footage or sparse windows.
    if len(chosen) == 2 and budget >= 3:
        start = candidates[0].requested_seconds
        third = (candidates[-1].requested_seconds - start) / 3
        for index in ranked:
            if third <= candidates[index].requested_seconds - start <= 2 * third and not redundant(index):
                chosen[index] = "temporal_coverage"
                break

    for index in ranked:
        if len(chosen) >= budget:
            break
        if index in chosen:
            continue
        if redundant(index):
            duplicate_suppressed += 1
            continue
        candidate = candidates[index]
        if candidate.scene_transition:
            reason = "scene_transition"
        elif candidate.importance_score >= 0.12:
            reason = "visual_change"
        else:
            reason = "importance"
        chosen[index] = reason

    return sorted(chosen.items(), key=lambda item: candidates[item[0]].requested_seconds), duplicate_suppressed
