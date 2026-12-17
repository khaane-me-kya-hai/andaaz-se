"""Evidence sufficiency decisions and bounded retrieval outcomes."""

from pydantic import Field, model_validator

from .base import Confidence, ContractId, ContractModel
from .evidence import EvidenceReference

MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS = 2


class EvidenceRetrievalResult(ContractModel):
    id: ContractId
    attempt_number: int = Field(ge=1, le=MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS)
    query: str
    evidence: list[EvidenceReference] = Field(default_factory=list)
    resolved_ambiguity: bool
    confidence: Confidence | None = None


class EvidenceSufficiencyResult(ContractModel):
    id: ContractId
    sufficient: bool
    rationale: str
    confidence: Confidence
    evidence: list[EvidenceReference] = Field(default_factory=list)
    additional_attempts_used: int = Field(
        default=0, ge=0, le=MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS
    )
    retrieval_results: list[EvidenceRetrievalResult] = Field(default_factory=list)

    @model_validator(mode="after")
    def retrieval_count_must_be_consistent(self) -> "EvidenceSufficiencyResult":
        attempt_numbers = [result.attempt_number for result in self.retrieval_results]
        if len(attempt_numbers) != len(set(attempt_numbers)):
            raise ValueError("retrieval attempt numbers must be unique")
        if len(attempt_numbers) > self.additional_attempts_used:
            raise ValueError("retrieval results cannot exceed additional_attempts_used")
        return self
