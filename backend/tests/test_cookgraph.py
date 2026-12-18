"""NetworkX CookGraph construction and deterministic CookSync queries."""

from __future__ import annotations

import pytest

from app.processing.graph import (
    TransitionStatus, action_assessment, action_prerequisites, available_actions,
    build_cookgraph, check_transition, contextual_subgraph, get_checkpoints,
    get_execution_layers, get_ingredient_state_history, get_parallel_actions,
    get_relevant_evidence, get_valid_next_actions, load_networkx, missing_prerequisites,
    serialize_networkx, validate_cookgraph,
)
from test_extraction import _inputs, _payload, _service


@pytest.fixture
def daft_recipe(tmp_path):
    trans, vision, alignment = _inputs()
    service, _ = _service(tmp_path, _payload())
    return service.extract(trans, vision, alignment).draft


def _carrot_fixture(draft):
    data = draft.model_dump(mode="python")
    data["id"] = "draft-gajar"
    data["name"] = "Gajar ka halwa"
    data["ingredients"] = [
        {"id": "carrot", "name": "carrot", "quantity": {"qualifier": "unknown"},
         "states": [{"id": "raw", "ingredient_id": "carrot", "label": "raw grated carrot",
                     "description": "Raw grated carrot", "evidence": draft.evidence[:1]},
                    {"id": "roasted", "ingredient_id": "carrot", "label": "roasted carrot",
                     "description": "Reduced visible moisture and softer appearance",
                     "evidence": draft.evidence[-1:]}], "initial_state_id": "raw", "evidence": draft.evidence[:1]},
        {"id": "milk", "name": "milk", "quantity": {"qualifier": "unknown"}, "states": [], "evidence": draft.evidence[:1]},
    ]
    data["actions"] = [
        {"id": "roast", "instruction": "Roast grated carrots", "ingredient_ids": ["carrot"],
         "input_state_ids": ["raw"], "output_state_ids": ["roasted"], "confidence": 0.9,
         "evidence": draft.actions[0].evidence},
        {"id": "add-milk", "instruction": "Add milk", "ingredient_ids": ["milk"],
         "depends_on_action_ids": ["roast"],
         "confidence": 0.9, "evidence": draft.actions[1].evidence},
    ]
    data["action_details"] = []
    data["checkpoints"] = [{"action_id": "roast", "description": "Carrots are softer and visibly drier",
                            "expected_start_state_id": "raw", "expected_result_state_id": "roasted",
                            "permitted_next_action_ids": ["add-milk"], "observable": True,
                            "requires_user_confirmation": False, "confidence": 0.85,
                            "evidence": draft.evidence[-1:], "source_quote": "Carrots are softer",
                            "provenance": "observed"}]
    data["claim_annotations"] = [
        {"entity_id": "carrot", "provenance": "narrated", "source_quote": "carrot", "evidence": draft.evidence[:1]},
        {"entity_id": "milk", "provenance": "narrated", "source_quote": "milk", "evidence": draft.evidence[:1]},
        {"entity_id": "roast", "provenance": "narrated", "source_quote": "Roast grated carrots", "evidence": draft.actions[0].evidence},
        {"entity_id": "add-milk", "provenance": "narrated", "source_quote": "Add milk", "evidence": draft.actions[1].evidence},
    ]
    return type(draft).model_validate(data)


def test_build_stable_graph_state_transitions_and_round_trip(daft_recipe):
    first = build_cookgraph(daft_recipe)
    second = build_cookgraph(daft_recipe)
    assert first.is_valid
    assert any(item.code == "state_ingredient_mismatch" and item.severity == "warning"
               for item in first.diagnostics)
    assert first.graph.model_dump(mode="json") == second.graph.model_dump(mode="json")
    restored = serialize_networkx(load_networkx(first.graph.model_dump(mode="json")))
    assert restored.model_dump(mode="json") == first.graph.model_dump(mode="json")
    assert restored.draft_recipe_id == daft_recipe.id
    assert restored.source_video_id == daft_recipe.source_video_id
    checkpoint = get_checkpoints(restored, "stir")[0]
    assert checkpoint["metadata"]["source_quote"]
    assert checkpoint["metadata"]["observable"] is True
    assert checkpoint["evidence"]
    assert get_relevant_evidence(restored, "stir")
    context = contextual_subgraph(restored, ["stir"], radius=1, max_nodes=20)
    assert context.nodes and context.draft_recipe_id == restored.draft_recipe_id


