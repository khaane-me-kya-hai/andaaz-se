"""Deterministic TacitVerify regressions using local evidence only."""

from __future__ import annotations

import json

import pytest

from app.processing.graph import build_cookgraph
from app.processing.verification import (
    CheckpointReadinessStatus,
    KnowledgeGapClass,
    assess_cooksync_readiness,
    detect_contradictions,
    revalidate_draft,
    validate_quantities,
    verify_draft,
    verify_evidence,
)
from app.schemas import (
    EvidenceReference,
    EvidenceSourceKind,
    RecipeValidationStatus,
    SpeechEvent,
    VisualEvent,
)

from test_extraction import _inputs, _payload, _service


def _draft(tmp_path, payload=None):
    transcription, vision, alignment = _inputs()
    service, _ = _service(tmp_path, payload or _payload())
    return service.extract(transcription, vision, alignment).draft


def test_unknown_qualitative_quantities_remain_without_fabricated_amount(tmp_path):
    draft = _draft(tmp_path)
    result = verify_draft(draft)
    assert result.status == RecipeValidationStatus.VALIDATED
    assert all(item.quantity.amount is None for item in draft.ingredients)
    assert any(item.classification == KnowledgeGapClass.NONESSENTIAL for item in result.clarification_candidates)


def test_exact_quantity_without_direct_quote_is_unsupported(tmp_path):
    draft = _draft(tmp_path)
    from app.schemas import Quantity
    milk = draft.ingredients[1].model_copy(update={"quantity": Quantity(
        amount="250", unit="ml", qualifier="exact", source_text="250 ml")})
    altered = draft.model_copy(update={"ingredients": [draft.ingredients[0], milk]})
    issues, claims = validate_quantities(altered)
    assert any(issue.related_entity_ids == ["milk"] and "Numeric quantity" in issue.message for issue in issues)
    assert any(claim.entity_id == "milk" and claim.status.value == "unsupported" for claim in claims)


def test_gajar_halwa_qualitative_milk_quantity_does_not_become_250ml(tmp_path):
    draft = _draft(tmp_path)
    from app.schemas import Quantity
    milk = draft.ingredients[1].model_copy(update={"quantity": Quantity(
        amount="250", unit="ml", qualifier="exact", source_text="250 ml")})
    annotation = draft.claim_annotations[1].model_copy(update={"source_quote": "ek katori doodh"})
    altered = draft.model_copy(update={"ingredients": [draft.ingredients[0], milk],
                                      "claim_annotations": [draft.claim_annotations[0], annotation,
                                                            *draft.claim_annotations[2:]]})
    issues, _ = validate_quantities(altered)
    assert issues and "not directly supported" in issues[0].message
    assert "ek katori doodh" in annotation.source_quote


def test_ambiguous_roast_until_condition_stays_qualitative(tmp_path):
    draft = _draft(tmp_path)
    action = draft.actions[0].model_copy(update={"instruction": "Roast onion until done"})
    annotation = next(item for item in draft.claim_annotations if item.entity_id == "stir")
    changed_annotation = annotation.model_copy(update={"source_quote": "Roast onion until done"})
    altered = draft.model_copy(update={"actions": [action, draft.actions[1]],
                                      "claim_annotations": [changed_annotation, *[item for item in draft.claim_annotations if item.entity_id != "stir"]]})
    issues, _ = validate_quantities(altered)
    assert not issues
    result = verify_draft(altered)
    assert any(candidate.related_entity_ids == ["stir"] for candidate in result.clarification_candidates)


def test_numeric_temperature_or_duration_requires_source_quote(tmp_path):
    draft = _draft(tmp_path)
    action = draft.actions[0].model_copy(update={"instruction": "Stir onion at 100 C for 10 minutes"})
    altered = draft.model_copy(update={"actions": [action, draft.actions[1]]})
    issues, _ = validate_quantities(altered)
    assert any("temperature or duration" in issue.message for issue in issues)
    result = verify_draft(altered)
    assert result.status == RecipeValidationStatus.VALIDATED
    assert any(candidate.related_entity_ids == ["stir"] for candidate in result.clarification_candidates)


def test_validated_exact_quantity_quote_is_supported(tmp_path):
    draft = _draft(tmp_path)
    from app.schemas import Quantity
    milk_annotation = draft.claim_annotations[1].model_copy(update={"source_quote": "2 cups milk"})
    milk = draft.ingredients[1].model_copy(update={"quantity": Quantity(
        amount="2", unit="cups", qualifier="exact", source_text="2 cups milk")})
    altered = draft.model_copy(update={"ingredients": [draft.ingredients[0], milk],
                                      "claim_annotations": [draft.claim_annotations[0], milk_annotation,
                                                            *draft.claim_annotations[2:]]})
    issues, claims = validate_quantities(altered)
    assert not issues
    assert next(c for c in claims if c.entity_id == "milk").status.value == "supported"


