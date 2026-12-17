"""Shared output contracts and configuration for adaptive frame sampling."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import Field, field_validator

from app.schemas import (
    ContractId,
    ContractModel,
    EvidenceReference,
    EvidenceSourceKind,
    MediaSeconds,
)


class SamplingError(RuntimeError):
    """The source video could not be analyzed or selected frames extracted."""


class SamplingConfig(ContractModel):
    """Deterministic sampler controls. Limits bound candidate and output counts."""

    interval_seconds: float = Field(default=2.0, gt=0, le=3600)
    frame_budget: int = Field(default=30, ge=1, le=300)
    max_candidates: int = Field(default=1800, ge=2, le=10000)
    analysis_width: int = Field(default=160, ge=32, le=640)
    analysis_height: int = Field(default=90, ge=32, le=640)
    baseline_fraction: float = Field(default=0.25, gt=0, le=0.75)
    near_duplicate_hamming_distance: int = Field(default=2, ge=0, le=16)
    min_timestamp_separation_seconds: float = Field(default=0.05, ge=0, le=10)
    max_output_width: int = Field(default=1280, ge=1, le=4096)
    max_output_height: int = Field(default=720, ge=1, le=4096)

    @field_validator("interval_seconds", "baseline_fraction", "min_timestamp_separation_seconds")
    @classmethod
    def finite_float(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("sampling configuration values must be finite")
        return value


class SampledFrame(ContractModel):
    source_video_id: ContractId
    requested_seconds: MediaSeconds
    actual_seconds: MediaSeconds
    frame_path: str
    frame_id: ContractId
    importance_score: float = Field(ge=0, le=1)
    selection_reason: Literal[
        "beginning", "ending", "temporal_coverage", "scene_transition", "visual_change", "importance"
    ]

    def to_evidence_reference(self) -> EvidenceReference:
        """Return a shared visual evidence pointer for downstream vision modules."""
        return EvidenceReference(
            id=self.frame_id,
            source_kind=EvidenceSourceKind.VISUAL,
            source_id=self.source_video_id,
            start_seconds=self.actual_seconds,
            end_seconds=self.actual_seconds,
            uri=self.frame_path,
        )


class SamplingStatistics(ContractModel):
    duration_seconds: MediaSeconds
    requested_interval_seconds: float
    effective_interval_seconds: float
    candidate_count: int = Field(ge=0)
    selected_count: int = Field(ge=0)
    frame_budget: int = Field(ge=1)
    baseline_count: int = Field(ge=0)
    scene_transition_count: int = Field(ge=0)
    near_duplicate_suppressed_count: int = Field(ge=0)
    mean_importance_score: float = Field(ge=0, le=1)
    cache_hit: bool
    analysis_window_start_seconds: MediaSeconds
    analysis_window_end_seconds: MediaSeconds


class SamplingResult(ContractModel):
    source_video_id: ContractId
    frames: list[SampledFrame] = Field(default_factory=list)
    statistics: SamplingStatistics
