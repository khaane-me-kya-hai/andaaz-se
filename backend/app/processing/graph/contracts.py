"""Versioned procedural draft graph contracts."""

import hashlib
import json
from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.agents.contracts import ExtractedClaim, ExtractionStatus
from app.processing.evidence import ClarificationCandidate
from app.processing.orchestration import ProcessingFailure
from app.schemas import AlignedEvent, ContractId, ContractModel, EvidenceReference

Relation = Literal[
    "has_quantity", "has_state", "uses_ingredient", "uses_utensil", "transforms_ingredient",
    "consumes_state", "produces_state", "state_transition", "dependency", "precondition",
    "conditional", "parallel_with", "has_checkpoint", "supports", "related_to",
]
_RELATION_ENDPOINTS = {
    "has_quantity": ("ingredient", "quantity"),
    "has_state": ("ingredient", "ingredient_state"),
    "uses_ingredient": ("action", "ingredient"),
    "uses_utensil": ("action", "utensil"),
    "transforms_ingredient": ("action", "ingredient"),
    "consumes_state": ("action", "ingredient_state"),
    "produces_state": ("action", "ingredient_state"),
    "state_transition": ("ingredient_state", "ingredient_state"),
    "dependency": ("action", "action"),
    "precondition": ("condition", "action"),
    "conditional": ("condition", "action"),
    "parallel_with": ("action", "action"),
    "has_checkpoint": ("action", "checkpoint"),
}
IssueCode = Literal[
    "duplicate_claim", "missing_claim", "invalid_relationship", "dependency_cycle",
    "parallel_dependency_conflict", "invalid_interval", "missing_evidence", "conflicting_evidence",
    "foreign_evidence",
]


def stable_id(prefix: str, value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"


def claim_node_id(claim_id: str) -> str:
    return f"claim:{claim_id}"


def evidence_node_id(evidence_id: str) -> str:
    return f"evidence:{evidence_id}"


class ClaimNode(ContractModel):
    id: ContractId
    type: Literal["claim"] = "claim"
    claim: ExtractedClaim


class EvidenceNode(ContractModel):
    id: ContractId
    type: Literal["evidence"] = "evidence"
    reference: EvidenceReference


GraphNode = Annotated[ClaimNode | EvidenceNode, Field(discriminator="type")]


class ProceduralEdge(ContractModel):
    id: ContractId
    source: ContractId
    target: ContractId
    relation: Relation
    claim_id: ContractId


class StructuralIssue(ContractModel):
    code: IssueCode
    message: str
    claim_ids: list[ContractId] = Field(default_factory=list)
    action_ids: list[ContractId] = Field(default_factory=list)
    evidence_ids: list[ContractId] = Field(default_factory=list)


class StateTransition(ContractModel):
    claim_id: ContractId
    action_id: ContractId
    prior_state_id: ContractId
    resulting_state_id: ContractId


class ActionPrerequisites(ContractModel):
    action_ids: list[ContractId]
    precondition_ids: list[ContractId]
    conditional_ids: list[ContractId]
    input_state_ids: list[ContractId]
    input_state_groups: dict[ContractId, list[ContractId]]


class CookGraphDocument(ContractModel):
    """A private and unvalidated snapshot with stable IDs for typed nodes and edges."""

    schema_version: Literal[1]
    id: ContractId
    status: Literal["unvalidated"] = "unvalidated"
    source_video_id: ContractId
    job_id: ContractId
    extraction_status: ExtractionStatus
    extraction_issue: str | None = None
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[ProceduralEdge] = Field(default_factory=list)
    issues: list[StructuralIssue] = Field(default_factory=list)
    rejected_claims: list[ExtractedClaim] = Field(default_factory=list)
    aligned_events: list[AlignedEvent] = Field(default_factory=list)
    unresolved_candidates: list[ClarificationCandidate] = Field(default_factory=list)
    processing_failures: list[ProcessingFailure] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_graph_references(self) -> "CookGraphDocument":
        nodes = {node.id: node for node in self.nodes}
        if len(nodes) != len(self.nodes) or len({edge.id for edge in self.edges}) != len(self.edges):
            raise ValueError("CookGraph node and edge IDs must be unique")
        for node in self.nodes:
            if isinstance(node, ClaimNode) and node.id != claim_node_id(node.claim.id):
                raise ValueError("Claim node ID does not match the source claim")
            if isinstance(node, EvidenceNode) and (
                node.id != evidence_node_id(node.reference.id) or node.reference.source_id != self.source_video_id
            ):
                raise ValueError("Evidence node does not match the original reference and source")
        for edge in self.edges:
            if edge.source not in nodes or edge.target not in nodes or claim_node_id(edge.claim_id) not in nodes:
                raise ValueError("CookGraph edges must reference existing endpoints and a source claim")
            source, target = nodes[edge.source], nodes[edge.target]
            if not isinstance(source, ClaimNode):
                raise ValueError("CookGraph edges must originate at claims")
            if (edge.relation == "supports") != isinstance(target, EvidenceNode):
                raise ValueError("Only support edges may point to evidence")
            expected = _RELATION_ENDPOINTS.get(edge.relation)
            if isinstance(target, ClaimNode) and expected is not None and (source.claim.kind, target.claim.kind) != expected:
                raise ValueError("CookGraph edge endpoint kinds do not match the relation")
            if isinstance(target, EvidenceNode):
                claim = source.claim
                reference = target.reference
                if edge.claim_id != claim.id or reference.id not in claim.evidence_ids or reference not in claim.evidence:
                    raise ValueError("Support edges must match evidence cited by their source claim")
        return self
