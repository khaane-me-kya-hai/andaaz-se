"""Deterministic queries on a private, unvalidated procedural graph."""

from collections.abc import Iterable
from copy import deepcopy

import networkx as nx

from app.agents.contracts import ExtractedClaim
from app.schemas import EvidenceReference

from .contracts import (
    ActionPrerequisites, ClaimNode, CookGraphDocument, EvidenceNode, ProceduralEdge,
    Relation, StateTransition, claim_node_id,
)

_UNCERTAIN = {"unresolved", "unobservable"}


class ProceduralCookGraph:
    """Read-only query facade with a versioned JSON representation."""

    def __init__(self, document: CookGraphDocument) -> None:
        self._document = document.model_copy(deep=True)
        self._graph = nx.MultiDiGraph(id=document.id, schema_version=document.schema_version)
        for node in self._document.nodes:
            self._graph.add_node(node.id, record=node)
        for edge in self._document.edges:
            self._graph.add_edge(edge.source, edge.target, key=edge.id, record=edge)

    @property
    def document(self) -> CookGraphDocument:
        return self._document.model_copy(deep=True)

    def to_json(self) -> str:
        return self._document.model_dump_json()

    @classmethod
    def from_json(cls, payload: str | bytes) -> "ProceduralCookGraph":
        return cls(CookGraphDocument.model_validate_json(payload))

    def to_networkx(self) -> nx.MultiDiGraph:
        """Return an independent graph with typed node and edge records."""
        return deepcopy(self._graph)

    def _claim(self, claim_id: str) -> ExtractedClaim:
        node = self._graph.nodes[claim_node_id(claim_id)]["record"]
        return node.claim

    def _action(self, action_id: str) -> str:
        if self._claim(action_id).kind != "action":
            raise ValueError("Expected an action claim ID")
        return claim_node_id(action_id)

    def _edges(
        self, node_id: str, *, incoming: bool = False, relation: Relation | None = None,
    ) -> list[ProceduralEdge]:
        view = self._graph.in_edges if incoming else self._graph.out_edges
        return sorted(
            (edge for _, _, edge in view(node_id, data="record") if relation is None or edge.relation == relation),
            key=lambda edge: (edge.source, edge.target, edge.id),
        )

    def _claims(self, node_ids: Iterable[str]) -> list[ExtractedClaim]:
        return [self._graph.nodes[node_id]["record"].claim.model_copy(deep=True) for node_id in sorted(set(node_ids))]

    def _actions(self) -> list[ExtractedClaim]:
        return self._claims(
            node.id for node in self._document.nodes if isinstance(node, ClaimNode) and node.claim.kind == "action"
        )

    def entry_actions(self) -> list[ExtractedClaim]:
        """Return structural roots. They can still have condition or input-state gates."""
        return [
            action for action in self._actions()
            if not self._edges(claim_node_id(action.id), incoming=True, relation="dependency")
        ]

    def prerequisites(self, action_id: str) -> ActionPrerequisites:
        action = self._action(action_id)
        states = self._claims(edge.target for edge in self._edges(action, relation="consumes_state"))
        groups: dict[str, list[str]] = {}
        for state in states:
            parents = self._edges(claim_node_id(state.id), incoming=True, relation="has_state")
            owner = self._graph.nodes[parents[0].source]["record"].claim.id if parents else state.id
            groups.setdefault(owner, []).append(state.id)
        return ActionPrerequisites(
            action_ids=[claim.id for claim in self._claims(
                edge.source for edge in self._edges(action, incoming=True, relation="dependency")
            )],
            precondition_ids=[claim.id for claim in self._claims(
                edge.source for edge in self._edges(action, incoming=True, relation="precondition")
            )],
            conditional_ids=[claim.id for claim in self._claims(
                edge.source for edge in self._edges(action, incoming=True, relation="conditional")
            )],
            input_state_ids=[state.id for state in states],
            input_state_groups=dict(sorted(groups.items())),
        )

    def candidate_next_actions(
        self, *, completed_action_ids: Iterable[str] = (), satisfied_condition_ids: Iterable[str] = (),
        current_state_ids: Iterable[str] = (), active_action_ids: Iterable[str] = (),
    ) -> list[ExtractedClaim]:
        """Use only caller-supplied progress and confirmations to satisfy prerequisites."""
        completed = set(completed_action_ids)
        conditions = set(satisfied_condition_ids)
        states = set(current_state_ids)
        excluded = completed | set(active_action_ids) | {
            action_id for issue in self._document.issues for action_id in issue.action_ids
        }
        candidates = []
        for action in self._actions():
            if action.id in excluded or action.basis in _UNCERTAIN:
                continue
            required = self.prerequisites(action.id)
            if (
                completed.issuperset(required.action_ids)
                and conditions.issuperset(required.precondition_ids)
                and conditions.issuperset(required.conditional_ids)
                and all(states.intersection(alternatives) for alternatives in required.input_state_groups.values())
            ):
                candidates.append(action)
        return candidates

    def permitted_transitions(
        self, action_id: str, *, current_state_ids: Iterable[str] | None = None,
    ) -> list[StateTransition]:
        """Return declared transitions, optionally restricted to supplied prior states."""
        action = self._action(action_id)
        produced = {edge.claim_id: edge.target for edge in self._edges(action, relation="produces_state")}
        transitions = [
            StateTransition(
                claim_id=edge.claim_id, action_id=action_id,
                prior_state_id=self._graph.nodes[edge.target]["record"].claim.id,
                resulting_state_id=self._graph.nodes[produced[edge.claim_id]]["record"].claim.id,
            )
            for edge in self._edges(action, relation="consumes_state") if edge.claim_id in produced
        ]

        if current_state_ids is None:
            return transitions
        current = set(current_state_ids)
        return [item for item in transitions if item.prior_state_id in current]

    def quantities_for_ingredient(self, ingredient_id: str) -> list[ExtractedClaim]:
        """Return only quantity claims linked through the canonical has_quantity edge."""
        if self._claim(ingredient_id).kind != "ingredient":
            raise ValueError("Expected an ingredient claim ID")
        return self._claims(edge.target for edge in self._edges(
            claim_node_id(ingredient_id), relation="has_quantity",
        ))

    def ingredient_for_quantity(self, quantity_id: str) -> ExtractedClaim | None:
        """Return the ingredient attached to one quantity, if the graph declares it."""
        if self._claim(quantity_id).kind != "quantity":
            raise ValueError("Expected a quantity claim ID")
        sources = self._edges(claim_node_id(quantity_id), incoming=True, relation="has_quantity")
        return self._claims(edge.source for edge in sources)[0] if sources else None

    def actions_for_ingredient(self, ingredient_id: str) -> list[ExtractedClaim]:
        """Return actions explicitly linked to an ingredient by uses_ingredient."""
        if self._claim(ingredient_id).kind != "ingredient":
            raise ValueError("Expected an ingredient claim ID")
        return self._claims(edge.source for edge in self._edges(
            claim_node_id(ingredient_id), incoming=True, relation="uses_ingredient",
        ))

    def dependent_actions(self, action_id: str) -> list[ExtractedClaim]:
        """Return actions that explicitly depend on the supplied action."""
        self._action(action_id)
        return self._claims(edge.target for edge in self._edges(
            claim_node_id(action_id), relation="dependency",
        ))

    def ingredient_states(self, ingredient_id: str) -> list[ExtractedClaim]:
        if self._claim(ingredient_id).kind != "ingredient":
            raise ValueError("Expected an ingredient claim ID")
        return self._claims(edge.target for edge in self._edges(claim_node_id(ingredient_id), relation="has_state"))

    def associated_states(self, action_id: str) -> list[ExtractedClaim]:
        return self._claims(
            edge.target for edge in self._edges(self._action(action_id))
            if edge.relation in {"consumes_state", "produces_state"}
        )

    def checkpoints(self, action_id: str, *, observable_only: bool = False) -> list[ExtractedClaim]:
        checkpoints = self._claims(
            edge.target for edge in self._edges(self._action(action_id), relation="has_checkpoint")
        )
        return [checkpoint for checkpoint in checkpoints if not observable_only or checkpoint.basis not in _UNCERTAIN]

    def pending_checkpoints(
        self, action_id: str, *, satisfied_checkpoint_ids: Iterable[str] = (),
    ) -> list[ExtractedClaim]:
        satisfied = set(satisfied_checkpoint_ids)
        return [checkpoint for checkpoint in self.checkpoints(action_id) if checkpoint.id not in satisfied]

    def conditional_relationships(self, action_id: str) -> list[ProceduralEdge]:
        return [
            edge.model_copy(deep=True) for edge in self._edges(self._action(action_id), incoming=True)
            if edge.relation in {"conditional", "precondition"}
        ]

    def parallel_actions(self, action_id: str) -> list[ExtractedClaim]:
        return self._claims(
            edge.target for edge in self._edges(self._action(action_id), relation="parallel_with")
        )

    def unresolved_conditions(self, action_id: str | None = None) -> list[ExtractedClaim]:
        if action_id is None:
            candidates = (node.id for node in self._document.nodes if isinstance(node, ClaimNode))
        else:
            action = self._action(action_id)
            candidates = {
                edge.source for edge in self._edges(action, incoming=True)
                if edge.relation in {"conditional", "precondition", "related_to"}
            } | {
                edge.target for edge in self._edges(action)
                if edge.relation in {"has_checkpoint", "related_to"}
            }
        return [
            claim for claim in self._claims(candidates)
            if claim.kind in {"condition", "checkpoint", "knowledge_gap"} and claim.basis in _UNCERTAIN
        ]

    def evidence_for(self, claim_id: str, *, include_relationships: bool = False) -> list[EvidenceReference]:
        self._claim(claim_id)
        node_id = claim_node_id(claim_id)
        sources = {node_id}
        if include_relationships:
            sources.update(
                claim_node_id(edge.claim_id) for edge in self._edges(node_id) + self._edges(node_id, incoming=True)
            )
        targets = {edge.target for key in sources for edge in self._edges(key, relation="supports")}
        refs = []
        for target in targets:
            node = self._graph.nodes[target]["record"]
            if isinstance(node, EvidenceNode):
                refs.append(node.reference.model_copy(deep=True))
        return sorted(refs, key=lambda ref: (ref.start_seconds is None, ref.start_seconds or 0, ref.id))
