"""Structured deterministic TacitVerify outcomes."""

from enum import StrEnum

from pydantic import Field

from app.schemas import (
    ContractId, ContractModel, EvidenceReference, RecipeValidationStatus,
    ValidationIssue,
)


class ClaimVerificationStatus(StrEnum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    CONTRADICTORY = "contradictory"
    UNCERTAIN = "uncertain"
    REQUIRES_EXPERT_CONFIRMATION = "requires_expert_confirmation"


class KnowledgeGapClass(StrEnum):
    ESSENTIAL = "essential"
    NONESSENTIAL = "nonessential"
    INFORMATIONAL = "informational"


class CheckpointReadinessStatus(StrEnum):
    CAMERA_OBSERVABLE = "camera_observable"
    USER_CONFIRMATION = "user_confirmation"
    UNSUPPORTED = "unsupported"
    MISSING_ESSENTIAL_INFORMATION = "missing_essential_information"


class ClaimVerification(ContractModel):
    entity_id: ContractId
    claim_type: str
    status: ClaimVerificationStatus
    evidence_ids: list[ContractId] = Field(default_factory=list)
    rationale: str


class VerificationClarificationCandidate(ContractModel):
    id: ContractId
    related_entity_ids: list[ContractId] = Field(default_factory=list)
    original_instruction: str
    evidence: list[EvidenceReference] = Field(default_factory=list)
    reason: str
    missing_information: str
    priority: str
    classification: KnowledgeGapClass


class CookSyncCheckpointReadiness(ContractModel):
    checkpoint_id: ContractId | None = None
    action_id: ContractId
    status: CheckpointReadinessStatus
    ready: bool
    requires_user_confirmation: bool = False
    expected_start_state_id: ContractId | None = None
    expected_result_state_id: ContractId | None = None
    has_usable_reference_segment: bool = False
    prerequisites_evaluable: bool = True
    rationale: str
    evidence: list[EvidenceReference] = Field(default_factory=list)


class ProposedCorrection(ContractModel):
    related_entity_ids: list[ContractId] = Field(default_factory=list)
    current_value: str
    proposed_value: str | None = None
    reason: str
    evidence: list[EvidenceReference] = Field(default_factory=list)


class VerificationOutcome(ContractModel):
    validation_id: ContractId
    draft_recipe_id: ContractId
    graph_id: ContractId
    source_video_id: ContractId
    status: RecipeValidationStatus
    issues: list[ValidationIssue] = Field(default_factory=list)
    claim_verifications: list[ClaimVerification] = Field(default_factory=list)
    essential_unresolved_issue_ids: list[ContractId] = Field(default_factory=list)
    nonessential_uncertainties: list[ContractId] = Field(default_factory=list)
    clarification_candidates: list[VerificationClarificationCandidate] = Field(default_factory=list)
    cooksync_readiness: list[CookSyncCheckpointReadiness] = Field(default_factory=list)
    proposed_corrections: list[ProposedCorrection] = Field(default_factory=list)
