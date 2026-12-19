"""Structured extraction drafts and their evidence-backed handoff."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from app.processing.evidence import ClarificationCandidate
from app.processing.orchestration import ProcessingFailure
from app.schemas import AlignedEvent, ContractId, ContractModel, EvidenceReference, MediaSeconds, Quantity

ClaimKind = Literal[
    "ingredient", "quantity", "action", "utensil", "utensil_use", "ingredient_state",
    "state_transition", "checkpoint", "visual_cue", "verbal_cue", "gesture", "technique",
    "action_dependency", "precondition", "conditional", "parallel", "condition", "knowledge_gap",
]
ClaimBasis = Literal["observed", "stated", "inferred", "unresolved", "unobservable"]
GapKind = Literal["quantity", "duration", "temperature", "state", "precondition", "technique", "other"]
ClaimId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class ClaimDraft(ContractModel):
    """Only source IDs and verbatim source text may come from the model."""

    id: ClaimId
    kind: ClaimKind
    basis: ClaimBasis
    source_text: str = Field(min_length=1, max_length=600)
    evidence_ids: list[ContractId] = Field(min_length=1, max_length=24)
    related_claim_ids: list[ClaimId] = Field(default_factory=list, max_length=12)
    gap_kind: GapKind | None = None

    @model_validator(mode="after")
    def check_claim_shape(self) -> "ClaimDraft":
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("evidence IDs must be unique per claim")
        if self.id in self.related_claim_ids or len(set(self.related_claim_ids)) != len(self.related_claim_ids):
            raise ValueError("claim links must be unique and cannot refer to the same claim")
        if self.kind == "knowledge_gap":
            if self.gap_kind is None or self.basis not in {"unresolved", "unobservable"}:
                raise ValueError("knowledge gaps require a gap kind and unresolved or unobservable basis")
        elif self.gap_kind is not None:
            raise ValueError("only knowledge gaps have a gap kind")
        return self


class ModelDraft(ContractModel):
    claims: list[ClaimDraft] = Field(max_length=150)


class ExtractedClaim(ClaimDraft):
    evidence: list[EvidenceReference]
    source_event_ids: list[ContractId]
    start_seconds: MediaSeconds | None = None
    end_seconds: MediaSeconds | None = None
    quantity: Quantity | None = None


class ExtractionConfig(ContractModel):
    require_actions: bool = False
    max_recovery_attempts: int = Field(default=1, ge=0, le=2)
    max_input_bytes: int = Field(default=128 * 1024, ge=1024, le=256 * 1024)
    max_output_tokens: int = Field(default=4096, ge=256, le=8192)
    cache_entries: int = Field(default=16, ge=0, le=64)


ExtractionStatus = Literal[
    "draft", "partial", "insufficient_evidence", "invalid_evidence", "input_limit",
    "invalid_output", "bedrock_blocked", "model_unavailable", "quota_exhausted", "external_consent_required",
]


class ExtractionOutcome(ContractModel):
    job_id: ContractId
    source_video_id: ContractId
    status: ExtractionStatus
    model_provider: str = Field(default="bedrock", min_length=1, max_length=40)
    model_id: str = Field(default="amazon.nova-lite-v1:0", min_length=1, max_length=128)
    claims: list[ExtractedClaim] = Field(default_factory=list)
    evidence: list[EvidenceReference] = Field(default_factory=list)
    aligned_events: list[AlignedEvent] = Field(default_factory=list)
    unresolved_candidates: list[ClarificationCandidate] = Field(default_factory=list)
    processing_failures: list[ProcessingFailure] = Field(default_factory=list)
    attempts: int = Field(default=0, ge=0, le=3)
    cache_hit: bool = False
    issue: str | None = None
