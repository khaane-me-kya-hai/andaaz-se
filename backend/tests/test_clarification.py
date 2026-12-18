"""Expert clarification tests using a local Strands fake and no AWS calls."""

from __future__ import annotations

import json

import pytest

from app.processing.clarification import (
    ClarificationActorRole,
    ClarificationError,
    ClarificationService,
    CookingMeasurementCorrection,
    CorrectionConflictError,
    CorrectionReviewStatus,
    IngredientQuantityCorrection,
    ObservableCheckpointCorrection,
    StaleRevisionError,
    TrustedIdentityContext,
    UtensilCapacityCorrection,
    create_clarification_session,
    list_pending_questions,
    review_correction,
    skip_question,
    submit_expert_answer,
    unresolved_essential_gaps,
)
from app.processing.extraction.models import DraftRecipe
from app.processing.graph import build_cookgraph
from app.processing.verification import verify_draft
from app.processing.verification.models import KnowledgeGapClass, VerificationClarificationCandidate
from app.schemas import Quantity, QuantityQualifier, RecipeValidationStatus

from test_extraction import _inputs, _payload, _service


OWNER = TrustedIdentityContext(actor_id="family-owner-1", role=ClarificationActorRole.OWNER)
EXPERT = TrustedIdentityContext(actor_id="trusted-cook-7", role=ClarificationActorRole.EXPERT)
REVIEWER = TrustedIdentityContext(actor_id="reviewer-2", role=ClarificationActorRole.REVIEWER)


def _draft(tmp_path, *, unsupported_milk=True):
    transcription, vision, alignment = _inputs()
    service, _ = _service(tmp_path, _payload())
    draft = service.extract(transcription, vision, alignment).draft
    if unsupported_milk:
        milk = draft.ingredients[1].model_copy(update={
            "quantity": Quantity(amount="250", unit="ml", qualifier=QuantityQualifier.EXACT,
                                 source_text="250 ml")})
        draft = draft.model_copy(update={"ingredients": [draft.ingredients[0], milk]})
    return draft


def _session(tmp_path):
    draft = _draft(tmp_path)
    outcome = verify_draft(draft)
    assert outcome.status == RecipeValidationStatus.NEEDS_CLARIFICATION
    session = create_clarification_session(draft, outcome, build_cookgraph(draft), identity=OWNER)
    item = next(item for item in session.items if "milk" in item.question.request.related_entity_ids)
    assert item.question.classification == KnowledgeGapClass.ESSENTIAL
    return draft, outcome, session, item


def _answer(session, item, correction, *, text="I add 250 ml of milk."):
    return submit_expert_answer(session, item.question.request.id, text, identity=EXPERT,
                                expected_session_version=session.workflow_version,
                                structured_correction=correction)


def _approve(session, proposal_id):
    return review_correction(session, proposal_id, approve=True, identity=REVIEWER,
                             expected_session_version=session.workflow_version,
                             note="Confirmed with the original cook")


def test_targeted_questions_preserve_gaps_and_avoid_duplicate_unknown_gap(tmp_path):
    _, _, session, milk = _session(tmp_path)
    questions = list_pending_questions(session)
    assert len({question.request.id for question in questions}) == len(questions)
    assert sum("Exact onion quantity is unknown" in question.original_instruction for question in questions) == 0
    assert "milk" in milk.question.request.question
    assert "qualitative" in milk.question.request.question
    assert "Use 2 cups milk" in milk.question.request.question
    assert milk.question.timestamps_seconds == [1.0, 4.0]
    assert milk.question.request.evidence


def test_question_generation_does_not_repeat_quantity_already_stated_in_evidence(tmp_path):
    draft = _draft(tmp_path, unsupported_milk=False)
    session = create_clarification_session(draft, verify_draft(draft), identity=OWNER)
    assert not any("milk" in question.request.related_entity_ids
                   for question in list_pending_questions(session))


def test_essential_question_cannot_be_skipped_or_marked_resolved(tmp_path):
    _, _, session, item = _session(tmp_path)
    with pytest.raises(ClarificationError, match="cannot be skipped"):
        skip_question(session, item.question.request.id, identity=OWNER,
                      expected_session_version=session.workflow_version)
    assert item.question.candidate_id in unresolved_essential_gaps(session)


