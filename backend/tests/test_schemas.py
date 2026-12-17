from datetime import datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.schemas import (
    MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS,
    AlignedEvent,
    ClarificationRequest,
    ClarificationResponse,
    CookGraph,
    CookGraphEdge,
    CookGraphNode,
    CookGraphNodeKind,
    CookGraphRelation,
    CookingAction,
    EvidenceReference,
    EvidenceRetrievalResult,
    EvidenceSourceKind,
    EvidenceSufficiencyResult,
    GestureKind,
    Ingredient,
    IngredientState,
    ProcessingJob,
    ProcessingJobStatus,
    ProcessingStage,
    Quantity,
    QuantityQualifier,
    RecipeValidationStatus,
    SpeechEvent,
    ValidatedRecipe,
    ValidationIssue,
    ValidationIssueKind,
    ValidationSeverity,
    VisualEvent,
)


def speech_evidence() -> EvidenceReference:
    return EvidenceReference(
        id="evidence-1",
        source_kind=EvidenceSourceKind.SPEECH,
        source_id="video-1",
        start_seconds=4.2,
        end_seconds=5.0,
        excerpt="add about two spoons of oil",
    )


def test_speech_event_preserves_source_text_and_round_trips_json() -> None:
    event = SpeechEvent(
        id="event-speech-1",
        start_seconds=4.2,
        end_seconds=5.0,
        original_text="add about two spoons of oil",
        normalized_text="Add oil.",
        confidence=0.93,
        evidence=[speech_evidence()],
    )

    restored = SpeechEvent.model_validate_json(event.model_dump_json())
    assert restored.original_text == event.original_text
    assert restored.evidence[0].source_id == "video-1"
    assert restored.start_seconds == 4.2


def test_visual_gesture_and_aligned_multimodal_event() -> None:
    visual = VisualEvent(
        id="event-visual-1",
        start_seconds=4,
        end_seconds=6,
        description="Oil is poured into the pan",
        gesture=GestureKind.POUR,
        objects=["oil", "pan"],
        confidence=1,
    )
    aligned = AlignedEvent(
        id="event-aligned-1",
        start_seconds=4,
        end_seconds=5,
        speech_event_ids=["event-speech-1"],
        visual_event_ids=[visual.id],
        evidence=[speech_evidence()],
        confidence=0.8,
    )

    assert visual.gesture == GestureKind.POUR
    assert AlignedEvent.model_validate_json(aligned.model_dump_json()) == aligned
    with pytest.raises(ValidationError):
        AlignedEvent(id="empty", start_seconds=0, end_seconds=1, confidence=0.5)


def test_evidence_intervals_and_confidence_are_bounded() -> None:
    with pytest.raises(ValidationError):
        EvidenceReference(
            id="bad-range",
            source_kind="video",
            source_id="video-1",
            start_seconds=3,
            end_seconds=2,
        )
    with pytest.raises(ValidationError):
        VisualEvent(
            id="bad-confidence",
            start_seconds=0,
            end_seconds=1,
            description="visible action",
            confidence=1.1,
        )


def test_unknown_and_approximate_quantities_do_not_invent_measurements() -> None:
    unknown = Quantity(qualifier=QuantityQualifier.UNKNOWN)
    approximate = Quantity(
        amount=Decimal("2"),
        unit="spoons",
        qualifier=QuantityQualifier.APPROXIMATE,
        source_text="about two spoons",
    )
    qualitative = Quantity(
        qualifier=QuantityQualifier.APPROXIMATE,
        source_text="a splash",
    )

    assert unknown.amount is None
    assert approximate.amount == Decimal("2")
    assert qualitative.amount is None
    with pytest.raises(ValidationError):
        Quantity(amount=1, qualifier=QuantityQualifier.UNKNOWN)
    with pytest.raises(ValidationError):
        Quantity(qualifier=QuantityQualifier.APPROXIMATE)


def test_retrieval_contract_caps_additional_attempts_at_two() -> None:
    assert MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS == 2
    retrieval = EvidenceRetrievalResult(
        id="retrieval-1",
        attempt_number=1,
        query="inspect the pan around the pour",
        evidence=[speech_evidence()],
        resolved_ambiguity=False,
    )
    result = EvidenceSufficiencyResult(
        id="sufficiency-1",
        sufficient=False,
        rationale="The quantity remains unclear",
        confidence=0.65,
        additional_attempts_used=1,
        retrieval_results=[retrieval],
    )
    assert EvidenceSufficiencyResult.model_validate_json(result.model_dump_json()) == result
    with pytest.raises(ValidationError):
        EvidenceSufficiencyResult(
            id="too-many",
            sufficient=False,
            rationale="invalid attempt count",
            confidence=0.5,
            additional_attempts_used=3,
        )


