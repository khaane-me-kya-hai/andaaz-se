"""Private session records, manual commands and future observation provenance."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from app.agents.contracts import ClaimId
from app.processing.graph.contracts import ActionPrerequisites, StateTransition
from app.processing.translation import Translation
from app.processing.vision.models import CameraComparison, CameraHint
from app.schemas import Confidence, ContractId, ContractModel, EvidenceReference, MediaSeconds
from app.schemas.calibration import CalibrationBasis

SessionStatus = Literal["cooking", "paused", "completed", "abandoned"]
ConditionValue = Literal["met", "not_met", "unknown"]
Version = Annotated[int, Field(strict=True, ge=1)]


class ActionStart(ContractModel):
    kind: Literal["start_action"]
    action_id: ClaimId


class RunCommand(ContractModel):
    action_id: ClaimId
    run_id: UUID


class ActionComplete(RunCommand):
    kind: Literal["complete_action"]
    transition_ids: list[ClaimId] = Field(default_factory=list, max_length=150)


class CheckpointConfirmation(RunCommand):
    kind: Literal["checkpoint"]
    checkpoint_id: ClaimId


class ConditionObservation(ContractModel):
    kind: Literal["condition"]
    condition_id: ClaimId
    value: ConditionValue


class IngredientObservation(ContractModel):
    kind: Literal["ingredient_state"]
    state_id: ClaimId


class Correction(ContractModel):
    kind: Literal["correct"]
    event_id: UUID
    reason: Annotated[str, Field(min_length=1, max_length=240, pattern=r"\S")]


class Lifecycle(ContractModel):
    kind: Literal["pause", "resume", "complete", "abandon"]


ManualValue = Annotated[
    ActionStart | ActionComplete | CheckpointConfirmation | ConditionObservation | IngredientObservation,
    Field(discriminator="kind"),
]
ManualCommand = Annotated[
    ActionStart | ActionComplete | CheckpointConfirmation | ConditionObservation | IngredientObservation | Lifecycle,
    Field(discriminator="kind"),
]


class ManualObservation(ContractModel):
    source: Literal["manual_confirmation"]
    value: ManualCommand
    evidence_id: Annotated[str, Field(min_length=1, max_length=180)] | None = None


class ManualCorrection(ContractModel):
    source: Literal["manual_correction"]
    value: Correction


class CameraFinding(ContractModel):
    camera_hint: CameraHint | None = None
    camera_comparison: CameraComparison | None = None
    kind: Literal["ingredient", "utensil", "action", "gesture", "ingredient_state", "colour_texture",
                  "consistency", "cooking_condition", "other"]
    description: Annotated[str, Field(min_length=1, max_length=1000)]
    confidence: Confidence
    certainty: Literal["visible", "uncertain"]
    frame_id: Annotated[str, Field(min_length=1, max_length=120)]
    candidate_checkpoint_ids: list[ClaimId] = Field(default_factory=list, max_length=20)
    uncertainty: Annotated[str, Field(min_length=1, max_length=240)] | None = None


class CameraPerception(ContractModel):
    focus_action_id: ClaimId | None = None
    focus_run_id: UUID | None = None
    request_id: UUID
    session_id: UUID
    recipe_revision_id: ContractId
    frame_id: Annotated[str, Field(min_length=1, max_length=120)]
    frame_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    findings: list[CameraFinding] = Field(default_factory=list, max_length=40)
    provider: Annotated[str, Field(min_length=1, max_length=40)]
    model_id: Annotated[str, Field(min_length=1, max_length=128)]
    processed_at: AwareDatetime
    request_count: int = Field(ge=0, le=1)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cache_hit: bool = False
    uncertainty: Annotated[str, Field(min_length=1, max_length=240)] | None = None


class CameraObservation(ContractModel):
    """Unconfirmed camera perception. It is never replayed as a tracker command."""

    source: Literal["camera"]
    value: ManualValue | CameraPerception
    confidence: Confidence | None = None
    uncertainty: Annotated[str, Field(min_length=1, max_length=240)] | None = None
    evidence_id: Annotated[str, Field(min_length=1, max_length=180)] | None = None
    request_fingerprint: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None


class CameraUsage(ContractModel):
    frames_used: int = Field(default=0, ge=0, le=30)
    requests_used: int = Field(default=0, ge=0, le=8)
    output_tokens_reserved: int = Field(default=0, ge=0, le=8192)
    in_flight_request_id: UUID | None = None
    in_flight_frame_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    lease_expires_at: AwareDatetime | None = None


class CameraAssessment(ContractModel):
    """Locally derived proposal tied to a recorded camera event and pinned graph."""

    status: Literal["checkpoint_met", "checkpoint_not_yet_met", "possible_deviation", "uncertain",
                    "not_observable", "irrelevant_observation"]
    source_event_id: UUID
    frame_id: str
    action_id: str | None = None
    checkpoint_id: str | None = None
    related_action_ids: list[str] = Field(default_factory=list, max_length=8)
    related_checkpoint_ids: list[str] = Field(default_factory=list, max_length=8)
    expected_state: str | None = None
    observed_state: str | None = None
    reason: Annotated[str, Field(min_length=1, max_length=240)]
    uncertainty: Annotated[str, Field(min_length=1, max_length=240)] | None = None
    original_evidence: list[EvidenceReference] = Field(default_factory=list, max_length=8)
    requires_user_confirmation: bool = True


class SessionEvent(ContractModel):
    id: UUID
    session_id: UUID
    observed_at: AwareDatetime
    observation: Annotated[ManualObservation | ManualCorrection | CameraObservation, Field(discriminator="source")]


class SessionRecord(ContractModel):
    id: UUID
    cook_id: ContractId
    recipe_id: ContractId
    publication_id: ContractId
    revision_id: ContractId
    graph_id: ContractId
    target: CalibrationBasis | None
    created_at: AwareDatetime
    version: Version = 1
    camera_usage: CameraUsage = Field(default_factory=CameraUsage)
    events: list[SessionEvent] = Field(default_factory=list)


class Cue(ContractModel):
    id: ClaimId
    text: str


class ConditionCue(Cue):
    value: ConditionValue


class IngredientCue(Cue):
    states: list[Cue]
    confirmed_state_id: ClaimId | None


class CheckpointCue(Cue):
    required: bool
    confirmed: bool
    evidence: list[EvidenceReference]


class ReferenceClip(ContractModel):
    playback_start_seconds: MediaSeconds | None = None
    playback_end_seconds: MediaSeconds | None = None
    start_seconds: MediaSeconds
    end_seconds: MediaSeconds | None
    evidence: list[EvidenceReference]


class ActionState(Cue):
    phase: Literal["available", "active", "blocked", "completed"]
    run_id: UUID | None
    completed_count: int
    can_repeat: bool
    blockers: list[str]
    prerequisites: ActionPrerequisites
    parallel_action_ids: list[ClaimId]
    ingredient_ids: list[ClaimId]
    checkpoints: list[CheckpointCue]
    transition_groups: dict[ClaimId, list[StateTransition]]
    reference: ReferenceClip | None
    evidence: list[EvidenceReference]


class SessionView(ContractModel):
    id: UUID
    recipe_id: ContractId
    publication_id: ContractId
    revision_id: ContractId
    title: str
    created_at: AwareDatetime
    version: Version
    status: SessionStatus
    can_complete: bool
    pending_required_action_ids: list[ClaimId]
    actions: list[ActionState]
    conditions: list[ConditionCue]
    ingredients: list[IngredientCue]
    translation: Translation
    events: list[SessionEvent]
    invalidated: dict[UUID, str]
    camera_perception_enabled: bool = False
    camera_provider: str = "bedrock"
    camera_model_id: str = "amazon.nova-lite-v1:0"
    camera_usage: CameraUsage = Field(default_factory=CameraUsage)
    camera_max_frames: int = Field(default=8, ge=1, le=30)
    camera_max_requests: int = Field(default=4, ge=1, le=8)
    camera_max_tokens: int = Field(default=1024, ge=64, le=8192)
    camera_max_image_bytes: int = Field(default=384_000, ge=1024, le=1_000_000)
    camera_max_width: int = Field(default=1280, ge=160, le=1920)
    camera_max_height: int = Field(default=720, ge=90, le=1080)
    camera_interval_seconds: float = Field(default=5.0, ge=2, le=30)
    camera_assessments: list[CameraAssessment] = Field(default_factory=list, max_length=40)
    confirmed_progress_version: int = Field(default=0, ge=0)
