"""TacitVerify issue and validation outcome contracts."""

from enum import StrEnum

from pydantic import Field

from .base import Confidence, ContractId, ContractModel
from .evidence import EvidenceReference


class ValidationSeverity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class ValidationIssueKind(StrEnum):
    MISSING_EVIDENCE = "missing_evidence"
    UNSUPPORTED_QUANTITY = "unsupported_quantity"
    CONTRADICTION = "contradiction"
    INVALID_STATE_TRANSITION = "invalid_state_transition"
    UNCLEAR_INSTRUCTION = "unclear_instruction"
    OTHER = "other"


class ValidationIssue(ContractModel):
    id: ContractId
    kind: ValidationIssueKind
    severity: ValidationSeverity
    message: str
    related_entity_ids: list[ContractId] = Field(default_factory=list)
    evidence: list[EvidenceReference] = Field(default_factory=list)
    confidence: Confidence | None = None
    requires_human_clarification: bool = False