def test_roast_checkpoint_gates_milk_and_retains_state_flow(daft_recipe):
    draft = _carrot_fixture(daft_recipe)
    result = build_cookgraph(draft)
    assert result.is_valid, result.diagnostics
    graph = result.graph
    before = action_assessment(graph, "add-milk", completed_actions=[])
    assert before.status == TransitionStatus.BLOCKED
    assert before.missing_prerequisites == ["roast"]
    assert "roast" in missing_prerequisites(graph, "add-milk", [])
    assert "add-milk" not in available_actions(graph, [])
    checkpoint_id = get_checkpoints(graph, "roast")[0]["id"]
    after_roast = action_assessment(graph, "add-milk", completed_actions=["roast"])
    assert after_roast.status == TransitionStatus.BLOCKED
    assert get_valid_next_actions(graph, ["roast"]) == []
    assert get_valid_next_actions(graph, ["roast"], observed_checkpoints=[checkpoint_id]) == ["add-milk"]
    assert get_ingredient_state_history(graph, "carrot") == ["raw", "roasted"]
    assert get_execution_layers(graph) == [["roast"], ["add-milk"]]


def test_expected_ingredient_state_blocks_premature_action(daft_recipe):
    data = _carrot_fixture(daft_recipe).model_dump(mode="python")
    data["actions"][1]["depends_on_action_ids"] = []
    data["actions"][1]["input_state_ids"] = ["roasted"]
    graph = build_cookgraph(type(daft_recipe).model_validate(data)).graph
    assessment = check_transition(graph, "add-milk")
    assert assessment.status == TransitionStatus.BLOCKED
    assert assessment.missing_prerequisites == ["roast"]
    assert "roast" in available_actions(graph, [])
    assert "add-milk" not in available_actions(graph, [])
    checkpoint_id = get_checkpoints(graph, "roast")[0]["id"]
    assert check_transition(graph, "add-milk", ["roast"]).status == TransitionStatus.BLOCKED
    assert check_transition(graph, "add-milk", ["roast"], observed_checkpoints=[checkpoint_id]).status == TransitionStatus.SUPPORTED


def test_unknown_condition_is_unknown_and_unobservable_checkpoint_blocks(daft_recipe):
    draft = _carrot_fixture(daft_recipe)
    data = draft.model_dump(mode="python")
    data["actions"][1]["depends_on_action_ids"] = []
    data["checkpoints"][0]["observable"] = False
    data["checkpoints"][0]["requires_user_confirmation"] = True
    data["actions"][1]["condition"] = "smells ready"
    data["checkpoints"][0]["permitted_next_action_ids"] = []
    draft = type(draft).model_validate(data)
    graph = build_cookgraph(draft).graph
    unknown = action_assessment(graph, "add-milk", completed_actions=[])
    assert unknown.status == TransitionStatus.UNKNOWN
    assert unknown.unmet_conditions == ["smells ready"]
    assert any(edge.relation.value == "conditional" for edge in graph.edges)
    assert "add-milk" in available_actions(graph, [], satisfied_conditions=["smells ready"])
    assert check_transition(graph, "add-milk", satisfied_conditions=["smells ready"]).status == TransitionStatus.SUPPORTED
    # An unobservable checkpoint that permits an action requires an explicit confirmation.
    data["checkpoints"][0]["permitted_next_action_ids"] = ["add-milk"]
    gated_graph = build_cookgraph(type(draft).model_validate(data)).graph
    cp_id = get_checkpoints(gated_graph, "roast")[0]["id"]
    assert "add-milk" not in get_valid_next_actions(gated_graph, [], satisfied_conditions=["smells ready"])
    assert "add-milk" not in get_valid_next_actions(gated_graph, [], observed_checkpoints=[cp_id],
                                                     satisfied_conditions=["smells ready"])
    assert "add-milk" in get_valid_next_actions(gated_graph, [], confirmed_checkpoints=[cp_id],
                                                satisfied_conditions=["smells ready"])


