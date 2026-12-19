"""Connect RecipeAlign recommendations to sparse sampling and the configured vision provider.

The caller supplies an already analyzed video and a VisionService. This module
never creates AWS clients or substitutes generated observations on failure.
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Callable, Literal, Sequence

from pydantic import Field

from app.processing.alignment import (
    AlignmentConfig, AlignmentResult, RetrievalRecommendation,
    align_results, reassess_after_evidence,
)
from app.processing.alignment.vocabulary import ACTIONS, concepts
from app.processing.sampling import SampledFrame, SamplingResult, sample_timestamp_window
from app.processing.transcription.service import TranscriptionResult
from app.processing.vision import VisionAccessBlockedError, VisionAnalysisResult, VisionService
from app.schemas import (
    ContractId, ContractModel, EvidenceReference, EvidenceRetrievalResult,
    MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS, VisualEvent,
)


class EvidenceRetrievalConfig(ContractModel):
    max_attempts: int = Field(default=2, ge=0, le=MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS)
    total_frame_budget: int = Field(default=30, ge=1, le=300)
    total_inference_request_budget: int = Field(default=10, ge=0, le=100)
    frames_per_attempt: int = Field(default=8, ge=1, le=30)
    interval_seconds: float = Field(default=0.5, gt=0, le=60)
    duplicate_tolerance_seconds: float = Field(default=0.05, ge=0, le=1)


class RetrievalWindow(ContractModel):
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)
    target_aligned_event_ids: list[ContractId]
    priority: Literal["high", "medium", "low"]


class EventLineage(ContractModel):
    attempt_number: int = Field(ge=1, le=2)
    previous_aligned_event_id: ContractId
    current_aligned_event_id: ContractId


class EvidenceAttempt(ContractModel):
    number: int = Field(ge=1, le=2)
    windows: list[RetrievalWindow]
    frame_ids: list[ContractId] = Field(default_factory=list)
    actual_timestamps_seconds: list[float] = Field(default_factory=list)
    new_visual_event_ids: list[ContractId] = Field(default_factory=list)
    inference_requests: int = Field(default=0, ge=0)
    request_budget_reserved_on_failure: int = Field(default=0, ge=0)
    status: Literal["completed", "empty", "bedrock_blocked"]
    error: str | None = None


class ClarificationCandidate(ContractModel):
    aligned_event_id: ContractId
    reason: str
    evidence: list[EvidenceReference] = Field(default_factory=list)


class EvidenceRetrievalOutcome(ContractModel):
    source_video_id: ContractId
    alignment: AlignmentResult
    vision: VisionAnalysisResult
    attempts: list[EvidenceAttempt] = Field(default_factory=list)
    lineage: list[EventLineage] = Field(default_factory=list)
    frames_used: int = Field(ge=0)
    inference_requests_used: int = Field(ge=0)
    unresolved_aligned_event_ids: list[ContractId] = Field(default_factory=list)
    clarification_candidates: list[ClarificationCandidate] = Field(default_factory=list)
    status: Literal["sufficient", "attempt_limit", "budget_exhausted", "no_visual_recommendation", "bedrock_blocked"]


_PRIORITY = {"high": 0, "medium": 1, "low": 2}


def _windows(recommendations: Sequence[RetrievalRecommendation], duration: float) -> list[RetrievalWindow]:
    """Clamp and merge overlapping visual windows, keeping all target IDs."""
    candidates = sorted((
        (max(0.0, min(item.start_seconds, duration)),
         max(0.0, min(item.end_seconds, duration)), item)
        for item in recommendations if item.missing_evidence_type == "visual"
    ), key=lambda row: (row[0], row[1], row[2].aligned_event_id))
    merged: list[RetrievalWindow] = []
    for start, end, item in candidates:
        if end <= start:
            continue
        if merged and start <= merged[-1].end_seconds:
            previous = merged[-1]
            merged[-1] = previous.model_copy(update={
                "end_seconds": max(end, previous.end_seconds),
                "target_aligned_event_ids": sorted(set(previous.target_aligned_event_ids) | {item.aligned_event_id}),
                "priority": min(previous.priority, item.priority, key=_PRIORITY.__getitem__),
            })
        else:
            merged.append(RetrievalWindow(start_seconds=start, end_seconds=end,
                                          target_aligned_event_ids=[item.aligned_event_id], priority=item.priority))
    return sorted(merged, key=lambda item: (_PRIORITY[item.priority], item.start_seconds, item.end_seconds))


def _target_times(
    window: RetrievalWindow, alignment: AlignmentResult, transcription: TranscriptionResult,
    seen: set[float], budget: int,
) -> list[float]:
    """Spread the budget over unanswered speech, farthest from existing frames first."""
    targets = set(window.target_aligned_event_ids)
    speech_ids = {sid for event in alignment.aligned_events if event.id in targets
                  for sid in event.speech_event_ids}
    centers = {}
    for event in transcription.speech_events:
        if event.id in speech_ids:
            middle = (event.start_seconds + event.end_seconds) / 2
            centers[middle] = centers.get(middle, False) or bool(concepts(event.original_text) & ACTIONS)
    remaining = sorted(t for t in centers if window.start_seconds <= t <= window.end_seconds)
    chosen: list[float] = []
    anchors = seen or {window.start_seconds, window.end_seconds}
    gaps = {t: min(abs(t - existing) for existing in anchors) for t in remaining}
    while gaps and len(chosen) < budget:
        best = max(gaps, key=gaps.get)
        # A still cannot substantiate motion. Prefer a short ordered pair
        # around action narration when there is room in this batch.
        if centers[best] and len(chosen) + 2 <= budget:
            points = [max(window.start_seconds, best - 0.5), min(window.end_seconds, best + 0.5)]
        else:
            points = [best]
        chosen.extend(points)
        del gaps[best]
        for t in gaps:
            gaps[t] = min(gaps[t], *(abs(t - pt) for pt in points))
    return chosen


def _merge_by_id(original: Sequence[VisualEvent], additions: Sequence[VisualEvent]) -> list[VisualEvent]:
    merged = {event.id: event for event in original}
    for event in additions:
        if event.id in merged and merged[event.id] != event:
            raise ValueError(f"Conflicting visual event ID: {event.id}")
        merged[event.id] = event
    return sorted(merged.values(), key=lambda event: (event.start_seconds, event.end_seconds, event.id))


def _merge_vision(original: VisionAnalysisResult, additions: Sequence[VisionAnalysisResult]) -> VisionAnalysisResult:
    if any((item.model_provider, item.model_id) != (original.model_provider, original.model_id)
           for item in additions):
        raise ValueError("Retrieved evidence must use the original vision provider and model")
    events = _merge_by_id(original.visual_events, [event for result in additions for event in result.visual_events])
    observations = {item.model_dump_json(): item for item in original.observations}
    for result in additions:
        for item in result.observations:
            observations[item.model_dump_json()] = item
    keys = [original.cache_key, *(item.cache_key for item in additions)]
    return VisionAnalysisResult(
        source_video_id=original.source_video_id, visual_events=events,
        model_provider=original.model_provider, model_id=original.model_id,
        observations=list(observations.values()),
        frames_analyzed=original.frames_analyzed + sum(item.frames_analyzed for item in additions),
        request_count=original.request_count + sum(item.request_count for item in additions),
        input_tokens=sum(item.input_tokens or 0 for item in [original, *additions]) or None,
        output_tokens=sum(item.output_tokens or 0 for item in [original, *additions]) or None,
        cache_hit=original.cache_hit and all(item.cache_hit for item in additions),
        cache_key=hashlib.sha256("|".join(keys).encode()).hexdigest(),
        evidence_uploaded_count=original.evidence_uploaded_count + sum(item.evidence_uploaded_count for item in additions),
    )


def _reassess(
    previous: AlignmentResult, transcription: TranscriptionResult,
    vision: VisionAnalysisResult, attempt: EvidenceAttempt,
    config: AlignmentConfig | None,
) -> tuple[AlignmentResult, list[EventLineage]]:
    updated = reassess_after_evidence(
        previous, speech_events=transcription.speech_events,
        word_events=transcription.word_events, visual_events=vision.visual_events,
        observations=vision.observations, additional_attempts_used=attempt.number, config=config,
    )
    old_by_id = {event.id: event for event in previous.aligned_events}
    new_by_id = {event.id: event for event in updated.aligned_events}
    links: list[EventLineage] = []
    for old in old_by_id.values():
        old_sources = set(old.speech_event_ids) | set(old.visual_event_ids)
        for new in new_by_id.values():
            if old_sources & (set(new.speech_event_ids) | set(new.visual_event_ids)):
                links.append(EventLineage(attempt_number=attempt.number,
                                          previous_aligned_event_id=old.id, current_aligned_event_id=new.id))
    targeted = {target for window in attempt.windows for target in window.target_aligned_event_ids}
    new_visual_ids = set(attempt.new_visual_event_ids)
    for suff in updated.sufficiency:
        event = next(event for event in updated.aligned_events if "sufficiency-" + event.id == suff.id)
        ancestors = {link.previous_aligned_event_id for link in links if link.current_aligned_event_id == event.id}
        inherited = {
            record.attempt_number: record
            for old_id in sorted(ancestors) for old_suff in previous.sufficiency
            if old_suff.id == "sufficiency-" + old_id for record in old_suff.retrieval_results
        }
        if ancestors & targeted:
            supporting_refs = [ref for ref in event.evidence if any(
                ref.id == visual_ref.id for visual in vision.visual_events if visual.id in new_visual_ids
                for visual_ref in visual.evidence)]
            inherited[attempt.number] = EvidenceRetrievalResult(
                id=f"retrieval-{event.id}-{attempt.number}", attempt_number=attempt.number,
                query="; ".join(sorted({window.priority + " visual evidence" for window in attempt.windows
                                        if set(window.target_aligned_event_ids) & ancestors})),
                evidence=supporting_refs, resolved_ambiguity=suff.sufficient,
                confidence=suff.confidence,
            )
        suff.retrieval_results = [inherited[number] for number in sorted(inherited)]
    return updated, links


def run_adaptive_retrieval(
    video_path: str | Path, output_dir: str | Path, duration_seconds: float,
    transcription: TranscriptionResult, initial_sampling: SamplingResult,
    initial_vision: VisionAnalysisResult, vision_service: VisionService,
    *, alignment: AlignmentResult | None = None,
    config: EvidenceRetrievalConfig | None = None,
    alignment_config: AlignmentConfig | None = None,
    sample_window: Callable[..., SamplingResult] = sample_timestamp_window,
    persist_evidence: bool = False,
) -> EvidenceRetrievalOutcome:
    """Run at most two visual retrieval attempts and preserve partial results."""
    cfg = config or EvidenceRetrievalConfig()
    source_id = transcription.source_video_id
    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        raise ValueError("duration_seconds must be positive and finite")
    if source_id != initial_sampling.source_video_id or source_id != initial_vision.source_video_id:
        raise ValueError("Transcription, sampling and vision must share a source video ID")
    current = alignment or align_results(transcription, initial_vision, config=alignment_config)
    if current.source_video_id != source_id:
        raise ValueError("Alignment source video ID differs")
    vision = initial_vision
    seen_ids = {frame.frame_id for frame in initial_sampling.frames}
    seen_times = {frame.actual_seconds for frame in initial_sampling.frames}
    for event in initial_vision.visual_events:
        for ref in event.evidence:
            if ref.source_kind.value == "visual":
                seen_ids.add(ref.id)
                if ref.start_seconds is not None:
                    seen_times.add(ref.start_seconds)
    frames_used = max(initial_vision.frames_analyzed, len(seen_ids))
    requests_used = initial_vision.request_count
    attempts: list[EvidenceAttempt] = []
    lineage: list[EventLineage] = []
    stop_reason = "attempt_limit"
    for number in range(1, cfg.max_attempts + 1):
        if all(item.sufficient for item in current.sufficiency):
            stop_reason = "sufficient"
            break
        windows = _windows(current.retrieval_recommendations, duration_seconds)
        if not windows:
            stop_reason = "no_visual_recommendation"
            break
        frame_limit = min(cfg.frames_per_attempt, cfg.total_frame_budget - frames_used,
                          vision_service.max_frames - frames_used)
        remaining_requests = cfg.total_inference_request_budget - requests_used
        retry_cost = vision_service.max_retries + 1
        frame_limit = min(frame_limit, remaining_requests // retry_cost * vision_service.batch_size,
                          vision_service.max_requests // retry_cost * vision_service.batch_size)
        if frame_limit < 1:
            stop_reason = "budget_exhausted"
            break
        selected_windows = windows[:min(frame_limit, remaining_requests // retry_cost,
                                        vision_service.max_requests // retry_cost)]
        attempted_windows: list[RetrievalWindow] = []
        new_results: list[VisionAnalysisResult] = []
        frame_ids: list[str] = []
        timestamps: list[float] = []
        new_event_ids: list[str] = []
        attempt_requests = 0
        reserved_on_failure = 0
        blocked_error: str | None = None
        for index, window in enumerate(selected_windows):
            remaining_frames = frame_limit - len(frame_ids)
            if remaining_frames <= 0:
                break
            request_room = cfg.total_inference_request_budget - requests_used - attempt_requests
            if request_room < retry_cost:
                break
            allocation = min(max(1, math.ceil(remaining_frames / (len(selected_windows) - index))),
                             vision_service.max_requests // retry_cost * vision_service.batch_size,
                             request_room // retry_cost * vision_service.batch_size)
            attempted_windows.append(window)
            targets = _target_times(window, current, transcription, seen_times, allocation)
            sampling = sample_window(
                video_path, source_id, output_dir, window.start_seconds, window.end_seconds,
                interval_seconds=cfg.interval_seconds / number, frame_budget=allocation,
                target_seconds=targets,
                exclude_frame_ids=sorted(seen_ids), exclude_timestamps_seconds=sorted(seen_times),
            )
            if sampling.source_video_id != source_id:
                raise ValueError("Sampler returned frames from another video")
            fresh: list[SampledFrame] = []
            for frame in sampling.frames:
                # FFmpeg's near-end fallback may decode just before the requested window.
                if frame.source_video_id != source_id or not 0 <= frame.actual_seconds <= duration_seconds:
                    raise ValueError("Sampler returned a frame outside the source video")
                if frame.frame_id in seen_ids or any(abs(frame.actual_seconds - time) <= cfg.duplicate_tolerance_seconds for time in seen_times):
                    continue
                if len(fresh) >= allocation:
                    break
                fresh.append(frame)
                seen_ids.add(frame.frame_id)
                seen_times.add(frame.actual_seconds)
            if not fresh:
                continue
            reserve = math.ceil(len(fresh) / vision_service.batch_size) * retry_cost
            if requests_used + attempt_requests + reserve > cfg.total_inference_request_budget:
                raise RuntimeError("Sampler exceeded the reserved inference budget")
            limited = sampling.model_copy(update={"frames": fresh, "statistics": sampling.statistics.model_copy(
                update={"selected_count": len(fresh)})})
            frame_ids.extend(frame.frame_id for frame in fresh)
            timestamps.extend(frame.actual_seconds for frame in fresh)
            try:
                if persist_evidence:
                    analyzed = vision_service.analyze_evidence_window(limited, persist_evidence=True)
                else:
                    analyzed = vision_service.analyze_evidence_window(limited)
            except VisionAccessBlockedError as exc:
                reserved_on_failure += reserve
                blocked_error = str(exc)
                break
            if analyzed.source_video_id != source_id or analyzed.frames_analyzed != len(fresh):
                raise ValueError("Vision result does not match sampled frames")
            if analyzed.request_count > reserve:
                raise ValueError("Vision result exceeded reserved inference requests")
            attempt_requests += analyzed.request_count
            new_event_ids.extend(event.id for event in analyzed.visual_events)
            new_results.append(analyzed)
        requests_used += attempt_requests + reserved_on_failure
        frames_used += len(frame_ids)
        if new_results:
            vision = _merge_vision(vision, new_results)
        attempt = EvidenceAttempt(number=number, windows=attempted_windows, frame_ids=frame_ids,
                                  actual_timestamps_seconds=timestamps, new_visual_event_ids=new_event_ids,
                                  inference_requests=attempt_requests,
                                  request_budget_reserved_on_failure=reserved_on_failure,
                                  status="bedrock_blocked" if blocked_error else "completed" if frame_ids else "empty",
                                  error=blocked_error)
        attempts.append(attempt)
        current, links = _reassess(current, transcription, vision, attempt, alignment_config)
        lineage.extend(links)
        if blocked_error:
            stop_reason = "bedrock_blocked"
            break
    else:
        if all(item.sufficient for item in current.sufficiency):
            stop_reason = "sufficient"
    return EvidenceRetrievalOutcome(
        source_video_id=source_id, alignment=current, vision=vision, attempts=attempts,
        lineage=lineage, frames_used=frames_used, inference_requests_used=requests_used,
        unresolved_aligned_event_ids=[event.id for event, suff in zip(current.aligned_events, current.sufficiency)
                                      if not suff.sufficient], status=stop_reason,
        clarification_candidates=[ClarificationCandidate(
            aligned_event_id=event.id, reason=suff.rationale, evidence=suff.evidence)
            for event, suff in zip(current.aligned_events, current.sufficiency) if not suff.sufficient],
    )
