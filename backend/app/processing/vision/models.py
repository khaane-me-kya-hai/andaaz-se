"""Validated contracts for provider-grounded visual analysis output."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import Field, field_validator

from app.schemas import ContractId, ContractModel, Confidence, GestureKind, VisualEvent


ObservationKind = Literal[
    "ingredient", "utensil", "action", "gesture", "ingredient_state",
    "colour_texture", "consistency", "cooking_condition", "instruction", "other",
]


class CameraComparison(ContractModel):
    """Tentative visual comparison, never a cooking-progress confirmation."""

    checkpoint_id: ContractId
    status: Literal["checkpoint_met", "checkpoint_not_yet_met", "possible_deviation", "uncertain", "not_observable", "irrelevant_observation"]
    confidence: Confidence
    reason: str = Field(min_length=1, max_length=240)


CameraHint = Literal["grate", "slice", "chop", "peel", "other_step", "unrelated", "unclear", "show_step"]


class VisionObservation(ContractModel):
    """A model observation tied only to frame IDs supplied in this request."""

    kind: ObservationKind
    description: str = Field(min_length=1, max_length=1000)
    certainty: Literal["visible", "uncertain"]
    confidence: Confidence
    supporting_frame_ids: list[ContractId] = Field(min_length=1, max_length=5)
    uncertainty: str | None = Field(default=None, min_length=1, max_length=240)
    camera_hint: CameraHint | None = None
    camera_comparison: CameraComparison | None = None
    gesture: GestureKind | None = None
    candidate_checkpoint_ids: list[ContractId] = Field(default_factory=list, max_length=20)

    @field_validator("description")
    @classmethod
    def strip_description(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("description must not be blank")
        return value

    @field_validator("supporting_frame_ids")
    @classmethod
    def unique_frame_ids(cls, value: list[ContractId]) -> list[ContractId]:
        if len(value) != len(set(value)):
            raise ValueError("supporting_frame_ids must be unique")
        return value


class _ModelResponse(ContractModel):
    observations: list[VisionObservation] = Field(default_factory=list, max_length=40)


class VisionAnalysisResult(ContractModel):
    source_video_id: ContractId
    model_provider: str = Field(default="bedrock", min_length=1, max_length=40)
    model_id: str = Field(default="amazon.nova-lite-v1:0", min_length=1, max_length=128)
    observations: list[VisionObservation] = Field(default_factory=list)
    visual_events: list[VisualEvent] = Field(default_factory=list)
    frames_analyzed: int = Field(ge=0, le=30)
    request_count: int = Field(ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cache_hit: bool = False
    cache_key: str
    evidence_uploaded_count: int = Field(default=0, ge=0)


def observation_types(
    events: Sequence[VisualEvent], observations: Sequence[VisionObservation],
) -> dict[str, tuple[str | None, bool]]:
    """Bind observation kind and uncertainty to the exact event and its frames.

    Multiple independent observations can share an image. Ambiguous or legacy
    records retain conservative uncertainty, but a matched visible observation
    is not contaminated by an unrelated uncertain observation of the same frame.
    """
    index: dict[tuple, set[tuple[str, bool]]] = {}
    uncertain_frames = set()
    for obs in observations:
        frames = frozenset(obs.supporting_frame_ids)
        uncertain = obs.certainty == "uncertain"
        if uncertain:
            uncertain_frames.update(frames)
        index.setdefault((obs.description, frames), set()).add((obs.kind, uncertain))
    result = {}
    for event in events:
        prefix = "Uncertain observation:"
        marked = event.description.startswith(prefix)
        description = event.description[len(prefix):].strip() if marked else event.description
        frames = frozenset(ref.id for ref in event.evidence if ref.source_kind == "visual")
        matches = index.get((description, frames), set())
        kinds = {kind for kind, _ in matches}
        uncertain = marked or (any(flag for _, flag in matches) if matches else bool(frames & uncertain_frames))
        kind = next(iter(kinds)) if len(kinds) == 1 else None
        if kind in {"action", "gesture"} and len({ref.start_seconds for ref in event.evidence
                                                  if ref.start_seconds is not None}) < 2:
            uncertain = True
        result[event.id] = (kind, uncertain)
    return result