def test_nonessential_question_can_be_skipped(tmp_path):
    _, _, session, _ = _session(tmp_path)
    optional = next(item for item in session.items if item.question.classification != KnowledgeGapClass.ESSENTIAL)
    updated = skip_question(session, optional.question.request.id, identity=OWNER,
                             expected_session_version=session.workflow_version, reason="Family prefers no estimate")
    saved = next(item for item in updated.items if item.question.request.id == optional.question.request.id)
    assert saved.status.value == "skipped"
    assert saved.skip_reason == "Family prefers no estimate"
    assert optional.question.candidate_id not in unresolved_essential_gaps(updated)


def test_answer_is_verbatim_and_edit_history_is_preserved(tmp_path):
    _, _, session, item = _session(tmp_path)
    answer = _answer(session, item, None, text="Thoda sa, jitna zaroorat ho.")
    saved = next(value for value in answer.items if value.question.request.id == item.question.request.id)
    assert saved.answer_history[0].response.answer == "Thoda sa, jitna zaroorat ho."
    assert saved.answer_history[0].requires_structured_confirmation
    proposed = submit_expert_answer(answer, item.question.request.id, "A little in the small bowl.",
                                    identity=EXPERT, expected_session_version=answer.workflow_version,
                                    structured_correction=IngredientQuantityCorrection(
                                        target_id="milk", quantity=Quantity(
                                            qualifier=QuantityQualifier.APPROXIMATE,
                                            source_text="a little in the small bowl")))
    prior_proposal = next(value for value in proposed.items
                          if value.question.request.id == item.question.request.id).proposals[-1]
    edited = submit_expert_answer(proposed, item.question.request.id, "One small katori, approximately.",
                                  identity=EXPERT, expected_session_version=proposed.workflow_version,
                                  structured_correction=IngredientQuantityCorrection(
                                      target_id="milk", quantity=Quantity(
                                          qualifier=QuantityQualifier.APPROXIMATE,
                                          source_text="one small katori, approximately")))
    edited_item = next(value for value in edited.items if value.question.request.id == item.question.request.id)
    assert len(edited_item.answer_history) == 3
    assert edited_item.answer_history[0].response.answer == "Thoda sa, jitna zaroorat ho."
    assert edited_item.answer_history[1].response.answer == "A little in the small bowl."
    assert edited_item.answer_history[2].response.answer == "One small katori, approximately."
    assert next(value for value in edited_item.proposals if value.id == prior_proposal.id).status == CorrectionReviewStatus.SUPERSEDED
    assert edited_item.proposals[-1].answer_id == edited_item.answer_history[-1].answer_id


def test_human_exact_quantity_correction_approval_graph_rebuild_and_revalidation(tmp_path):
    original, initial_outcome, session, item = _session(tmp_path)
    original_snapshot = original.model_dump(mode="json")
    structured = IngredientQuantityCorrection(
        target_id="milk", quantity=Quantity(amount="250", unit="ml", qualifier=QuantityQualifier.EXACT,
                                             source_text="250 ml"))
    answered = _answer(session, item, structured)
    answered_item = next(value for value in answered.items if value.question.request.id == item.question.request.id)
    answer_id = answered_item.answer_history[-1].answer_id
    assert answered_item.answer_history[-1].response.answer == "I add 250 ml of milk."
    assert answered_item.answer_history[-1].human_evidence.source_kind.value == "human"
    assert answered_item.answer_history[-1].human_evidence.excerpt == "I add 250 ml of milk."
    with pytest.raises(ClarificationError, match="reviewer"):
        review_correction(answered, answered_item.proposals[-1].id, approve=True,
                          identity=EXPERT, expected_session_version=answered.workflow_version)
    with pytest.raises(ClarificationError, match="No approved corrections"):
        from app.processing.clarification import apply_approved_corrections
        apply_approved_corrections(answered, identity=OWNER,
                                   expected_session_version=answered.workflow_version,
                                   expected_revision_id=answered.current_revision_id)
    approved = _approve(answered, answered_item.proposals[-1].id)
    assert item.question.candidate_id in unresolved_essential_gaps(approved)
    revised = ClarificationService().apply_approved(
        approved, identity=OWNER, expected_session_version=approved.workflow_version,
        expected_revision_id=approved.current_revision_id)
    assert revised.current_draft.id != original.id
    assert revised.current_draft.revision_number == original.revision_number + 1
    assert revised.current_verification.status == RecipeValidationStatus.VALIDATED
    assert not unresolved_essential_gaps(revised)
    assert original.model_dump(mode="json") == original_snapshot
    assert session.current_draft.model_dump(mode="json") == original_snapshot
    assert revised.current_draft.ingredients[1].quantity.amount == 250
    annotation = next(value for value in revised.current_draft.claim_annotations if value.entity_id == "milk")
    assert annotation.provenance == "human_confirmed"
    assert annotation.human_answer_id == answer_id
    approved_item = next(value for value in revised.items if value.question.request.id == item.question.request.id)
    assert annotation.human_approval_id == approved_item.proposals[-1].approval_id
    human = [ref for ref in annotation.evidence if ref.source_kind.value == "human"]
    assert len(human) == 1 and human[0].excerpt == "I add 250 ml of milk."
    assert revised.current_graph.graph.draft_recipe_id == revised.current_draft.id
    assert revised.current_verification.graph_id == revised.current_graph.graph.id
    assert not any(issue.kind.value == "unsupported_quantity" and "milk" in issue.related_entity_ids
                   for issue in revised.current_verification.issues)
    assert initial_outcome.validation_id != revised.current_verification.validation_id
    assert len(revised.revisions) == 2
    assert revised.revisions[0].draft.id == original.id
    assert next(value for value in revised.items if value.question.request.id == item.question.request.id).answer_history
    json.dumps(revised.model_dump(mode="json"))


