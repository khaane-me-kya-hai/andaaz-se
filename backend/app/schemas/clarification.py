"""Human-in-the-loop clarification request and response contracts."""

from enum import StrEnum

from pydantic import Field

from .base import ContractId, ContractModel
from .evidence import EvidenceReference


class ClarificationStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    SKIPPED = "skipped"
    SUPERSEDED = "superseded"


class ClarificationRequest(ContractModel):
    id: ContractId
    question: str
    context: str | None = None
    related_entity_ids: list[ContractId] = Field(default_factory=list)
    evidence: list[EvidenceReference] = Field(default_factory=list)
    status: ClarificationStatus = ClarificationStatus.PENDING


class ClarificationResponse(ContractModel):
    id: ContractId
    request_id: ContractId
    answer: str
    evidence: list[EvidenceReference] = Field(default_factory=list)
