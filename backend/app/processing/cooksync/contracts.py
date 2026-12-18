"""Private session records, manual commands and future observation provenance."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from app.agents.contracts import ClaimId
from app.processing.graph.contracts import ActionPrerequisites, StateTransition
from app.processing.translation import Translation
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


class CameraObservation(ContractModel):
    """Future observation data. The manual API does not accept this source or advance from it."""

    source: Literal["camera"]
    value: ManualValue
    confidence: Confidence | None = None
    uncertainty: Annotated[str, Field(min_length=1, max_length=240)] | None = None
    evidence_id: Annotated[str, Field(min_length=1, max_length=180)] | None = None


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
