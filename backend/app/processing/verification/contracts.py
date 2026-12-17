"""TacitVerify results and the draft handoff to expert clarification."""

from enum import StrEnum
from typing import Literal

from pydantic import Field

from app.processing.evidence import ClarificationCandidate
from app.processing.orchestration import ProcessingFailure
from app.schemas import ClarificationRequest, ContractId, ContractModel, EvidenceReference, ValidationIssue

ValidationCategory = Literal["reference", "support", "measurement", "procedure", "checkpoint", "upstream"]
AnswerType = Literal["quantity", "duration", "temperature", "observable_cue", "procedure"]
CheckpointClassification = Literal[
    "visually_observable", "user_confirmation", "expert_clarification", "insufficient_evidence",
]


class TacitVerifyStatus(StrEnum):
    PASSED = "passed"
    REQUIRES_CLARIFICATION = "requires_clarification"
    FAILED = "failed"


class TacitVerifyIssue(ValidationIssue):
    rule_id: ContractId
    category: ValidationCategory
    suggested_question: str | None = None


class ExpertClarificationRequest(ClarificationRequest):
    claim_id: ContractId
    source_text: str
    expected_answer_type: AnswerType
    issue_ids: list[ContractId] = Field(default_factory=list)


class CheckpointAssessment(ContractModel):
    claim_id: ContractId
    action_ids: list[ContractId] = Field(default_factory=list)
    classification: CheckpointClassification
    evidence: list[EvidenceReference] = Field(default_factory=list)


class TacitVerifyResult(ContractModel):
    graph_id: ContractId
    source_video_id: ContractId
    scope: Literal["deterministic"] = "deterministic"
    status: TacitVerifyStatus
    issues: list[TacitVerifyIssue] = Field(default_factory=list)
    checkpoints: list[CheckpointAssessment] = Field(default_factory=list)
    clarification_requests: list[ExpertClarificationRequest] = Field(default_factory=list)
    unresolved_candidates: list[ClarificationCandidate] = Field(default_factory=list)
    processing_failures: list[ProcessingFailure] = Field(default_factory=list)
