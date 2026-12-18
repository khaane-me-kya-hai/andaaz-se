"""Build a deterministic procedural draft from the existing extraction contracts."""

from collections import Counter
from itertools import combinations

import networkx as nx

from app.agents.contracts import ExtractedClaim, ExtractionOutcome
from app.schemas import EvidenceReference

from .contracts import (
    ClaimNode, CookGraphDocument, EvidenceNode, IssueCode, ProceduralEdge, Relation,
    StructuralIssue, claim_node_id, evidence_node_id, stable_id,
)
from .queries import ProceduralCookGraph

_EXPECTED_LINKS = {
    "quantity": ("ingredient",),
    "ingredient_state": ("ingredient",),
    "utensil_use": ("utensil", "action"),
    "checkpoint": ("action",),
    "state_transition": ("ingredient_state", "ingredient_state", "action"),
    "action_dependency": ("action", "action"),
    "precondition": ("condition", "action"),
    "conditional": ("condition", "action"),
}


class _DraftBuilder:
    def __init__(self, extraction: ExtractionOutcome) -> None:
        self.extraction = extraction
        counts = Counter(claim.id for claim in extraction.claims)
        self.claims = {claim.id: claim for claim in extraction.claims if counts[claim.id] == 1}
        self.rejected = [claim for claim in extraction.claims if counts[claim.id] > 1]
        self.refs: dict[str, EvidenceReference] = {}
        self.edges: list[ProceduralEdge] = []
        self.issues: list[StructuralIssue] = []
        self.state_owners: dict[str, str] = {}
        for claim_id, count in sorted(counts.items()):
            if count > 1:
                self.issue("duplicate_claim", "Multiple claims have this ID and cannot be linked unambiguously.", [claim_id])

    def issue(
        self, code: IssueCode, message: str, ids: list[str] | None = None, evidence_ids: list[str] | None = None,
    ) -> None:
        claim_ids = sorted(set(ids or []))
        linked_ids = {linked for key in claim_ids if key in self.claims for linked in self.claims[key].related_claim_ids}
        action_ids = sorted(
            key for key in set(claim_ids) | linked_ids if key in self.claims and self.claims[key].kind == "action"
        )
        self.issues.append(StructuralIssue(
            code=code, message=message, claim_ids=claim_ids, action_ids=action_ids,
            evidence_ids=sorted(set(evidence_ids or [])),
        ))

    def edge(self, claim: ExtractedClaim, source: str, target: str, relation: Relation) -> None:
        self.edges.append(ProceduralEdge(
            id=stable_id("edge", [source, target, relation, claim.id]), source=source, target=target,
            relation=relation, claim_id=claim.id,
        ))

    def collect_references(self) -> None:
        blocked: set[str] = set()
        for ref in self.extraction.evidence:
            if ref.source_id != self.extraction.source_video_id:
                blocked.add(ref.id)
                self.issue("foreign_evidence", "The evidence belongs to another source video.", evidence_ids=[ref.id])
            elif self.refs.setdefault(ref.id, ref) != ref:
                blocked.add(ref.id)
                self.issue("conflicting_evidence", "The evidence ID has conflicting source records.", evidence_ids=[ref.id])
        for ref_id in blocked:
            self.refs.pop(ref_id, None)

    def cite(self, claim: ExtractedClaim) -> None:
        embedded: dict[str, list[EvidenceReference]] = {}
        for ref in claim.evidence:
            embedded.setdefault(ref.id, []).append(ref)
        for ref_id in sorted(set(claim.evidence_ids) | embedded.keys()):
            source = self.refs.get(ref_id)
            if source is None or ref_id not in embedded or ref_id not in claim.evidence_ids:
                self.issue("missing_evidence", "A citation is missing from the claim or available source evidence.",
                           [claim.id], [ref_id])
            elif any(ref != source for ref in embedded[ref_id]):
                self.issue("conflicting_evidence", "The claim's citation differs from the source evidence.",
                           [claim.id], [ref_id])
            else:
                self.edge(claim, claim_node_id(claim.id), evidence_node_id(ref_id), "supports")

    def links(self, claim: ExtractedClaim) -> list[ExtractedClaim] | None:
        ids = claim.related_claim_ids
        missing = [key for key in ids if key not in self.claims]
        if missing:
            self.issue("missing_claim", "A relationship references an absent or ambiguous claim.", [claim.id, *ids])
            return None
        targets = [self.claims[key] for key in ids]
        kinds = tuple(target.kind for target in targets)
        expected = _EXPECTED_LINKS.get(claim.kind)
        if (
            len(set(ids)) != len(ids) or claim.id in ids
            or (expected is not None and kinds != expected)
            or (claim.kind == "parallel" and (len(kinds) < 2 or any(kind != "action" for kind in kinds)))
        ):
            self.issue("invalid_relationship", "The relationship has incompatible endpoints.", [claim.id, *ids])
            return None
        return targets

    def add_relationship(self, claim: ExtractedClaim, targets: list[ExtractedClaim]) -> None:
        node = claim_node_id(claim.id)
        ids = [claim_node_id(target.id) for target in targets]
        if claim.kind == "ingredient_state":
            self.edge(claim, ids[0], node, "has_state")
        elif claim.kind == "quantity":
            self.edge(claim, ids[0], node, "has_quantity")
        elif claim.kind == "checkpoint":
            self.edge(claim, ids[0], node, "has_checkpoint")
        elif claim.kind == "utensil_use":
            self.edge(claim, ids[1], ids[0], "uses_utensil")
        elif claim.kind == "action_dependency":
            self.edge(claim, ids[0], ids[1], "dependency")
        elif claim.kind in ("conditional", "precondition"):
            self.edge(claim, ids[0], ids[1], claim.kind)
        elif claim.kind == "parallel":
            for first, second in combinations(ids, 2):
                self.edge(claim, first, second, "parallel_with")
                self.edge(claim, second, first, "parallel_with")
        elif claim.kind == "state_transition":
            prior, resulting, _ = targets
            owner = self.state_owners.get(prior.id)
            if owner is None or owner != self.state_owners.get(resulting.id):
                self.issue("invalid_relationship", "A transition must link states of the same known ingredient.",
                           [claim.id, *claim.related_claim_ids])
                return
            self.edge(claim, ids[0], ids[1], "state_transition")
            self.edge(claim, ids[2], ids[0], "consumes_state")
            self.edge(claim, ids[2], ids[1], "produces_state")
            self.edge(claim, ids[2], claim_node_id(owner), "transforms_ingredient")
        else:
            for target, target_node in zip(targets, ids, strict=True):
                relation: Relation = "related_to"
                if claim.kind == "action" and target.kind == "ingredient":
                    relation = "uses_ingredient"
                elif claim.kind == "action" and target.kind == "utensil":
                    relation = "uses_utensil"
                self.edge(claim, node, target_node, relation)

    def check_dependencies(self) -> None:
        dependencies = nx.DiGraph()
        dependencies.add_nodes_from(claim_node_id(key) for key, claim in self.claims.items() if claim.kind == "action")
        ordered = [edge for edge in self.edges if edge.relation == "dependency"]
        dependencies.add_edges_from((edge.source, edge.target) for edge in ordered)
        for component in nx.strongly_connected_components(dependencies):
            if len(component) > 1:
                related = [edge.claim_id for edge in ordered if edge.source in component and edge.target in component]
                self.issue("dependency_cycle", "Procedural dependencies form a cycle.", related)
        descendants = {node: nx.descendants(dependencies, node) for node in dependencies}
        for edge in self.edges:
            if edge.relation != "parallel_with" or edge.source >= edge.target:
                continue
            if edge.target in descendants[edge.source] or edge.source in descendants[edge.target]:
                self.issue(
                    "parallel_dependency_conflict",
                    "The same actions are declared parallel and ordered by dependencies.",
                    [edge.claim_id, edge.source.removeprefix("claim:"), edge.target.removeprefix("claim:")],
                )

    def build(self) -> CookGraphDocument:
        self.collect_references()
        valid_links = {}
        for claim_id, claim in sorted(self.claims.items()):
            if claim.start_seconds is not None and claim.end_seconds is not None and claim.start_seconds > claim.end_seconds:
                self.issue("invalid_interval", "The claim's end precedes its start.", [claim_id])
            self.cite(claim)
            targets = self.links(claim)
            if targets is not None:
                valid_links[claim_id] = targets
                if claim.kind == "ingredient_state":
                    self.state_owners[claim_id] = targets[0].id
        for claim_id, targets in valid_links.items():
            self.add_relationship(self.claims[claim_id], targets)
        self.check_dependencies()

        # Keep list order within each claim and candidate. Canonicalize only unordered collections.
        extraction = self.extraction
        identity = extraction.model_dump(mode="json", exclude={"attempts", "cache_hit"})
        for key in ("claims", "evidence", "aligned_events", "unresolved_candidates", "processing_failures"):
            identity[key].sort(key=lambda item: stable_id(key, item))
        return CookGraphDocument(
            schema_version=1, id=stable_id("cookgraph-v1", identity), source_video_id=extraction.source_video_id,
            job_id=extraction.job_id, extraction_status=extraction.status, extraction_issue=extraction.issue,
            nodes=[
                *[ClaimNode(id=claim_node_id(i), claim=claim) for i, claim in sorted(self.claims.items())],
                *[EvidenceNode(id=evidence_node_id(i), reference=ref) for i, ref in sorted(self.refs.items())],
            ],
            edges=sorted(self.edges, key=lambda edge: edge.id),
            issues=sorted(
                {issue.model_dump_json(): issue for issue in self.issues}.values(), key=lambda item: item.model_dump_json(),
            ),
            rejected_claims=sorted(self.rejected, key=lambda claim: (claim.id, claim.model_dump_json())),
            aligned_events=sorted(extraction.aligned_events, key=lambda item: (item.id, item.model_dump_json())),
            unresolved_candidates=sorted(extraction.unresolved_candidates, key=lambda item: item.model_dump_json()),
            processing_failures=sorted(extraction.processing_failures, key=lambda item: item.model_dump_json()),
        )


def build_cookgraph(extraction: ExtractionOutcome) -> ProceduralCookGraph:
    """Construct an unvalidated graph and report structural issues without guessing fixes."""
    return ProceduralCookGraph(_DraftBuilder(extraction).build())
