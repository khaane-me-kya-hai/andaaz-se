"""Serializable contracts for expert clarification and reviewed corrections."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Union

from pydantic import Field, FiniteFloat, field_validator, model_validator

from app.processing.extraction.models import DraftRecipe
from app.processing.graph import CookGraphBuildResult
from app.processing.verification.models import KnowledgeGapClass, ProposedCorrection, VerificationOutcome
from app.schemas import (
    ClarificationRequest, ClarificationResponse, ClarificationStatus,
    ConfirmedUtensilCapacity, ContractId, ContractModel, EvidenceReference,
    Quantity,
)


class ClarificationActorRole(StrEnum):
    EXPERT = "expert"
    REVIEWER = "reviewer"
    OWNER = "owner"


class TrustedIdentityContext(ContractModel):
    """Identity/role asserted by an authenticated caller, never by a submitted name."""

    actor_id: ContractId
    role: ClarificationActorRole


class ClarificationTargetKind(StrEnum):
    INGREDIENT = "ingredient"
    ACTION = "action"
    STATE = "state"
    CHECKPOINT = "checkpoint"
    UNKNOWN = "unknown"


class ClarificationQuestion(ContractModel):
    request: ClarificationRequest
    draft_revision_id: ContractId
    candidate_id: ContractId
    classification: KnowledgeGapClass
    target_kind: ClarificationTargetKind
    original_instruction: str
    missing_information: str
    reason: str
    timestamps_seconds: list[float] = Field(default_factory=list)


class IngredientIdentityCorrection(ContractModel):
    kind: Literal["ingredient_identity"] = "ingredient_identity"
    target_id: ContractId
    ingredient_name: str = Field(min_length=1)


class IngredientQuantityCorrection(ContractModel):
    kind: Literal["ingredient_quantity"] = "ingredient_quantity"
    target_id: ContractId
    quantity: Quantity


class UtensilCapacityCorrection(ContractModel):
    kind: Literal["utensil_capacity"] = "utensil_capacity"
    target_id: ContractId
    utensil_name: str = Field(min_length=1)
    capacity: Quantity


class CookingActionCorrection(ContractModel):
    kind: Literal["cooking_action"] = "cooking_action"
    target_id: ContractId
    instruction: str = Field(min_length=1)


class IngredientStateCorrection(ContractModel):
    kind: Literal["ingredient_state"] = "ingredient_state"
    target_id: ContractId
    label: str = Field(min_length=1)
    description: str | None = None


class CompletionConditionCorrection(ContractModel):
    kind: Literal["completion_condition"] = "completion_condition"
    target_id: ContractId
    condition: str = Field(min_length=1)


class ObservableCheckpointCorrection(ContractModel):
    kind: Literal["observable_checkpoint"] = "observable_checkpoint"
    target_id: ContractId
    description: str = Field(min_length=1)
    observable: bool
    requires_user_confirmation: bool
    expected_start_state_id: ContractId | None = None
    expected_result_state_id: ContractId | None = None

    @model_validator(mode="after")
    def invisible_requires_confirmation(self) -> "ObservableCheckpointCorrection":
        if not self.observable and not self.requires_user_confirmation:
            raise ValueError("unobservable checkpoints require user confirmation")
        return self


class ProceduralDependencyCorrection(ContractModel):
    kind: Literal["procedural_dependency"] = "procedural_dependency"
    target_id: ContractId
    depends_on_action_ids: list[ContractId] = Field(default_factory=list)


class CookingMeasurementCorrection(ContractModel):
    kind: Literal["cooking_measurement"] = "cooking_measurement"
    target_id: ContractId
    duration_seconds: FiniteFloat | None = Field(default=None, ge=0)
    temperature_value: Decimal | None = Field(default=None, ge=0)
    temperature_unit: str | None = None

    @field_validator("temperature_value")
    @classmethod
    def finite_temperature(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("temperature must be finite")
        return value

    @model_validator(mode="after")
    def at_least_one_measurement(self) -> "CookingMeasurementCorrection":
        if self.duration_seconds is None and self.temperature_value is None:
            raise ValueError("provide a duration or temperature")
        if (self.temperature_value is None) != (self.temperature_unit is None):
            raise ValueError("temperature value and unit must be provided together")
        return self


StructuredCorrection = Annotated[
    Union[
        IngredientIdentityCorrection, IngredientQuantityCorrection, UtensilCapacityCorrection,
        CookingActionCorrection, IngredientStateCorrection, CompletionConditionCorrection,
        ObservableCheckpointCorrection, ProceduralDependencyCorrection, CookingMeasurementCorrection,
    ],
    Field(discriminator="kind"),
]


class ExpertAnswerRevision(ContractModel):
    answer_id: ContractId
    response: ClarificationResponse
    revision_number: int = Field(ge=1)
    responder_id: ContractId
    structured_correction: StructuredCorrection | None = None
    human_evidence: EvidenceReference
    requires_structured_confirmation: bool = False


class CorrectionReviewStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"
    APPLIED = "applied"


class CorrectionProposal(ContractModel):
    id: ContractId
    question_id: ContractId
    candidate_id: ContractId
    answer_id: ContractId
    target_id: ContractId
    summary: ProposedCorrection
    structured_correction: StructuredCorrection
    status: CorrectionReviewStatus = CorrectionReviewStatus.PROPOSED
    reviewer_id: ContractId | None = None
    review_note: str | None = None
    approval_id: ContractId | None = None
    human_evidence: EvidenceReference


class ClarificationItem(ContractModel):
    question: ClarificationQuestion
    status: ClarificationStatus = ClarificationStatus.PENDING
    answer_history: list[ExpertAnswerRevision] = Field(default_factory=list)
    proposals: list[CorrectionProposal] = Field(default_factory=list)
    skipped_by: ContractId | None = None
    skip_reason: str | None = None

    @property
    def latest_answer(self) -> ExpertAnswerRevision | None:
        return self.answer_history[-1] if self.answer_history else None


class ClarificationSessionStatus(StrEnum):
    PENDING = "pending"
    ANSWERED_UNREVIEWED = "answered_unreviewed"
    READY_TO_APPLY = "ready_to_apply"
    REVALIDATED = "revalidated"
    NEEDS_CLARIFICATION = "needs_clarification"


class RecipeRevision(ContractModel):
    revision_id: ContractId
    revision_number: int = Field(ge=1)
    source_draft_id: ContractId
    draft: DraftRecipe
    graph: CookGraphBuildResult
    verification: VerificationOutcome
    applied_correction_ids: list[ContractId] = Field(default_factory=list)


class ClarificationSession(ContractModel):
    id: ContractId
    recipe_id: ContractId
    source_video_id: ContractId
    status: ClarificationSessionStatus
    workflow_version: int = Field(ge=1)
    current_revision_id: ContractId
    current_draft: DraftRecipe
    current_graph: CookGraphBuildResult
    current_verification: VerificationOutcome
    items: list[ClarificationItem] = Field(default_factory=list)
    revisions: list[RecipeRevision] = Field(default_factory=list)
    approved_utensil_capacities: list[ConfirmedUtensilCapacity] = Field(default_factory=list)

    def pending_questions(self) -> list[ClarificationQuestion]:
        return [item.question for item in self.items if item.status == ClarificationStatus.PENDING]

    def model_dump_json(self, **kwargs):
        return super().model_dump_json(**kwargs)