def test_permitted_action_requires_checkpoint_confirmation(daft_recipe):
    graph = build_cookgraph(_carrot_fixture(daft_recipe)).graph
    assert get_valid_next_actions(graph, ["roast"]) == []
    checkpoint_id = get_checkpoints(graph, "roast")[0]["id"]
    assert get_valid_next_actions(graph, ["roast"], observed_checkpoints=[checkpoint_id]) == ["add-milk"]


def test_cycles_parallel_layers_and_repeated_actions(daft_recipe):
    base = _carrot_fixture(daft_recipe).model_dump(mode="python")
    base["actions"].append({"id": "stir-again", "instruction": "Stir again", "ingredient_ids": ["carrot"],
                            "depends_on_action_ids": ["add-milk"], "confidence": 0.8,
                            "evidence": base["actions"][0]["evidence"]})
    base["actions"][1]["depends_on_action_ids"] = ["roast"]
    draft = type(daft_recipe).model_validate(base)
    assert build_cookgraph(draft).is_valid
    base["actions"][0]["depends_on_action_ids"] = ["stir-again"]
    cyclic = build_cookgraph(type(daft_recipe).model_validate(base))
    assert not cyclic.is_valid
    assert any(item.code == "prerequisite_cycle" for item in cyclic.diagnostics)
    assert any(item.code == "prerequisite_cycle" for item in validate_cookgraph(cyclic.graph))
    with pytest.raises(ValueError, match="Invalid CookGraph"):
        load_networkx(cyclic.graph)
    base = _carrot_fixture(daft_recipe).model_dump(mode="python")
    base["actions"][0]["parallel_group_id"] = "parallel-1"
    base["actions"][1]["parallel_group_id"] = "parallel-1"
    base["actions"][1]["depends_on_action_ids"] = []
    parallel = build_cookgraph(type(daft_recipe).model_validate(base))
    assert any(set(group) == {"roast", "add-milk"} for group in get_parallel_actions(parallel.graph))
    assert get_execution_layers(parallel.graph) == [["roast", "add-milk"]]


def test_conflicting_state_owner_and_unknown_edges_are_diagnostics(daft_recipe):
    data = _carrot_fixture(daft_recipe).model_dump(mode="python")
    data["ingredients"][0]["states"][0]["ingredient_id"] = "milk"
    with pytest.raises(ValueError, match="each state must reference this ingredient ID"):
        type(daft_recipe).model_validate(data)
    built = build_cookgraph(_carrot_fixture(daft_recipe))
    graph = built.graph.model_copy(update={"edges": [built.graph.edges[0].model_copy(update={"target_node_id": "missing"})]})
    assert any(item.code == "unknown_node_reference" for item in validate_cookgraph(graph))


def test_bounded_context_and_graph_json_are_stable(daft_recipe):
    graph = build_cookgraph(_carrot_fixture(daft_recipe)).graph
    context = contextual_subgraph(graph, (item for item in ["add-milk"]), radius=2, max_nodes=6)
    assert len(context.nodes) <= 6
    assert any(node.entity_id == "add-milk" for node in context.nodes)
    json_a = graph.model_dump_json()
    json_b = serialize_networkx(load_networkx(json_a)).model_dump_json()
    assert json_a == json_b
    with pytest.raises(ValueError):
        contextual_subgraph(graph, ["add-milk"], max_nodes=0)