def test_cross_video_evidence_rejects_recipe(tmp_path):
    draft = _draft(tmp_path)
    milk = draft.ingredients[1]
    bad_ref = milk.evidence[0].model_copy(update={"source_id": "other-video"})
    altered = draft.model_copy(update={"ingredients": [draft.ingredients[0], milk.model_copy(update={"evidence": [bad_ref]})]})
    result = verify_draft(altered)
    assert result.status == RecipeValidationStatus.REJECTED
    assert any("source video" in issue.message for issue in verify_evidence(altered))


def test_evidence_timestamp_past_duration_rejects(tmp_path):
    draft = _draft(tmp_path)
    result = verify_draft(draft, video_duration_seconds=2.0)
    assert result.status == RecipeValidationStatus.REJECTED
    assert any("exceeds video duration" in issue.message for issue in result.issues)


def test_same_overlap_unrelated_actions_are_not_contradictory(tmp_path):
    draft = _draft(tmp_path)
    speech = draft.original_speech_events[0].model_copy(update={"original_text": "Do not add milk yet"})
    visual = draft.visual_events[0].model_copy(update={"description": "Stir onion until brown"})
    altered = draft.model_copy(update={"original_speech_events": [speech], "visual_events": [visual]})
    issues, claims = detect_contradictions(altered)
    assert not issues
    assert not claims


def test_explicit_same_subject_negation_is_flagged_conservatively(tmp_path):
    draft = _draft(tmp_path)
    speech = draft.original_speech_events[0].model_copy(update={
        "original_text": "onion is not brown", "confidence": 0.9})
    visual = draft.visual_events[0].model_copy(update={
        "description": "onion brown", "confidence": 0.9})
    altered = draft.model_copy(update={"original_speech_events": [speech], "visual_events": [visual]})
    issues, claims = detect_contradictions(altered)
    assert issues and claims[0].status.value == "contradictory"


def test_graph_cycle_becomes_verification_issue(tmp_path):
    draft = _draft(tmp_path)
    first = draft.actions[0].model_copy(update={"depends_on_action_ids": [draft.actions[1].id]})
    second = draft.actions[1].model_copy(update={"depends_on_action_ids": [draft.actions[0].id]})
    altered = draft.model_copy(update={"actions": [first, second]})
    graph = build_cookgraph(altered)
    result = verify_draft(altered, graph)
    assert any("prerequisite_cycle" in issue.message for issue in result.issues)
    assert result.status == RecipeValidationStatus.NEEDS_CLARIFICATION


def test_cooksync_observable_checkpoint_requires_timestamped_visual_support(tmp_path):
    draft = _draft(tmp_path)
    readiness = assess_cooksync_readiness(draft)
    assert readiness[0].status == CheckpointReadinessStatus.CAMERA_OBSERVABLE
    assert readiness[0].has_usable_reference_segment
    # Removing visual evidence from the checkpoint prevents a confidence score from making it ready.
    cp = draft.checkpoints[0].model_copy(update={"evidence": [draft.checkpoints[0].evidence[0]]})
    altered = draft.model_copy(update={"checkpoints": [cp]})
    readiness = assess_cooksync_readiness(altered)[0]
    assert not readiness.ready
    assert verify_draft(altered).status == RecipeValidationStatus.VALIDATED


def test_unobservable_checkpoint_requires_confirmation(tmp_path):
    draft = _draft(tmp_path)
    cp = draft.checkpoints[0].model_copy(update={"observable": False, "requires_user_confirmation": True})
    altered = draft.model_copy(update={"checkpoints": [cp]})
    ready = assess_cooksync_readiness(altered)[0]
    assert ready.status == CheckpointReadinessStatus.USER_CONFIRMATION
    assert ready.ready and ready.requires_user_confirmation


def test_unobservable_checkpoint_without_confirmation_is_not_ready(tmp_path):
    draft = _draft(tmp_path)
    cp = draft.checkpoints[0].model_copy(update={"observable": False, "requires_user_confirmation": False})
    altered = draft.model_copy(update={"checkpoints": [cp]})
    ready = assess_cooksync_readiness(altered)[0]
    assert not ready.ready
    result = verify_draft(altered)
    assert any("unconfirmed_unobservable_checkpoint" in issue.message for issue in result.issues)
    assert result.status == RecipeValidationStatus.NEEDS_CLARIFICATION


def test_validation_id_is_stable_and_revalidation_does_not_mutate(tmp_path):
    draft = _draft(tmp_path)
    before = draft.model_dump(mode="json")
    first = verify_draft(draft)
    second = revalidate_draft(draft)
    assert first.validation_id == second.validation_id
    assert first.model_dump_json() == second.model_dump_json()
    assert draft.model_dump(mode="json") == before
    assert first.proposed_corrections == []


def test_output_is_json_serializable_and_cookgraph_reused(tmp_path):
    draft = _draft(tmp_path)
    graph = build_cookgraph(draft).graph
    output = verify_draft(draft, graph)
    serialized = json.loads(output.model_dump_json())
    assert serialized["graph_id"] == graph.id
    assert serialized["source_video_id"] == draft.source_video_id
