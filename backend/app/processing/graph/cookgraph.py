"""Stable, evidence-preserving procedural graph built from draft recipes."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from enum import StrEnum
from typing import Iterable, Sequence

import networkx as nx
from pydantic import Field

from app.processing.extraction.models import DraftRecipe
from app.schemas import (
    ContractModel, CookGraph, CookGraphEdge, CookGraphNode, CookGraphNodeKind,
    CookGraphRelation, EvidenceReference, IngredientState,
)

GRAPH_SCHEMA_VERSION = 1


class GraphValidationError(ValueError):
    pass


class GraphDiagnostic(ContractModel):
    code: str
    message: str
    entity_ids: list[str] = Field(default_factory=list)
    severity: str = "error"


class TransitionStatus(StrEnum):
    SUPPORTED = "supported"
    BLOCKED = "blocked"
    UNKNOWN = "unknown"


class TransitionAssessment(ContractModel):
    status: TransitionStatus
    action_id: str
    missing_prerequisites: list[str] = Field(default_factory=list)
    unmet_conditions: list[str] = Field(default_factory=list)
    required_checkpoints: list[str] = Field(default_factory=list)
    rationale: str


class CookGraphBuildResult(ContractModel):
    draft_recipe_id: str
    source_video_id: str
    graph: CookGraph
    diagnostics: list[GraphDiagnostic] = Field(default_factory=list)
    is_valid: bool


def _stable_id(kind: str, *parts: str) -> str:
    payload = json.dumps([kind, *parts], ensure_ascii=False, separators=(",", ":"))
    return f"{kind}-" + hashlib.sha256(payload.encode()).hexdigest()[:24]


def _provenance(draft: DraftRecipe, entity_id: str) -> str:
    if entity_id == "recipe-name" and draft.name_is_inferred:
        return "inferred"
    return next((claim.provenance for claim in draft.claim_annotations if claim.entity_id == entity_id), "uncertain")


def _node(node_id: str, kind: CookGraphNodeKind, label: str, entity_id: str | None,
          evidence: Sequence[EvidenceReference] = (), start: float | None = None,
          end: float | None = None, confidence: float | None = None,
          provenance: str | None = None, metadata: dict | None = None) -> CookGraphNode:
    return CookGraphNode(id=node_id, kind=kind, label=label, entity_id=entity_id,
                         evidence=list(evidence), start_seconds=start, end_seconds=end,
                         confidence=confidence, provenance=provenance, metadata=metadata or {})


def _edge(source: str, target: str, relation: CookGraphRelation, *, entity_key: str,
          condition: str | None = None, parallel_group_id: str | None = None,
          confidence: float | None = None, evidence: Sequence[EvidenceReference] = (),
          provenance: str | None = None, uncertain: bool = False, metadata: dict | None = None) -> CookGraphEdge:
    return CookGraphEdge(id=_stable_id("edge", source, target, relation.value, entity_key),
                         source_node_id=source, target_node_id=target, relation=relation,
                         condition=condition, parallel_group_id=parallel_group_id,
                         confidence=confidence, evidence=list(evidence), provenance=provenance,
                         uncertain=uncertain, metadata=metadata or {})


def build_cookgraph(draft: DraftRecipe) -> CookGraphBuildResult:
    """Build a deterministic directed typed multigraph representation from a draft."""
    diagnostics = validate_draft_recipe(draft)
    ingredient_map = {item.id: item for item in draft.ingredients}
    action_map = {item.id: item for item in draft.actions}
    nodes: dict[str, CookGraphNode] = {}
    edges: dict[str, CookGraphEdge] = {}

    def put_node(item: CookGraphNode) -> None:
        old = nodes.get(item.id)
        if old and old != item:
            diagnostics.append(GraphDiagnostic(code="conflicting_node", message="Stable node ID has conflicting content", entity_ids=[item.entity_id or item.id]))
        else:
            nodes[item.id] = item

    def put_edge(item: CookGraphEdge) -> None:
        old = edges.get(item.id)
        if old and old != item:
            diagnostics.append(GraphDiagnostic(code="conflicting_edge", message="Stable edge ID has conflicting content", entity_ids=[item.id]))
        else:
            edges[item.id] = item

    for ingredient in draft.ingredients:
        ingredient_node = _stable_id("ingredient", ingredient.id)
        quantity = ingredient.quantity.model_dump(mode="json")
        put_node(_node(ingredient_node, CookGraphNodeKind.INGREDIENT, ingredient.name, ingredient.id,
                       ingredient.evidence, provenance=_provenance(draft, ingredient.id),
                       metadata={"quantity": quantity, "initial_state_id": ingredient.initial_state_id,
                                 "current_state_id": ingredient.current_state_id}))
        for state in ingredient.states:
            state_node = _stable_id("state", state.id)
            put_node(_node(state_node, CookGraphNodeKind.INGREDIENT_STATE, state.label, state.id,
                           state.evidence, start=state.observed_at_seconds,
                           provenance=_provenance(draft, state.id),
                           metadata={"ingredient_id": ingredient.id, "description": state.description}))
            put_edge(_edge(ingredient_node, state_node, CookGraphRelation.TRANSFORMS,
                           entity_key=state.id, evidence=state.evidence,
                           provenance=_provenance(draft, state.id)))

    checkpoint_indexes = {id(checkpoint): index for index, checkpoint in enumerate(draft.checkpoints)}
    for action in draft.actions:
        action_node = _stable_id("action", action.id)
        detail = next((value for value in draft.action_details if value.action_id == action.id), None)
        checkpoints = [(checkpoint_indexes[id(item)], item) for item in draft.checkpoints if item.action_id == action.id]
        metadata = {"instruction": action.instruction, "condition": action.condition,
                    "input_state_ids": list(action.input_state_ids), "output_state_ids": list(action.output_state_ids),
                    "depends_on_action_ids": list(action.depends_on_action_ids),
                    "duration_seconds": action.duration_seconds,
                    "temperature_value": str(action.temperature_value) if action.temperature_value is not None else None,
                    "temperature_unit": action.temperature_unit,
                    "parallel_group_id": action.parallel_group_id,
                    "checkpoint_ids": [_stable_id("checkpoint", draft.id, str(i)) for i, _ in checkpoints],
                    "permitted_next_action_ids": sorted({x for _, checkpoint in checkpoints for x in checkpoint.permitted_next_action_ids}),
                    "requires_user_confirmation": any(c.requires_user_confirmation for _, c in checkpoints),
                    "observable": all(c.observable for _, c in checkpoints) if checkpoints else None,
                    "source_quotes": [c.source_quote for _, c in checkpoints]}
        if detail:
            metadata.update({"technique": detail.technique,
                             "gesture": detail.gesture.value if detail.gesture else None,
                             "commentary": detail.source_quote})
        put_node(_node(action_node, CookGraphNodeKind.ACTION, action.instruction, action.id,
                       action.evidence, action.start_seconds, action.end_seconds, action.confidence,
                       _provenance(draft, action.id), metadata))
        for ingredient_id in action.ingredient_ids:
            put_edge(_edge(_stable_id("ingredient", ingredient_id), action_node, CookGraphRelation.USES,
                           entity_key=action.id + ingredient_id, evidence=action.evidence,
                           provenance=_provenance(draft, action.id)))
        for state_id in action.input_state_ids:
            put_edge(_edge(_stable_id("state", state_id), action_node, CookGraphRelation.EXPECTS_STATE,
                           entity_key=action.id + state_id, evidence=action.evidence,
                           provenance=_provenance(draft, action.id)))
        for state_id in action.output_state_ids:
            put_edge(_edge(action_node, _stable_id("state", state_id), CookGraphRelation.TRANSFORMS,
                           entity_key=action.id + state_id, evidence=action.evidence,
                           provenance=_provenance(draft, action.id)))
        for prerequisite in action.depends_on_action_ids:
            put_edge(_edge(_stable_id("action", prerequisite), action_node, CookGraphRelation.DEPENDS_ON,
                           entity_key=action.id + prerequisite, condition=action.condition,
                           confidence=action.confidence, evidence=action.evidence,
                           provenance=_provenance(draft, action.id),
                           uncertain=_provenance(draft, action.id) in {"inferred", "uncertain"}))
        if action.condition:
            condition_node = _stable_id("condition", action.id, action.condition)
            put_node(_node(condition_node, CookGraphNodeKind.CONDITION, action.condition, action.id,
                           action.evidence, confidence=action.confidence,
                           provenance=_provenance(draft, action.id),
                           metadata={"requires_confirmation": True}))
            put_edge(_edge(condition_node, action_node, CookGraphRelation.CONDITIONAL,
                           entity_key=action.id + action.condition, condition=action.condition,
                           confidence=action.confidence, evidence=action.evidence,
                           provenance=_provenance(draft, action.id),
                           uncertain=_provenance(draft, action.id) in {"inferred", "uncertain"}))

    # Checkpoint entities retain expectations, confirmations and original quotes.
    for index, checkpoint in enumerate(draft.checkpoints):
        checkpoint_id = _stable_id("checkpoint", draft.id, str(index))
        action_node = _stable_id("action", checkpoint.action_id)
        metadata = {"description": checkpoint.description,
                    "expected_start_state_id": checkpoint.expected_start_state_id,
                    "expected_result_state_id": checkpoint.expected_result_state_id,
                    "permitted_next_action_ids": checkpoint.permitted_next_action_ids,
                    "observable": checkpoint.observable,
                    "requires_user_confirmation": checkpoint.requires_user_confirmation,
                    "source_quote": checkpoint.source_quote,
                    "provenance": checkpoint.provenance}
        checkpoint_times = [value for ref in checkpoint.evidence
                            for value in (ref.start_seconds, ref.end_seconds) if value is not None]
        put_node(_node(checkpoint_id, CookGraphNodeKind.CHECKPOINT, checkpoint.description,
                       checkpoint.action_id, checkpoint.evidence,
                       start=min(checkpoint_times) if checkpoint_times else None,
                       end=max(checkpoint_times) if checkpoint_times else None,
                       confidence=checkpoint.confidence,
                       provenance=checkpoint.provenance, metadata=metadata))
        put_edge(_edge(action_node, checkpoint_id, CookGraphRelation.COMPLETES_AT,
                       entity_key=checkpoint_id, confidence=checkpoint.confidence,
                       evidence=checkpoint.evidence, provenance=checkpoint.provenance,
                       uncertain=not checkpoint.observable or checkpoint.requires_user_confirmation))
        if checkpoint.expected_start_state_id:
            put_edge(_edge(_stable_id("state", checkpoint.expected_start_state_id), action_node,
                           CookGraphRelation.HAS_PRECONDITION, entity_key=checkpoint_id + "start",
                           confidence=checkpoint.confidence, evidence=checkpoint.evidence,
                           provenance=checkpoint.provenance,
                           uncertain=not checkpoint.observable or checkpoint.requires_user_confirmation,
                           metadata={"checkpoint_id": checkpoint_id}))
        if checkpoint.expected_result_state_id:
            put_edge(_edge(checkpoint_id, _stable_id("state", checkpoint.expected_result_state_id),
                           CookGraphRelation.TRANSFORMS, entity_key=checkpoint_id + "result",
                           confidence=checkpoint.confidence, evidence=checkpoint.evidence,
                           provenance=checkpoint.provenance, uncertain=not checkpoint.observable,
                           metadata={"checkpoint_id": checkpoint_id}))
        for next_id in checkpoint.permitted_next_action_ids:
            put_edge(_edge(checkpoint_id, _stable_id("action", next_id), CookGraphRelation.PERMITS_NEXT,
                           entity_key=checkpoint_id + next_id, condition=checkpoint.description,
                           confidence=checkpoint.confidence, evidence=checkpoint.evidence,
                           provenance=checkpoint.provenance,
                           uncertain=not checkpoint.observable or checkpoint.requires_user_confirmation,
                           metadata={"checkpoint_id": checkpoint_id}))

    # Parallel relation is undirected in meaning but represented by two directed edges.
    parallel_groups: dict[str, list[str]] = defaultdict(list)
    for action in draft.actions:
        if action.parallel_group_id:
            parallel_groups[action.parallel_group_id].append(action.id)
    for group, action_ids in parallel_groups.items():
        for left_index, left in enumerate(sorted(action_ids)):
            for right in sorted(action_ids)[left_index + 1:]:
                if right in action_map[left].depends_on_action_ids or left in action_map[right].depends_on_action_ids:
                    continue
                for source, target in ((left, right), (right, left)):
                    put_edge(_edge(_stable_id("action", source), _stable_id("action", target),
                                   CookGraphRelation.PARALLEL_WITH, entity_key=group,
                                   parallel_group_id=group, evidence=[*action_map[source].evidence, *action_map[target].evidence],
                                   provenance=_provenance(draft, source), metadata={"group_id": group}))

    graph = CookGraph(id=_stable_id("cookgraph", draft.id), nodes=[nodes[key] for key in sorted(nodes)],
                      edges=[edges[key] for key in sorted(edges)], draft_recipe_id=draft.id,
                      source_video_id=draft.source_video_id, schema_version=GRAPH_SCHEMA_VERSION)
    diagnostics.extend(validate_cookgraph(graph))
    diagnostics.extend(_validate_parallel_dependency(draft))
    return CookGraphBuildResult(draft_recipe_id=draft.id, source_video_id=draft.source_video_id,
                                graph=graph, diagnostics=_dedup_diagnostics(diagnostics),
                                is_valid=not any(item.severity == "error" for item in diagnostics))


def validate_draft_recipe(draft: DraftRecipe) -> list[GraphDiagnostic]:
    diagnostics: list[GraphDiagnostic] = []
    ingredients = {item.id: item for item in draft.ingredients}
    actions = {item.id: item for item in draft.actions}
    states: dict[str, IngredientState] = {}
    for ingredient in draft.ingredients:
        if ingredient.initial_state_id and ingredient.initial_state_id not in {s.id for s in ingredient.states}:
            diagnostics.append(GraphDiagnostic(code="unknown_initial_state", message="Ingredient initial state is missing", entity_ids=[ingredient.id, ingredient.initial_state_id]))
        if ingredient.current_state_id and ingredient.current_state_id not in {s.id for s in ingredient.states}:
            diagnostics.append(GraphDiagnostic(code="unknown_current_state", message="Ingredient current state is missing", entity_ids=[ingredient.id, ingredient.current_state_id]))
        for state in ingredient.states:
            if state.id in states:
                diagnostics.append(GraphDiagnostic(code="duplicate_state_id", message="State ID is duplicated", entity_ids=[state.id]))
            states[state.id] = state
            if state.ingredient_id != ingredient.id:
                diagnostics.append(GraphDiagnostic(code="state_owner_mismatch", message="State belongs to a different ingredient", entity_ids=[state.id, state.ingredient_id, ingredient.id]))
    for action in draft.actions:
        if len(action.depends_on_action_ids) != len(set(action.depends_on_action_ids)):
            diagnostics.append(GraphDiagnostic(code="duplicate_prerequisite", message="Action prerequisites contain duplicates", entity_ids=[action.id]))
        for dep in action.depends_on_action_ids:
            if dep == action.id or dep not in actions:
                diagnostics.append(GraphDiagnostic(code="invalid_prerequisite", message="Prerequisite is self-referential or unknown", entity_ids=[action.id, dep]))
        for ingredient_id in action.ingredient_ids:
            if ingredient_id not in ingredients:
                diagnostics.append(GraphDiagnostic(code="unknown_ingredient", message="Action references an unknown ingredient", entity_ids=[action.id, ingredient_id]))
        for state_id in action.input_state_ids + action.output_state_ids:
            if state_id not in states:
                diagnostics.append(GraphDiagnostic(code="unknown_state", message="Action references an unknown state", entity_ids=[action.id, state_id]))
            elif state_id in states and action.ingredient_ids and states[state_id].ingredient_id not in action.ingredient_ids:
                diagnostics.append(GraphDiagnostic(code="state_ingredient_mismatch", message="Action state is not linked to one of its listed ingredients", entity_ids=[action.id, state_id], severity="warning"))
    for checkpoint in draft.checkpoints:
        if checkpoint.action_id not in actions:
            diagnostics.append(GraphDiagnostic(code="unknown_checkpoint_action", message="Checkpoint references an unknown action", entity_ids=[checkpoint.action_id]))
        for next_id in checkpoint.permitted_next_action_ids:
            if next_id not in actions:
                diagnostics.append(GraphDiagnostic(code="unknown_permitted_action", message="Checkpoint permits an unknown action", entity_ids=[checkpoint.action_id, next_id]))
        for state_id in [checkpoint.expected_start_state_id, checkpoint.expected_result_state_id]:
            if state_id and state_id not in states:
                diagnostics.append(GraphDiagnostic(code="unknown_checkpoint_state", message="Checkpoint references an unknown state", entity_ids=[checkpoint.action_id, state_id]))
        if not checkpoint.observable and not checkpoint.requires_user_confirmation:
            diagnostics.append(GraphDiagnostic(code="unconfirmed_unobservable_checkpoint", message="Unobservable checkpoint requires user confirmation", entity_ids=[checkpoint.action_id]))
    evidence: dict[str, EvidenceReference] = {}
    for ref in draft.evidence:
        evidence[ref.id] = ref
        if ref.source_id != draft.source_video_id:
            diagnostics.append(GraphDiagnostic(code="evidence_source_mismatch", message="Evidence source video differs from draft", entity_ids=[ref.id]))
    evidence_groups: list[tuple[str, Iterable[EvidenceReference]]] = []
    evidence_groups.extend((ingredient.id, ingredient.evidence) for ingredient in draft.ingredients)
    evidence_groups.extend((state.id, state.evidence) for ingredient in draft.ingredients for state in ingredient.states)
    evidence_groups.extend((action.id, action.evidence) for action in draft.actions)
    evidence_groups.extend((item.action_id, item.evidence) for item in draft.action_details)
    evidence_groups.extend((item.action_id, item.evidence) for item in draft.checkpoints)
    for owner, refs in evidence_groups:
        for ref in refs:
            if ref.id not in evidence or evidence[ref.id] != ref:
                diagnostics.append(GraphDiagnostic(code="unknown_evidence", message="Entity uses evidence absent from draft catalog", entity_ids=[owner, ref.id]))
    for item in draft.claim_annotations:
        for ref in item.evidence:
            if ref.id not in evidence or evidence[ref.id] != ref:
                diagnostics.append(GraphDiagnostic(code="unknown_claim_evidence", message="Claim annotation uses evidence absent from draft", entity_ids=[item.entity_id, ref.id]))
    return _dedup_diagnostics(diagnostics)


def validate_cookgraph(graph: CookGraph) -> list[GraphDiagnostic]:
    diagnostics = []
    nodes = {node.id: node for node in graph.nodes}
    ids = [node.id for node in graph.nodes]
    if len(ids) != len(set(ids)):
        diagnostics.append(GraphDiagnostic(code="duplicate_node_id", message="Graph node IDs must be unique"))
    edge_ids = [edge.id for edge in graph.edges]
    if len(edge_ids) != len(set(edge_ids)):
        diagnostics.append(GraphDiagnostic(code="duplicate_edge_id", message="Graph edge IDs must be unique"))
    for edge in graph.edges:
        source, target = nodes.get(edge.source_node_id), nodes.get(edge.target_node_id)
        if source is None or target is None:
            diagnostics.append(GraphDiagnostic(code="unknown_node_reference", message="Edge references an unknown node", entity_ids=[edge.id]))
            continue
        if edge.relation == CookGraphRelation.DEPENDS_ON and (source.kind != CookGraphNodeKind.ACTION or target.kind != CookGraphNodeKind.ACTION):
            diagnostics.append(GraphDiagnostic(code="invalid_dependency_edge", message="Action dependencies must connect actions", entity_ids=[edge.id]))
        if edge.relation == CookGraphRelation.PARALLEL_WITH and (source.kind != CookGraphNodeKind.ACTION or target.kind != CookGraphNodeKind.ACTION):
            diagnostics.append(GraphDiagnostic(code="invalid_parallel_edge", message="Parallel relationships must connect actions", entity_ids=[edge.id]))
        if edge.relation == CookGraphRelation.CONDITIONAL and (source.kind != CookGraphNodeKind.CONDITION or target.kind != CookGraphNodeKind.ACTION):
            diagnostics.append(GraphDiagnostic(code="invalid_conditional_edge", message="Conditional edges must connect a condition to an action", entity_ids=[edge.id]))
        if edge.relation == CookGraphRelation.PERMITS_NEXT and (source.kind != CookGraphNodeKind.CHECKPOINT or target.kind != CookGraphNodeKind.ACTION):
            diagnostics.append(GraphDiagnostic(code="invalid_permitted_transition", message="Permitted transitions must connect a checkpoint to an action", entity_ids=[edge.id]))
        if edge.relation == CookGraphRelation.COMPLETES_AT and (source.kind != CookGraphNodeKind.ACTION or target.kind != CookGraphNodeKind.CHECKPOINT):
            diagnostics.append(GraphDiagnostic(code="invalid_checkpoint_edge", message="Checkpoint completion edges must connect an action to a checkpoint", entity_ids=[edge.id]))
        for ref in edge.evidence:
            if graph.source_video_id and ref.source_id != graph.source_video_id:
                diagnostics.append(GraphDiagnostic(code="invalid_edge_evidence", message="Edge evidence source differs from graph source", entity_ids=[edge.id, ref.id]))
    dependency_graph = nx.DiGraph()
    actions = {node.id: node.entity_id or node.id for node in graph.nodes
               if node.kind == CookGraphNodeKind.ACTION}
    dependency_graph.add_nodes_from(actions)
    dependency_graph.add_edges_from((edge.source_node_id, edge.target_node_id) for edge in graph.edges
                                    if edge.relation == CookGraphRelation.DEPENDS_ON
                                    and edge.source_node_id in actions and edge.target_node_id in actions)
    cycles = []
    for cycle in nx.simple_cycles(dependency_graph):
        if not cycle:
            continue
        rotations = [cycle[index:] + cycle[:index] for index in range(len(cycle))]
        canonical = min(rotations, key=lambda values: tuple(actions[node] for node in values))
        entity_ids = [actions[node] for node in canonical]
        if entity_ids not in cycles:
            cycles.append(entity_ids)
    diagnostics.extend(GraphDiagnostic(code="prerequisite_cycle", message="Action prerequisite graph contains a cycle",
                                       entity_ids=cycle) for cycle in sorted(cycles))
    for node in graph.nodes:
        for ref in node.evidence:
            if graph.source_video_id and ref.source_id != graph.source_video_id:
                diagnostics.append(GraphDiagnostic(code="invalid_node_evidence", message="Node evidence source differs from graph source", entity_ids=[node.id, ref.id]))
    return _dedup_diagnostics(diagnostics)


def _validate_parallel_dependency(draft: DraftRecipe) -> list[GraphDiagnostic]:
    by_id = {action.id: action for action in draft.actions}
    groups: dict[str, set[str]] = defaultdict(set)
    for action in draft.actions:
        if action.parallel_group_id:
            groups[action.parallel_group_id].add(action.id)
    diagnostics = []
    for group, members in groups.items():
        for member in members:
            conflict = set(by_id[member].depends_on_action_ids) & members
            if conflict:
                diagnostics.append(GraphDiagnostic(code="parallel_dependency_conflict", message="Parallel actions cannot be prerequisites of each other", entity_ids=[group, member, *sorted(conflict)]))
    return diagnostics


def _dedup_diagnostics(diagnostics: Sequence[GraphDiagnostic]) -> list[GraphDiagnostic]:
    unique = {(item.code, tuple(item.entity_ids), item.message): item for item in diagnostics}
    return [unique[key] for key in sorted(unique)]


def load_networkx(graph: CookGraph | str | bytes | dict) -> nx.MultiDiGraph:
    """Load a validated serializable graph contract into a typed directed multigraph."""
    if isinstance(graph, (str, bytes)):
        graph = CookGraph.model_validate_json(graph)
    elif isinstance(graph, dict):
        graph = CookGraph.model_validate(graph)
    diagnostics = validate_cookgraph(graph)
    if diagnostics:
        raise GraphValidationError("Invalid CookGraph: " + "; ".join(item.code for item in diagnostics))
    network = nx.MultiDiGraph(id=graph.id, draft_recipe_id=graph.draft_recipe_id,
                              source_video_id=graph.source_video_id, schema_version=graph.schema_version)
    for node in graph.nodes:
        network.add_node(node.id, **node.model_dump(mode="json"))
    for edge in graph.edges:
        network.add_edge(edge.source_node_id, edge.target_node_id, key=edge.id,
                          **edge.model_dump(mode="json"))
    return network


def serialize_networkx(network: nx.MultiDiGraph) -> CookGraph:
    nodes = [CookGraphNode.model_validate(dict(data)) for _, data in sorted(network.nodes(data=True))]
    edges = [CookGraphEdge.model_validate(dict(data)) for _, _, _, data in sorted(
        network.edges(keys=True, data=True), key=lambda item: item[2])]
    graph = CookGraph(id=network.graph["id"], nodes=nodes, edges=edges,
                      draft_recipe_id=network.graph.get("draft_recipe_id"),
                      source_video_id=network.graph.get("source_video_id"),
                      schema_version=network.graph.get("schema_version", GRAPH_SCHEMA_VERSION))
    diagnostics = validate_cookgraph(graph)
    if diagnostics:
        raise GraphValidationError("Invalid CookGraph: " + "; ".join(item.code for item in diagnostics))
    return graph


def _network(graph: CookGraph | nx.MultiDiGraph) -> nx.MultiDiGraph:
    return graph if isinstance(graph, nx.MultiDiGraph) else load_networkx(graph)


def action_prerequisites(graph: CookGraph | nx.MultiDiGraph, action_id: str) -> list[str]:
    network = _network(graph)
    node = _stable_id("action", action_id)
    if node not in network:
        return []
    return sorted(network.nodes[source].get("entity_id") or source
                  for source, _, data in network.in_edges(node, data=True)
                  if data.get("relation") == CookGraphRelation.DEPENDS_ON.value)


def missing_prerequisites(graph: CookGraph | nx.MultiDiGraph, action_id: str,
                          completed_actions: Iterable[str], *, confirmed_checkpoints: Iterable[str] = (),
                          observed_checkpoints: Iterable[str] = (),
                          satisfied_conditions: Iterable[str] = ()) -> list[str]:
    built = action_assessment(graph, action_id, completed_actions,
                              confirmed_checkpoints=confirmed_checkpoints,
                              observed_checkpoints=observed_checkpoints,
                              satisfied_conditions=satisfied_conditions)
    return sorted(set(built.missing_prerequisites + built.required_checkpoints))


def action_assessment(graph: CookGraph | nx.MultiDiGraph, action_id: str,
                      completed_actions: Iterable[str] = (), *, confirmed_checkpoints: Iterable[str] = (),
                      observed_checkpoints: Iterable[str] = (),
                      satisfied_conditions: Iterable[str] = ()) -> TransitionAssessment:
    network = _network(graph)
    node_id = _stable_id("action", action_id)
    if node_id not in network or network.nodes[node_id].get("kind") != CookGraphNodeKind.ACTION.value:
        return TransitionAssessment(status=TransitionStatus.UNKNOWN, action_id=action_id,
                                    rationale="Action is absent from this graph")
    completed_nodes = {_stable_id("action", action) for action in completed_actions}
    confirmed = set(confirmed_checkpoints)
    observed = set(observed_checkpoints)
    conditions = {item.casefold() for item in satisfied_conditions}
    missing: set[str] = set()
    required_checkpoints: set[str] = set()
    unmet: set[str] = set()
    uncertain = False
    for source, _, _, data in network.in_edges(node_id, keys=True, data=True):
        relation = data["relation"]
        if relation == CookGraphRelation.DEPENDS_ON.value and source not in completed_nodes:
            missing.add(network.nodes[source].get("entity_id") or source)
            uncertain = uncertain or data.get("uncertain", False)
        elif (relation == CookGraphRelation.EXPECTS_STATE.value
              or (relation == CookGraphRelation.HAS_PRECONDITION.value
                  and network.nodes[source].get("kind") == CookGraphNodeKind.INGREDIENT_STATE.value)):
            state_data = network.nodes[source]
            state_id = state_data.get("entity_id") or source
            ingredient_id = state_data.get("metadata", {}).get("ingredient_id")
            ingredient_key = _stable_id("ingredient", ingredient_id) if ingredient_id else None
            ingredient = network.nodes.get(ingredient_key, {}) if ingredient_key else {}
            known_state_ids = {ingredient.get("metadata", {}).get("initial_state_id"),
                               ingredient.get("metadata", {}).get("current_state_id")}
            if state_id not in known_state_ids:
                producers = [producer for producer, _, _, edge in network.in_edges(source, keys=True, data=True)
                             if edge.get("relation") == CookGraphRelation.TRANSFORMS.value
                             and network.nodes[producer].get("kind") == CookGraphNodeKind.ACTION.value]
                if not any(producer in completed_nodes for producer in producers):
                    missing.update(network.nodes[producer].get("entity_id") or producer
                                   for producer in producers) if producers else missing.add(state_id)
        elif relation in {CookGraphRelation.HAS_PRECONDITION.value, CookGraphRelation.CONDITIONAL.value}:
            if network.nodes[source].get("kind") != CookGraphNodeKind.INGREDIENT_STATE.value:
                condition = (data.get("condition") or network.nodes[source].get("label", "")).strip()
                if condition.casefold() not in conditions:
                    unmet.add(condition)
                    uncertain = uncertain or data.get("uncertain", False)
    for source, _, _, data in network.in_edges(node_id, keys=True, data=True):
        if data["relation"] == CookGraphRelation.PERMITS_NEXT.value:
            checkpoint = network.nodes[source]
            checkpoint_id = checkpoint["id"]
            checkpoint_metadata = checkpoint.get("metadata", {})
            checkpoint_observable = checkpoint_metadata.get("observable", False)
            checkpoint_requires_user = (not checkpoint_observable
                                        or checkpoint_metadata.get("requires_user_confirmation", False))
            is_confirmed_by_user = checkpoint_id in confirmed
            is_observed = checkpoint_observable and checkpoint_id in observed
            is_satisfied = is_confirmed_by_user if checkpoint_requires_user else (is_confirmed_by_user or is_observed)
            if not is_satisfied:
                required_checkpoints.add(checkpoint_id)
                uncertain = uncertain or checkpoint_metadata.get("provenance") in {"inferred", "uncertain"}
    if missing or required_checkpoints:
        status = TransitionStatus.BLOCKED
    elif unmet or uncertain:
        status = TransitionStatus.UNKNOWN
    else:
        status = TransitionStatus.SUPPORTED
    rationale = ("All explicit prerequisites are complete" if status == TransitionStatus.SUPPORTED
                 else "One or more preconditions are uncertain" if status == TransitionStatus.UNKNOWN
                 else "Required actions or checkpoints are incomplete")
    return TransitionAssessment(status=status, action_id=action_id,
                               missing_prerequisites=sorted(missing), unmet_conditions=sorted(unmet),
                               required_checkpoints=sorted(required_checkpoints), rationale=rationale)


def available_actions(graph: CookGraph | nx.MultiDiGraph, completed_actions: Iterable[str], *,
                      confirmed_checkpoints: Iterable[str] = (),
                      observed_checkpoints: Iterable[str] = (),
                      satisfied_conditions: Iterable[str] = ()) -> list[str]:
    network = _network(graph)
    completed = set(completed_actions)
    return sorted(node_data.get("entity_id") for node_id, node_data in network.nodes(data=True)
                  if node_data.get("kind") == CookGraphNodeKind.ACTION.value and node_data.get("entity_id")
                  and node_data.get("entity_id") not in completed
                  and action_assessment(network, node_data["entity_id"], completed,
                                        confirmed_checkpoints=confirmed_checkpoints,
                                        observed_checkpoints=observed_checkpoints,
                                        satisfied_conditions=satisfied_conditions).status == TransitionStatus.SUPPORTED)


def get_execution_layers(graph: CookGraph | nx.MultiDiGraph) -> list[list[str]]:
    network = _network(graph)
    actions = [node for node, data in network.nodes(data=True) if data.get("kind") == CookGraphNodeKind.ACTION.value]
    dag = nx.DiGraph()
    dag.add_nodes_from(actions)
    for source, target, data in network.edges(data=True):
        if data.get("relation") == CookGraphRelation.DEPENDS_ON.value:
            dag.add_edge(source, target)
    if not nx.is_directed_acyclic_graph(dag):
        raise GraphValidationError("Action prerequisite graph contains a cycle")
    return [[network.nodes[node]["entity_id"] for node in sorted(layer)
             if network.nodes[node].get("entity_id")]
            for layer in nx.topological_generations(dag)]


def get_parallel_actions(graph: CookGraph | nx.MultiDiGraph, action_id: str | None = None) -> list[list[str]]:
    network = _network(graph)
    groups: dict[str, set[str]] = defaultdict(set)
    for source, target, _, data in network.edges(keys=True, data=True):
        if data.get("relation") == CookGraphRelation.PARALLEL_WITH.value:
            group = data.get("parallel_group_id") or data.get("metadata", {}).get("group_id")
            if group:
                for node in (source, target):
                    if node in network:
                        if network.nodes[node].get("kind") == CookGraphNodeKind.ACTION.value:
                            groups[group].add(network.nodes[node].get("entity_id") or node)
    return [sorted(items) for group, items in sorted(groups.items()) if action_id is None or action_id in items]


def expected_action_states(graph: CookGraph | nx.MultiDiGraph, action_id: str) -> dict[str, list[str]]:
    network = _network(graph)
    node = _stable_id("action", action_id)
    if node not in network:
        return {"input": [], "output": []}
    data = network.nodes[node].get("metadata", {})
    return {"input": list(data.get("input_state_ids", [])), "output": list(data.get("output_state_ids", []))}


def get_checkpoints(graph: CookGraph | nx.MultiDiGraph, action_id: str | None = None) -> list[dict]:
    network = _network(graph)
    checkpoints = []
    for _, data in network.nodes(data=True):
        if data.get("kind") == CookGraphNodeKind.CHECKPOINT.value and (action_id is None or data.get("entity_id") == action_id):
            checkpoints.append(data)
    return sorted(checkpoints, key=lambda item: (item.get("start_seconds") or -1, item["id"]))


def get_ingredient_state_history(graph: CookGraph | nx.MultiDiGraph, ingredient_id: str) -> list[str]:
    network = _network(graph)
    ingredient_node = _stable_id("ingredient", ingredient_id)
    states = [_stable_id("state", data["entity_id"]) for _, data in network.nodes(data=True)
              if data.get("kind") == CookGraphNodeKind.INGREDIENT_STATE.value
              and data.get("entity_id") and data.get("metadata", {}).get("ingredient_id") == ingredient_id]
    state_graph = nx.DiGraph()
    state_graph.add_nodes_from(states)
    for state_node in states:
        for action_node in network.successors(state_node):
            if network.nodes[action_node].get("kind") != CookGraphNodeKind.ACTION.value:
                continue
            for output_node in network.successors(action_node):
                if network.nodes[output_node].get("kind") == CookGraphNodeKind.INGREDIENT_STATE.value:
                    state_graph.add_edge(state_node, output_node)
    return [network.nodes[node]["entity_id"] for node in nx.lexicographical_topological_sort(state_graph, key=str)]


def get_relevant_evidence(graph: CookGraph | nx.MultiDiGraph, entity_id: str,
                          *, limit: int = 20) -> list[EvidenceReference]:
    if limit < 1:
        raise ValueError("limit must be positive")
    network = _network(graph)
    found: dict[str, EvidenceReference] = {}
    for _, data in network.nodes(data=True):
        if data.get("entity_id") == entity_id:
            for ref in data.get("evidence", []):
                found[ref["id"]] = EvidenceReference.model_validate(ref)
    entity_nodes = {node for node, data in network.nodes(data=True) if data.get("entity_id") == entity_id}
    for source, target, _, data in network.edges(keys=True, data=True):
        if source in entity_nodes or target in entity_nodes:
            for raw in data.get("evidence", []):
                found[raw["id"]] = EvidenceReference.model_validate(raw)
    return sorted(found.values(), key=lambda item: (item.start_seconds or -1, item.id))[:limit]


def check_transition(graph: CookGraph | nx.MultiDiGraph, action_id: str,
                     completed_actions: Iterable[str] = (), *,
                     confirmed_checkpoints: Iterable[str] = (),
                     observed_checkpoints: Iterable[str] = (),
                     satisfied_conditions: Iterable[str] = ()) -> TransitionAssessment:
    return action_assessment(graph, action_id, completed_actions,
                             confirmed_checkpoints=confirmed_checkpoints,
                             observed_checkpoints=observed_checkpoints,
                             satisfied_conditions=satisfied_conditions)


def get_valid_next_actions(graph: CookGraph | nx.MultiDiGraph, completed_actions: Iterable[str], *,
                           confirmed_checkpoints: Iterable[str] = (),
                           observed_checkpoints: Iterable[str] = (),
                           satisfied_conditions: Iterable[str] = ()) -> list[str]:
    """Return actions whose dependencies, conditions, and checkpoint gates are satisfied."""
    return available_actions(graph, completed_actions,
                             confirmed_checkpoints=confirmed_checkpoints,
                             observed_checkpoints=observed_checkpoints,
                             satisfied_conditions=satisfied_conditions)


def contextual_subgraph(graph: CookGraph | nx.MultiDiGraph, entity_ids: Iterable[str], *,
                        radius: int = 1, max_nodes: int = 100) -> CookGraph:
    if radius < 0 or max_nodes < 1:
        raise ValueError("radius must be nonnegative and max_nodes positive")
    network = _network(graph)
    requested = tuple(entity_ids)
    seeds = {_stable_id("action", item) for item in requested} | {_stable_id("ingredient", item) for item in requested}
    seeds |= {_stable_id("state", item) for item in requested} | set(requested)
    seeds &= set(network.nodes)
    if len(seeds) > max_nodes:
        raise ValueError("max_nodes must be at least the number of resolved seed entities")
    selected = set(seeds)
    frontier = set(seeds)
    for _ in range(radius):
        next_frontier = set()
        for node in sorted(frontier):
            next_frontier.update(network.predecessors(node))
            next_frontier.update(network.successors(node))
        frontier = next_frontier - selected
        selected |= frontier
    ordered_seeds = sorted(seeds)
    ordered_neighbors = sorted(selected - seeds)
    selected = set(ordered_seeds + ordered_neighbors[:max_nodes - len(ordered_seeds)])
    sub = network.subgraph(selected).copy()
    return serialize_networkx(sub)