def test_qualitative_quantity_correction_does_not_invent_number(tmp_path):
    original, _, session, item = _session(tmp_path)
    answered = _answer(session, item, IngredientQuantityCorrection(
        target_id="milk", quantity=Quantity(qualifier=QuantityQualifier.APPROXIMATE,
                                            source_text="a small katori")),
                       text="A small katori of milk, no fixed measurement.")
    proposal = next(value for value in answered.items if value.question.request.id == item.question.request.id).proposals[-1]
    revised = _approve(answered, proposal.id)
    result = ClarificationService().apply_approved(
        revised, identity=OWNER, expected_session_version=revised.workflow_version,
        expected_revision_id=revised.current_revision_id)
    quantity = result.current_draft.ingredients[1].quantity
    assert quantity.amount is None and quantity.unit is None
    assert quantity.source_text == "a small katori"
    assert original.ingredients[1].quantity.amount == 250


def test_confirmed_utensil_capacity_is_typed_and_revision_bound(tmp_path):
    _, _, session, item = _session(tmp_path)
    answered = _answer(session, item, UtensilCapacityCorrection(
        target_id="milk", utensil_name="small katori",
        capacity=Quantity(amount="180", unit="ml", qualifier=QuantityQualifier.EXACT,
                         source_text="180 ml")), text="My small katori holds 180 ml.")
    proposal = next(value for value in answered.items if value.question.request.id == item.question.request.id).proposals[-1]
    reviewed = _approve(answered, proposal.id)
    revised = ClarificationService().apply_approved(
        reviewed, identity=OWNER, expected_session_version=reviewed.workflow_version,
        expected_revision_id=reviewed.current_revision_id)
    capacity = revised.current_draft.utensil_capacities[0]
    assert capacity.capacity.amount == 180
    assert capacity.answer_id == proposal.answer_id
    assert revised.current_verification.status == RecipeValidationStatus.NEEDS_CLARIFICATION
    assert any("utensil capacity" in issue.message for issue in revised.current_verification.issues) is False


def test_human_confirmed_observable_checkpoint_is_evidence_bound(tmp_path):
    draft = _draft(tmp_path, unsupported_milk=False)
    verified = verify_draft(draft)
    candidate = VerificationClarificationCandidate(
        id="checkpoint-gap", related_entity_ids=["stir"], original_instruction="Stir onion",
        evidence=draft.actions[0].evidence, reason="The completion cue needs confirmation",
        missing_information="Clarify the checkpoint", priority="high",
        classification=KnowledgeGapClass.ESSENTIAL)
    verified = verified.model_copy(update={"clarification_candidates":
                                           [*verified.clarification_candidates, candidate]})
    session = create_clarification_session(draft, verified, identity=OWNER)
    item = next(value for value in session.items if value.question.candidate_id == "checkpoint-gap")
    answered = submit_expert_answer(
        session, item.question.request.id, "Onion is brown before the milk is added.",
        identity=EXPERT, expected_session_version=session.workflow_version,
        structured_correction=ObservableCheckpointCorrection(
            target_id="stir", description="Onion is brown", observable=True,
            requires_user_confirmation=False, expected_result_state_id="brown-onion"))
    proposal = next(value for value in answered.items if value.question.request.id == item.question.request.id).proposals[-1]
    approved = _approve(answered, proposal.id)
    revised = ClarificationService().apply_approved(
        approved, identity=OWNER, expected_session_version=approved.workflow_version,
        expected_revision_id=approved.current_revision_id)
    checkpoint = revised.current_draft.checkpoints[0]
    assert checkpoint.description == "Onion is brown"
    assert checkpoint.provenance == "human_confirmed"
    assert checkpoint.human_answer_id == proposal.answer_id
    assert checkpoint.evidence[-1].source_kind.value == "human"
    assert checkpoint.evidence[-1].start_seconds is None
    assert revised.current_verification.status == RecipeValidationStatus.VALIDATED


