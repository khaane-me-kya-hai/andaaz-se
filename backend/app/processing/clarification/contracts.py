"""Typed commands and private snapshots for expert clarification."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from app.agents.contracts import ClaimId, ExtractedClaim, ExtractionOutcome
from app.processing.graph import CookGraphDocument
from app.processing.verification import ExpertClarificationRequest, TacitVerifyResult, TacitVerifyStatus
from app.schemas import ContractId, ContractModel, Quantity

Wording = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
Operation = Literal["create", "read", "submit", "review", "apply"]


class ClarificationLifecycle(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    APPROVED = "approved"
    REJECTED = "rejected"
    APPLIED = "applied"
    SUPERSEDED = "superseded"


class UnknownAnswer(ContractModel):
    kind: Literal["unknown"]
    reason: Wording


class ClaimAnswer(ContractModel):
    text: Wording
    target_claim_id: ClaimId | None = None


class QuantityAnswer(ClaimAnswer):
    kind: Literal["quantity"]
    amount: Quantity | None = None


class WordingAnswer(ClaimAnswer):
    """Text is the complete corrected wording when replacing a claim."""

    kind: Literal["ingredient", "action", "observable_cue", "duration", "temperature"]


class IngredientStateAnswer(ClaimAnswer):
    kind: Literal["ingredient_state"]
    ingredient_id: ClaimId


class ActionOrderAnswer(ClaimAnswer):
    kind: Literal["action_order"]
    prerequisite_action_id: ClaimId
    action_id: ClaimId


class ConditionRuleAnswer(ClaimAnswer):
    kind: Literal["prerequisite", "conditional"]
    action_id: ClaimId
    condition_id: ClaimId | None = None
    condition_text: Wording | None = None

    @model_validator(mode="after")
    def check_condition(self) -> "ConditionRuleAnswer":
        if (self.condition_id is None) == (self.condition_text is None):
            raise ValueError("Supply an existing condition ID or new condition wording")
        return self


class UtensilUseAnswer(ClaimAnswer):
    kind: Literal["utensil_usage"]
    action_id: ClaimId
    utensil_id: ClaimId | None = None
    utensil_name: Wording | None = None

    @model_validator(mode="after")
    def check_utensil(self) -> "UtensilUseAnswer":
        if (self.utensil_id is None) == (self.utensil_name is None):
            raise ValueError("Supply an existing utensil ID or a new utensil name")
        return self


ExpertAnswer = Annotated[
    UnknownAnswer | QuantityAnswer | WordingAnswer | IngredientStateAnswer | ActionOrderAnswer
    | ConditionRuleAnswer | UtensilUseAnswer,
    Field(discriminator="kind"),
]


class AnswerSubmission(ContractModel):
    id: ContractId
    expert_id: ContractId
    submitted_at: AwareDatetime
    reason: Wording
    answer: ExpertAnswer


class AnswerReview(ContractModel):
    reviewer_id: ContractId
    reviewed_at: AwareDatetime
    approved: bool
    reason: Wording


class ClarificationCase(ContractModel):
    id: ContractId
    revision_id: ContractId
    request: ExpertClarificationRequest
    attempt: int = Field(default=1, ge=1)
    status: ClarificationLifecycle = ClarificationLifecycle.PENDING
    submission: AnswerSubmission | None = None
    review: AnswerReview | None = None
    applied_revision_id: ContractId | None = None
    resolved_after_revalidation: bool | None = None
    superseded_at: AwareDatetime | None = None
    superseded_by: ContractId | None = None
    superseded_reason: Wording | None = None


class ClaimChange(ContractModel):
    before: ExtractedClaim | None = None
    after: ExtractedClaim


class AppliedCorrection(ContractModel):
    case_id: ContractId
    answer_id: ContractId
    expert_id: ContractId
    reviewer_id: ContractId
    applied_by: ContractId
    applied_at: AwareDatetime
    reason: Wording
    changes: list[ClaimChange]


class DraftRevision(ContractModel):
    id: ContractId
    parent_id: ContractId | None = None
    created_at: AwareDatetime
    extraction: ExtractionOutcome
    graph: CookGraphDocument
    validation: TacitVerifyResult
    corrections: list[AppliedCorrection] = Field(default_factory=list)

    @property
    def ready_for_publication_review(self) -> bool:
        return self.validation.status == TacitVerifyStatus.PASSED and not self.validation.clarification_requests


class ClarificationDraft(ContractModel):
    id: ContractId
    current_revision_id: ContractId
    revisions: list[DraftRevision]
    cases: list[ClarificationCase] = Field(default_factory=list)
    version: int = Field(default=1, ge=1)

    @property
    def current_revision(self) -> DraftRevision:
        return next(revision for revision in self.revisions if revision.id == self.current_revision_id)