def test_ingredients_actions_and_graph_support_states_conditions_and_parallelism() -> None:
    raw = IngredientState(id="state-raw", ingredient_id="onion", label="whole")
    chopped = IngredientState(
        id="state-chopped",
        ingredient_id="onion",
        label="chopped",
        observed_at_seconds=9.5,
        evidence=[speech_evidence()],
    )
    ingredient = Ingredient(
        id="onion",
        name="onion",
        quantity=Quantity(qualifier=QuantityQualifier.UNKNOWN),
        states=[raw, chopped],
        initial_state_id=raw.id,
        current_state_id=chopped.id,
    )
    chop = CookingAction(
        id="action-chop",
        instruction="Chop the onion",
        start_seconds=8,
        end_seconds=12,
        ingredient_ids=[ingredient.id],
        input_state_ids=[raw.id],
        output_state_ids=[chopped.id],
        confidence=0.9,
        evidence=[speech_evidence()],
    )
    conditional_action = CookingAction(
        id="action-heat",
        instruction="Heat the pan if needed",
        condition="if the pan is not already hot",
        parallel_group_id="group-prep",
        confidence=0.7,
        evidence=[speech_evidence()],
    )
    nodes = [
        CookGraphNode(id="node-chop", kind=CookGraphNodeKind.ACTION, label="Chop", entity_id=chop.id),
        CookGraphNode(id="node-heat", kind=CookGraphNodeKind.ACTION, label="Heat", entity_id=conditional_action.id),
    ]
    graph = CookGraph(
        id="graph-1",
        nodes=nodes,
        edges=[
            CookGraphEdge(
                id="edge-condition",
                source_node_id="node-chop",
                target_node_id="node-heat",
                relation=CookGraphRelation.CONDITIONAL,
                condition="if preparation is complete",
            ),
            CookGraphEdge(
                id="edge-parallel",
                source_node_id="node-chop",
                target_node_id="node-heat",
                relation=CookGraphRelation.PARALLEL_WITH,
                parallel_group_id="group-prep",
            ),
        ],
    )
    recipe = ValidatedRecipe(
        id="recipe-1",
        name="Onion preparation",
        source_video_id="video-1",
        ingredients=[ingredient],
        actions=[chop, conditional_action],
        graph=graph,
        evidence=[speech_evidence()],
        status=RecipeValidationStatus.NEEDS_CLARIFICATION,
    )

    round_trip = ValidatedRecipe.model_validate_json(recipe.model_dump_json())
    assert round_trip.ingredients[0].states[1].id == "state-chopped"
    assert round_trip.actions[1].condition is not None
    assert round_trip.actions[1].parallel_group_id == "group-prep"
    assert round_trip.graph.edges[1].relation == CookGraphRelation.PARALLEL_WITH


def test_graph_rejects_dangling_edges_and_missing_relation_metadata() -> None:
    node = CookGraphNode(id="node-1", kind="action", label="Stir")
    with pytest.raises(ValidationError):
        CookGraph(
            id="graph-dangling",
            nodes=[node],
            edges=[
                CookGraphEdge(
                    id="edge-1",
                    source_node_id="node-1",
                    target_node_id="missing-node",
                    relation="depends_on",
                )
            ],
        )
    with pytest.raises(ValidationError):
        CookGraphEdge(
            id="edge-conditional",
            source_node_id="a",
            target_node_id="b",
            relation=CookGraphRelation.CONDITIONAL,
        )


def test_validation_and_human_clarification_contracts_retain_evidence() -> None:
    issue = ValidationIssue(
        id="issue-1",
        kind=ValidationIssueKind.UNSUPPORTED_QUANTITY,
        severity=ValidationSeverity.WARNING,
        message="The amount is approximate in the source",
        related_entity_ids=["onion"],
        evidence=[speech_evidence()],
        requires_human_clarification=True,
    )
    request = ClarificationRequest(
        id="clarification-1",
        question="How much onion did you use?",
        related_entity_ids=issue.related_entity_ids,
        evidence=issue.evidence,
    )
    response = ClarificationResponse(
        id="response-1",
        request_id=request.id,
        answer="I used one medium onion",
        evidence=[
            EvidenceReference(
                id="human-evidence-1",
                source_kind=EvidenceSourceKind.HUMAN,
                source_id=request.id,
                excerpt="I used one medium onion",
            )
        ],
    )

    assert ValidationIssue.model_validate_json(issue.model_dump_json()) == issue
    assert response.evidence[0].source_kind == EvidenceSourceKind.HUMAN
    assert response.request_id == request.id


def test_processing_job_status_serializes_timestamps_as_json() -> None:
    now = datetime.now(timezone.utc)
    job = ProcessingJob(
        id="job-1",
        source_video_id="video-1",
        status=ProcessingJobStatus.COMPLETED,
        stage=ProcessingStage.COMPLETED,
        progress_percent=100,
        created_at=now,
        updated_at=now,
    )

    restored = ProcessingJob.model_validate_json(job.model_dump_json())
    assert restored.status == ProcessingJobStatus.COMPLETED
    assert restored.stage == ProcessingStage.COMPLETED
    assert restored.updated_at == now
    with pytest.raises(ValidationError):
        ProcessingJob(
            id="job-invalid",
            source_video_id="video-1",
            status=ProcessingJobStatus.COMPLETED,
            stage=ProcessingStage.COMPLETED,
            progress_percent=80,
            created_at=now,
            updated_at=now,
        )