def test_cooking_measurement_is_typed_and_requires_literal_answer_support(tmp_path):
    draft, _, original_session, _ = _session(tmp_path)
    candidate = VerificationClarificationCandidate(
        id="duration-gap", related_entity_ids=["stir"], original_instruction="Stir onion",
        evidence=draft.actions[0].evidence, reason="The duration was not spoken clearly",
        missing_information="Clarify duration if remembered", priority="normal",
        classification=KnowledgeGapClass.NONESSENTIAL)
    outcome = original_session.current_verification.model_copy(update={
        "clarification_candidates": [*original_session.current_verification.clarification_candidates, candidate]})
    session = create_clarification_session(draft, outcome, identity=OWNER)
    item = next(value for value in session.items if value.question.candidate_id == "duration-gap")
    answered = _answer(session, item, CookingMeasurementCorrection(
        target_id="stir", duration_seconds=600), text="Stir for 600 seconds.")
    proposal = next(value for value in answered.items if value.question.request.id == item.question.request.id).proposals[-1]
    approved = _approve(answered, proposal.id)
    revised = ClarificationService().apply_approved(
        approved, identity=OWNER, expected_session_version=approved.workflow_version,
        expected_revision_id=approved.current_revision_id)
    action = next(value for value in revised.current_draft.actions if value.id == "stir")
    assert action.duration_seconds == 600
    assert revised.current_verification.status == RecipeValidationStatus.NEEDS_CLARIFICATION
    assert draft.actions[0].duration_seconds is None


def test_stale_revision_and_workflow_version_are_rejected(tmp_path):
    _, _, session, item = _session(tmp_path)
    with pytest.raises(StaleRevisionError, match="workflow version"):
        submit_expert_answer(session, item.question.request.id, "I use 250 ml.", identity=EXPERT,
                             expected_session_version=session.workflow_version + 1,
                             structured_correction=IngredientQuantityCorrection(
                                 target_id="milk", quantity=Quantity(amount="250", unit="ml",
                                                                      qualifier="exact", source_text="250 ml")))
    answered = _answer(session, item, IngredientQuantityCorrection(
        target_id="milk", quantity=Quantity(amount="250", unit="ml", qualifier="exact", source_text="250 ml")))
    approved = _approve(answered, answered.items[-1].proposals[-1].id)
    with pytest.raises(StaleRevisionError, match="draft revision"):
        from app.processing.clarification import apply_approved_corrections
        apply_approved_corrections(approved, identity=OWNER,
                                   expected_session_version=approved.workflow_version,
                                   expected_revision_id="stale-revision")


def test_questions_from_superseded_revision_cannot_be_answered(tmp_path):
    _, _, session, milk_item = _session(tmp_path)
    old_optional = next(item for item in session.items
                        if item.question.classification != KnowledgeGapClass.ESSENTIAL)
    answered = _answer(session, milk_item, IngredientQuantityCorrection(
        target_id="milk", quantity=Quantity(amount="250", unit="ml", qualifier="exact", source_text="250 ml")))
    proposal = next(value for value in answered.items if value.question.request.id == milk_item.question.request.id).proposals[-1]
    approved = _approve(answered, proposal.id)
    revised = ClarificationService().apply_approved(
        approved, identity=OWNER, expected_session_version=approved.workflow_version,
        expected_revision_id=approved.current_revision_id)
    assert any(value.question.request.id == old_optional.question.request.id and
               value.status.value == "superseded" for value in revised.items)
    with pytest.raises(StaleRevisionError, match="older recipe revision"):
        submit_expert_answer(revised, old_optional.question.request.id, "More detail",
                             identity=EXPERT, expected_session_version=revised.workflow_version)


