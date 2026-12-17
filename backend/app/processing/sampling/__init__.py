"""Deterministic local selection of timestamped frames for visual analysis."""

from .models import SampledFrame, SamplingConfig, SamplingError, SamplingResult, SamplingStatistics
from .sampler import sample_timestamp_window, sample_video

__all__ = [
    "SampledFrame",
    "SamplingConfig",
    "SamplingError",
    "SamplingResult",
    "SamplingStatistics",
    "sample_timestamp_window",
    "sample_video",
]