def test_unauthorized_and_unapproved_corrections_cannot_be_applied(tmp_path):
    _, _, session, item = _session(tmp_path)
    with pytest.raises(ClarificationError, match="authenticated expert"):
        submit_expert_answer(session, item.question.request.id, "I use 250 ml.", identity=OWNER,
                             expected_session_version=session.workflow_version)
    answered = _answer(session, item, IngredientQuantityCorrection(
        target_id="milk", quantity=Quantity(amount="250", unit="ml", qualifier="exact", source_text="250 ml")))
    with pytest.raises(ClarificationError, match="reviewer"):
        review_correction(answered, answered.items[-1].proposals[-1].id, approve=True,
                          identity=OWNER, expected_session_version=answered.workflow_version)


def test_conflicting_approved_corrections_are_rejected(tmp_path):
    _, outcome, session, item = _session(tmp_path)
    candidate = next(value for value in outcome.clarification_candidates if value.related_entity_ids == ["milk"])
    duplicate = candidate.model_copy(update={"id": candidate.id + "-second"})
    expanded = outcome.model_copy(update={"clarification_candidates": [*outcome.clarification_candidates, duplicate]})
    session = create_clarification_session(session.current_draft, expanded, identity=OWNER)
    milk_items = [value for value in session.items if "milk" in value.question.request.related_entity_ids]
    assert len(milk_items) == 2
    answered = _answer(session, milk_items[0], IngredientQuantityCorrection(
        target_id="milk", quantity=Quantity(amount="250", unit="ml", qualifier="exact", source_text="250 ml")))
    second_item = next(value for value in answered.items if value.question.request.id == milk_items[1].question.request.id)
    answered = submit_expert_answer(answered, second_item.question.request.id, "I use 300 ml of milk.",
                                    identity=EXPERT, expected_session_version=answered.workflow_version,
                                    structured_correction=IngredientQuantityCorrection(
                                        target_id="milk", quantity=Quantity(amount="300", unit="ml",
                                                                             qualifier="exact", source_text="300 ml")))
    approved = _approve(answered, next(p.id for item_value in answered.items for p in item_value.proposals
                                       if p.status == CorrectionReviewStatus.PROPOSED))
    next_proposal = next(p for item_value in approved.items for p in item_value.proposals
                         if p.status == CorrectionReviewStatus.PROPOSED)
    approved = _approve(approved, next_proposal.id)
    from app.processing.clarification import apply_approved_corrections
    with pytest.raises(CorrectionConflictError, match="Conflicting"):
        apply_approved_corrections(approved, identity=OWNER,
                                   expected_session_version=approved.workflow_version,
                                   expected_revision_id=approved.current_revision_id)
    proposal_to_reject = next(p for item_value in approved.items for p in item_value.proposals
                              if p.status == CorrectionReviewStatus.APPROVED)
    approved = review_correction(approved, proposal_to_reject.id, approve=False,
                                 identity=REVIEWER, expected_session_version=approved.workflow_version,
                                 note="Conflicting amount was not confirmed")
    applied = apply_approved_corrections(approved, identity=OWNER,
                                         expected_session_version=approved.workflow_version,
                                         expected_revision_id=approved.current_revision_id)
    assert applied.current_draft.ingredients[1].quantity.amount in {250, 300}


def test_unapproved_arbitrary_human_evidence_does_not_validate_quantity(tmp_path):
    draft = _draft(tmp_path)
    arbitrary = type(draft.evidence[0]).model_validate({**draft.evidence[0].model_dump(),
                                                        "id": "unapproved-human", "source_kind": "human",
                                                        "excerpt": "250 ml milk", "uri": "user-entered"})
    annotation = next(value for value in draft.claim_annotations if value.entity_id == "milk")
    annotation = annotation.model_copy(update={"evidence": [*annotation.evidence, arbitrary]})
    changed = draft.model_copy(update={"claim_annotations": [
        annotation if value.entity_id == "milk" else value for value in draft.claim_annotations],
        "evidence": [*draft.evidence, arbitrary]})
    result = verify_draft(changed)
    assert result.status == RecipeValidationStatus.REJECTED
    assert any("requires an approved human-confirmed" in issue.message for issue in result.issues)


def test_session_and_answer_json_roundtrip(tmp_path):
    _, _, session, item = _session(tmp_path)
    answered = _answer(session, item, None, text="Use roughly a small bowl.")
    serialized = answered.model_dump_json()
    from app.processing.clarification import ClarificationSession
    restored = ClarificationSession.model_validate_json(serialized)
    assert restored.model_dump_json() == serialized
    target = next(value for value in restored.items if value.question.request.id == item.question.request.id)
    assert target.answer_history[0].response.answer == "Use roughly a small bowl."
