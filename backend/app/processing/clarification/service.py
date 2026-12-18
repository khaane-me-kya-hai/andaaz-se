"""Local deterministic expert clarification and recipe revision workflow."""

from __future__ import annotations

import hashlib
import json
import re

from app.processing.extraction.models import ClaimAnnotation, DraftRecipe
from app.processing.graph import CookGraphBuildResult, build_cookgraph
from app.processing.verification import VerificationOutcome, revalidate_draft
from app.processing.verification.models import KnowledgeGapClass, ProposedCorrection, VerificationClarificationCandidate
from app.schemas import (ClarificationRequest, ClarificationResponse, ClarificationStatus,
                         ConfirmedUtensilCapacity, EvidenceReference, EvidenceSourceKind)

from .models import (
    ClarificationActorRole, ClarificationItem, ClarificationQuestion, ClarificationSession,
    ClarificationSessionStatus, ClarificationTargetKind, CookingActionCorrection,
    CookingMeasurementCorrection, CompletionConditionCorrection, CorrectionProposal,
    CorrectionReviewStatus, ExpertAnswerRevision, IngredientIdentityCorrection,
    IngredientQuantityCorrection, IngredientStateCorrection, ObservableCheckpointCorrection,
    ProceduralDependencyCorrection, RecipeRevision, StructuredCorrection,
    TrustedIdentityContext, UtensilCapacityCorrection,
)


class ClarificationError(ValueError):
    """Invalid state transition or correction input."""


class StaleRevisionError(ClarificationError):
    """Caller attempted to update a superseded recipe or workflow revision."""


class CorrectionConflictError(ClarificationError):
    """Approved corrections conflict for the same recipe target."""


def _stable_id(kind: str, *parts: object) -> str:
    payload = json.dumps([kind, *parts], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return f"{kind}-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _normalized(value: str) -> str:
    return " ".join(re.findall(r"[\w]+", value.casefold()))


def _target(draft: DraftRecipe, candidate: VerificationClarificationCandidate) -> tuple[ClarificationTargetKind, str | None]:
    ids = set(candidate.related_entity_ids)
    ingredients = {item.id for item in draft.ingredients}
    states = {state.id for ingredient in draft.ingredients for state in ingredient.states}
    actions = {action.id for action in draft.actions}
    if ids & ingredients:
        return ClarificationTargetKind.INGREDIENT, sorted(ids & ingredients)[0]
    if ids & states:
        return ClarificationTargetKind.STATE, sorted(ids & states)[0]
    if ids & actions:
        return ClarificationTargetKind.ACTION, sorted(ids & actions)[0]
    return ClarificationTargetKind.UNKNOWN, next(iter(candidate.related_entity_ids), None)


def _question_text(candidate: VerificationClarificationCandidate, kind: ClarificationTargetKind,
                   label: str) -> str:
    if kind == ClarificationTargetKind.INGREDIENT:
        if "quantity" in candidate.missing_information.casefold() or "quantity" in candidate.reason.casefold():
            return (f"How do you usually measure {label}? An approximate or qualitative description is fine, "
                    "such as a small handful or the bowl you use. Please share an exact amount only if you know it.")
        return f"Is {label} the ingredient intended here? If so, how would you describe it in your own words?"
    if kind in {ClarificationTargetKind.ACTION, ClarificationTargetKind.STATE}:
        return (f"Could you clarify what ‘{candidate.original_instruction}’ means while cooking? "
                "A practical description is enough. Give a time or temperature only if you remember it.")
    return (f"Could you clarify ‘{candidate.original_instruction}’? {candidate.missing_information}. "
            "A qualitative answer is welcome when an exact measurement is unknown.")


def _quantity_already_supported(draft: DraftRecipe, ingredient_id: str) -> bool:
    ingredient = next(value for value in draft.ingredients if value.id == ingredient_id)
    if ingredient.quantity.amount is not None:
        return False
    annotation = next((value for value in draft.claim_annotations if value.entity_id == ingredient_id), None)
    refs = annotation.evidence if annotation else ingredient.evidence
    name = ingredient.name.casefold()
    qualitative = re.compile(
        r"\b(?:some|little|few|pinch|handful|small bowl|as needed|to taste|about|roughly|"
        r"thoda|thodi|thode|thoda sa|andaaz se|ek katori|थोड़ा|थोड़ी|जितना|स्वादानुसार)\b", re.I)
    for ref in refs:
        event_text = ref.excerpt or " ".join(
            event.original_text for event in draft.original_speech_events + draft.original_word_events
            if any(event_ref.id == ref.id for event_ref in event.evidence))
        if ref.source_kind == EvidenceSourceKind.SPEECH and name in event_text.casefold():
            if re.search(r"\d", event_text) or qualitative.search(event_text):
                return True
    return False


def generate_targeted_questions(draft: DraftRecipe, verification: VerificationOutcome) -> list[ClarificationQuestion]:
    """Create stable, evidence-linked and deduplicated questions from verifier gaps."""
    if verification.draft_recipe_id != draft.id or verification.source_video_id != draft.source_video_id:
        raise ClarificationError("Verification outcome does not belong to this draft")
    output: dict[str, ClarificationQuestion] = {}
    revision_id = _revision_id(draft)
    ingredient_targets: set[str] = set()
    generic_candidates = []
    for candidate in verification.clarification_candidates:
        kind, target_id = _target(draft, candidate)
        if kind == ClarificationTargetKind.UNKNOWN:
            generic_candidates.append(candidate)
            continue
        label = candidate.original_instruction
        if target_id and kind == ClarificationTargetKind.INGREDIENT:
            label = next(item.name for item in draft.ingredients if item.id == target_id)
            ingredient_targets.add(_normalized(label))
            ingredient = next(item for item in draft.ingredients if item.id == target_id)
            if ingredient.quantity.qualifier.value == "unknown" and _quantity_already_supported(draft, target_id):
                continue
        if kind == ClarificationTargetKind.INGREDIENT and "not directly supported" in candidate.reason.casefold():
            ingredient = next(item for item in draft.ingredients if item.id == target_id)
            current = ingredient.quantity
            amount = f"{current.amount} {current.unit or ''}".strip() if current.amount is not None else current.source_text or ""
            excerpts = [ref.excerpt for ref in candidate.evidence if ref.excerpt and ref.source_kind == EvidenceSourceKind.SPEECH]
            source_note = f" The cited recording includes “{excerpts[0][:180]}”." if excerpts else ""
            question_text = (f"The current recipe lists {amount} for {label}, but its source wording and this value need review.{source_note} "
                             "What should the recipe record? An approximate or qualitative phrase is fine, and there is no need to guess an exact amount.")
        else:
            question_text = _question_text(candidate, kind, label)
        question_id = _stable_id("clarification-question", draft.source_video_id, revision_id,
                                 candidate.id, target_id, candidate.classification.value)
        request = ClarificationRequest(
            id=question_id,
            question=question_text,
            context=f"{candidate.reason}. {candidate.missing_information}",
            related_entity_ids=candidate.related_entity_ids,
            evidence=candidate.evidence,
            status=ClarificationStatus.PENDING)
        timestamps = sorted({value for ref in candidate.evidence
                             for value in (ref.start_seconds, ref.end_seconds)
                             if value is not None and ref.source_kind != EvidenceSourceKind.HUMAN})
        output[question_id] = ClarificationQuestion(
            request=request, draft_revision_id=revision_id, candidate_id=candidate.id, classification=candidate.classification,
            target_kind=kind, original_instruction=candidate.original_instruction,
            missing_information=candidate.missing_information, reason=candidate.reason,
            timestamps_seconds=timestamps)
    for candidate in generic_candidates:
        text = _normalized(candidate.original_instruction)
        if any(name and name in text and any(term in text for term in ("quantity", "amount", "unknown", "unclear"))
               for name in ingredient_targets):
            continue
        question_id = _stable_id("clarification-question", draft.source_video_id, revision_id,
                                 candidate.id, None, candidate.classification.value)
        request = ClarificationRequest(
            id=question_id,
            question=_question_text(candidate, ClarificationTargetKind.UNKNOWN, candidate.original_instruction),
            context=f"{candidate.reason}. {candidate.missing_information}",
            related_entity_ids=candidate.related_entity_ids, evidence=candidate.evidence,
            status=ClarificationStatus.PENDING)
        timestamps = sorted({value for ref in candidate.evidence
                             for value in (ref.start_seconds, ref.end_seconds)
                             if value is not None and ref.source_kind != EvidenceSourceKind.HUMAN})
        output[question_id] = ClarificationQuestion(
            request=request, draft_revision_id=revision_id, candidate_id=candidate.id, classification=candidate.classification,
            target_kind=ClarificationTargetKind.UNKNOWN, original_instruction=candidate.original_instruction,
            missing_information=candidate.missing_information, reason=candidate.reason,
            timestamps_seconds=timestamps)
    return [output[key] for key in sorted(output)]


def _revision_id(draft: DraftRecipe) -> str:
    return draft.revision_id or _stable_id("revision", draft.id, draft.model_dump(mode="json"))


def _session_status(items: list[ClarificationItem], verification: VerificationOutcome,
                    *, just_revalidated: bool = False) -> ClarificationSessionStatus:
    if just_revalidated:
        return (ClarificationSessionStatus.REVALIDATED if verification.status.value == "validated"
                else ClarificationSessionStatus.NEEDS_CLARIFICATION)
    if any(p.status == CorrectionReviewStatus.APPROVED for item in items for p in item.proposals):
        return ClarificationSessionStatus.READY_TO_APPLY
    if any(item.answer_history for item in items):
        return ClarificationSessionStatus.ANSWERED_UNREVIEWED
    return ClarificationSessionStatus.PENDING


def create_clarification_session(draft: DraftRecipe, verification: VerificationOutcome,
                                 graph: CookGraphBuildResult | None = None, *,
                                 identity: TrustedIdentityContext) -> ClarificationSession:
    """Create a session using trusted owner/expert identity from the caller."""
    if identity.role not in {ClarificationActorRole.OWNER, ClarificationActorRole.EXPERT}:
        raise ClarificationError("Only an authorized owner or expert can open clarification")
    if verification.draft_recipe_id != draft.id or verification.source_video_id != draft.source_video_id:
        raise ClarificationError("Verification outcome does not belong to this draft")
    built = graph or build_cookgraph(draft)
    if built.draft_recipe_id != draft.id or built.source_video_id != draft.source_video_id:
        raise ClarificationError("CookGraph does not belong to this draft")
    revision_id = _revision_id(draft)
    items = [ClarificationItem(question=question) for question in generate_targeted_questions(draft, verification)]
    revision = RecipeRevision(revision_id=revision_id, revision_number=draft.revision_number,
                              source_draft_id=draft.source_draft_id or draft.id,
                              draft=draft, graph=built, verification=verification)
    return ClarificationSession(
        id=_stable_id("clarification-session", draft.id, verification.validation_id),
        recipe_id=draft.source_draft_id or draft.id, source_video_id=draft.source_video_id,
        status=_session_status(items, verification), workflow_version=1,
        current_revision_id=revision_id, current_draft=draft, current_graph=built,
        current_verification=verification, items=items, revisions=[revision])


def list_pending_questions(session: ClarificationSession) -> list[ClarificationQuestion]:
    return session.pending_questions()


def _check_session_version(session: ClarificationSession, expected: int) -> None:
    if session.workflow_version != expected:
        raise StaleRevisionError(f"Stale clarification workflow version {expected}, current version is {session.workflow_version}")


def _human_evidence(source_video_id: str, workflow_version: int, question_id: str,
                    answer_id: str, target_id: str, answer: str, *,
                    approval_id: str | None = None, revision_id: str | None = None) -> EvidenceReference:
    approval = approval_id or "unapproved"
    revision = revision_id or f"workflow-{workflow_version + 1}"
    uri = f"human-answer://{answer_id}/{question_id}/{approval}/{revision}/{target_id}"
    return EvidenceReference(id=_stable_id("human-evidence", answer_id, target_id, approval, revision),
                             source_kind=EvidenceSourceKind.HUMAN, source_id=source_video_id,
                             uri=uri, excerpt=answer)


def _validate_target(question: ClarificationQuestion, correction: StructuredCorrection) -> None:
    allowed = set(question.request.related_entity_ids)
    if allowed and correction.target_id not in allowed:
        raise ClarificationError("Correction target must be one of the question's related entities")
    if question.target_kind == ClarificationTargetKind.INGREDIENT and isinstance(
        correction, (IngredientIdentityCorrection, IngredientQuantityCorrection, UtensilCapacityCorrection)):
        return
    if question.target_kind == ClarificationTargetKind.ACTION and isinstance(
        correction, (CookingActionCorrection, CompletionConditionCorrection, ObservableCheckpointCorrection,
                     ProceduralDependencyCorrection, CookingMeasurementCorrection)):
        return
    if question.target_kind == ClarificationTargetKind.STATE and isinstance(correction, IngredientStateCorrection):
        return
    raise ClarificationError("Structured correction type does not match the question target")


def submit_expert_answer(session: ClarificationSession, question_id: str, original_answer: str, *,
                         identity: TrustedIdentityContext, expected_session_version: int,
                         structured_correction: StructuredCorrection | None = None) -> ClarificationSession:
    """Record answer verbatim. Edits append history until a correction is approved."""
    _check_session_version(session, expected_session_version)
    if identity.role != ClarificationActorRole.EXPERT:
        raise ClarificationError("An authenticated expert identity is required to submit an answer")
    if not original_answer.strip():
        raise ClarificationError("Expert answer must not be empty")
    index = next((i for i, item in enumerate(session.items) if item.question.request.id == question_id), None)
    if index is None:
        raise ClarificationError("Unknown clarification question")
    item = session.items[index]
    if item.question.draft_revision_id != session.current_revision_id:
        raise StaleRevisionError("Clarification question belongs to an older recipe revision")
    if item.status == ClarificationStatus.SKIPPED:
        raise ClarificationError("Skipped question must be reopened before it can be answered")
    if any(p.status in {CorrectionReviewStatus.APPROVED, CorrectionReviewStatus.APPLIED} for p in item.proposals):
        raise ClarificationError("Approved corrections cannot be edited")
    if structured_correction is not None:
        _validate_target(item.question, structured_correction)
    answer_number = len(item.answer_history) + 1
    target_id = (structured_correction.target_id if structured_correction else
                 item.question.request.related_entity_ids[0] if item.question.request.related_entity_ids else "unresolved")
    answer_id = _stable_id("expert-answer", session.id, question_id, answer_number,
                           identity.actor_id, original_answer,
                           structured_correction.model_dump(mode="json") if structured_correction else None)
    answer_ref = _human_evidence(session.source_video_id, session.workflow_version,
                                 question_id, answer_id, target_id, original_answer)
    response = ClarificationResponse(id=answer_id, request_id=question_id,
                                     answer=original_answer,
                                     evidence=[*item.question.request.evidence, answer_ref])
    record = ExpertAnswerRevision(answer_id=answer_id, response=response, revision_number=answer_number,
                                  responder_id=identity.actor_id,
                                  structured_correction=structured_correction, human_evidence=answer_ref,
                                  requires_structured_confirmation=structured_correction is None)
    proposals = [p.model_copy(update={"status": CorrectionReviewStatus.SUPERSEDED})
                 if p.status == CorrectionReviewStatus.PROPOSED else p for p in item.proposals]
    if structured_correction is not None:
        summary = ProposedCorrection(
            related_entity_ids=item.question.request.related_entity_ids,
            current_value=item.question.original_instruction,
            proposed_value=json.dumps(structured_correction.model_dump(mode="json"), ensure_ascii=False, sort_keys=True),
            reason=item.question.reason, evidence=[*item.question.request.evidence, answer_ref])
        proposal_id = _stable_id("correction-proposal", session.id, question_id, answer_id,
                                 structured_correction.model_dump(mode="json"))
        proposals.append(CorrectionProposal(id=proposal_id, question_id=question_id,
                                             candidate_id=item.question.candidate_id, answer_id=answer_id,
                                             target_id=target_id, summary=summary,
                                             structured_correction=structured_correction,
                                             human_evidence=answer_ref))
    question = item.question.model_copy(update={
        "request": item.question.request.model_copy(update={"status": ClarificationStatus.ANSWERED})})
    updated = item.model_copy(update={"question": question, "status": ClarificationStatus.ANSWERED,
                                      "answer_history": [*item.answer_history, record],
                                      "proposals": proposals, "skipped_by": None, "skip_reason": None})
    items = list(session.items)
    items[index] = updated
    return session.model_copy(update={"items": items, "workflow_version": session.workflow_version + 1,
                                      "status": _session_status(items, session.current_verification)})


def skip_question(session: ClarificationSession, question_id: str, *, identity: TrustedIdentityContext,
                  expected_session_version: int, reason: str = "Skipped by expert") -> ClarificationSession:
    _check_session_version(session, expected_session_version)
    if identity.role not in {ClarificationActorRole.EXPERT, ClarificationActorRole.OWNER}:
        raise ClarificationError("Authorized expert identity is required")
    index = next((i for i, item in enumerate(session.items) if item.question.request.id == question_id), None)
    if index is None:
        raise ClarificationError("Unknown clarification question")
    item = session.items[index]
    if item.question.draft_revision_id != session.current_revision_id:
        raise StaleRevisionError("Clarification question belongs to an older recipe revision")
    if item.question.classification == KnowledgeGapClass.ESSENTIAL:
        raise ClarificationError("Essential clarification cannot be skipped")
    if any(p.status in {CorrectionReviewStatus.APPROVED, CorrectionReviewStatus.APPLIED} for p in item.proposals):
        raise ClarificationError("Question with an approved correction cannot be skipped")
    items = list(session.items)
    question = item.question.model_copy(update={
        "request": item.question.request.model_copy(update={"status": ClarificationStatus.SKIPPED})})
    items[index] = item.model_copy(update={"question": question, "status": ClarificationStatus.SKIPPED,
                                           "skipped_by": identity.actor_id, "skip_reason": reason})
    return session.model_copy(update={"items": items, "workflow_version": session.workflow_version + 1,
                                      "status": _session_status(items, session.current_verification)})


def review_correction(session: ClarificationSession, correction_id: str, *, approve: bool,
                      identity: TrustedIdentityContext, expected_session_version: int,
                      note: str | None = None) -> ClarificationSession:
    _check_session_version(session, expected_session_version)
    if identity.role != ClarificationActorRole.REVIEWER:
        raise ClarificationError("Correction approval requires a reviewer identity")
    for item_index, item in enumerate(session.items):
        for proposal_index, proposal in enumerate(item.proposals):
            if proposal.id != correction_id:
                continue
            if item.question.draft_revision_id != session.current_revision_id:
                raise StaleRevisionError("Correction belongs to an older recipe revision")
            if proposal.status not in {CorrectionReviewStatus.PROPOSED, CorrectionReviewStatus.APPROVED}:
                raise ClarificationError("Only proposed or not-yet-applied approved corrections can be reviewed")
            status = CorrectionReviewStatus.APPROVED if approve else CorrectionReviewStatus.REJECTED
            approval_id = (_stable_id("correction-approval", proposal.id, identity.actor_id,
                                      session.workflow_version + 1) if approve else None)
            reviewed = proposal.model_copy(update={"status": status, "reviewer_id": identity.actor_id,
                                                   "review_note": note, "approval_id": approval_id})
            proposals = list(item.proposals)
            proposals[proposal_index] = reviewed
            items = list(session.items)
            items[item_index] = item.model_copy(update={"proposals": proposals})
            return session.model_copy(update={"items": items, "workflow_version": session.workflow_version + 1,
                                              "status": _session_status(items, session.current_verification)})
    raise ClarificationError("Unknown correction proposal")


def _approved_proposals(session: ClarificationSession) -> list[tuple[ClarificationItem, CorrectionProposal]]:
    result = []
    for item in session.items:
        for proposal in item.proposals:
            if proposal.status == CorrectionReviewStatus.APPROVED:
                latest = item.answer_history[-1] if item.answer_history else None
                if latest is None or latest.answer_id != proposal.answer_id or not proposal.approval_id:
                    raise ClarificationError("Approved correction is not bound to the latest reviewed answer")
                result.append((item, proposal))
    return result


def _apply_one(draft: DraftRecipe, item: ClarificationItem, proposal: CorrectionProposal,
               revision_id: str, workflow_version: int) -> dict:
    correction = proposal.structured_correction
    answer = next(record for record in item.answer_history if record.answer_id == proposal.answer_id)
    answer_text = answer.response.answer
    question_id = item.question.request.id
    approval_id = proposal.approval_id
    if not approval_id:
        raise ClarificationError("Correction approval ID is missing")
    target_id = proposal.target_id
    ref = _human_evidence(draft.source_video_id, workflow_version, question_id,
                          answer.answer_id, target_id, answer_text,
                          approval_id=approval_id, revision_id=revision_id)
    ingredients = list(draft.ingredients)
    actions = list(draft.actions)
    checkpoints = list(draft.checkpoints)
    annotations = list(draft.claim_annotations)
    capacities = list(draft.utensil_capacities)

    def set_annotation(entity_id: str) -> None:
        old = next((ann for ann in annotations if ann.entity_id == entity_id), None)
        original_refs = [e for e in (old.evidence if old else []) if e.source_kind != EvidenceSourceKind.HUMAN]
        annotations[:] = [ann for ann in annotations if ann.entity_id != entity_id]
        annotations.append(ClaimAnnotation(entity_id=entity_id, provenance="human_confirmed",
                                            source_quote=answer_text, evidence=[*original_refs, ref],
                                            human_answer_id=answer.answer_id,
                                            human_question_id=question_id,
                                            human_approval_id=approval_id,
                                            revision_id=revision_id))

    if isinstance(correction, IngredientIdentityCorrection):
        index = next(i for i, value in enumerate(ingredients) if value.id == target_id)
        ingredients[index] = ingredients[index].model_copy(update={"name": correction.ingredient_name,
                                                                    "evidence": [*ingredients[index].evidence, ref]})
        set_annotation(target_id)
    elif isinstance(correction, IngredientQuantityCorrection):
        index = next(i for i, value in enumerate(ingredients) if value.id == target_id)
        ingredients[index] = ingredients[index].model_copy(update={"quantity": correction.quantity,
                                                                    "evidence": [*ingredients[index].evidence, ref]})
        set_annotation(target_id)
    elif isinstance(correction, UtensilCapacityCorrection):
        capacities.append(ConfirmedUtensilCapacity(
            id=_stable_id("utensil-capacity", answer.answer_id, approval_id),
            utensil_name=correction.utensil_name, capacity=correction.capacity,
            answer_id=answer.answer_id, question_id=question_id, approval_id=approval_id,
            revision_id=revision_id, target_id=target_id, evidence=[ref]))
    elif isinstance(correction, CookingActionCorrection):
        index = next(i for i, value in enumerate(actions) if value.id == target_id)
        actions[index] = actions[index].model_copy(update={"instruction": correction.instruction,
                                                            "evidence": [*actions[index].evidence, ref]})
        set_annotation(target_id)
    elif isinstance(correction, IngredientStateCorrection):
        found = False
        for ingredient_index, ingredient in enumerate(ingredients):
            states = list(ingredient.states)
            for state_index, state in enumerate(states):
                if state.id == target_id:
                    states[state_index] = state.model_copy(update={"label": correction.label,
                                                                   "description": correction.description,
                                                                   "evidence": [*state.evidence, ref]})
                    ingredients[ingredient_index] = ingredient.model_copy(update={"states": states})
                    found = True
                    break
            if found:
                break
        if not found:
            raise ClarificationError("State correction target is missing")
        set_annotation(target_id)
    elif isinstance(correction, CompletionConditionCorrection):
        index = next(i for i, value in enumerate(actions) if value.id == target_id)
        actions[index] = actions[index].model_copy(update={"condition": correction.condition,
                                                            "evidence": [*actions[index].evidence, ref]})
        set_annotation(target_id)
    elif isinstance(correction, ObservableCheckpointCorrection):
        found = False
        for index, checkpoint in enumerate(checkpoints):
            if checkpoint.action_id != target_id:
                continue
            checkpoints[index] = checkpoint.model_copy(update={
                "description": correction.description, "observable": correction.observable,
                "requires_user_confirmation": correction.requires_user_confirmation,
                "expected_start_state_id": correction.expected_start_state_id,
                "expected_result_state_id": correction.expected_result_state_id,
                "source_quote": answer_text, "provenance": "human_confirmed",
                "evidence": [*checkpoint.evidence, ref], "human_answer_id": answer.answer_id,
                "human_question_id": question_id, "human_approval_id": approval_id,
                "revision_id": revision_id})
            found = True
        if not found:
            raise ClarificationError("Checkpoint correction target is missing")
    elif isinstance(correction, ProceduralDependencyCorrection):
        if not set(correction.depends_on_action_ids) <= {action.id for action in actions}:
            raise ClarificationError("Dependency correction references an unknown action")
        index = next(i for i, value in enumerate(actions) if value.id == target_id)
        actions[index] = actions[index].model_copy(update={"depends_on_action_ids": correction.depends_on_action_ids,
                                                            "evidence": [*actions[index].evidence, ref]})
        set_annotation(target_id)
    elif isinstance(correction, CookingMeasurementCorrection):
        index = next(i for i, value in enumerate(actions) if value.id == target_id)
        updates = {"evidence": [*actions[index].evidence, ref]}
        if correction.duration_seconds is not None:
            updates["duration_seconds"] = correction.duration_seconds
        if correction.temperature_value is not None:
            updates["temperature_value"] = correction.temperature_value
            updates["temperature_unit"] = correction.temperature_unit
        actions[index] = actions[index].model_copy(update=updates)
        set_annotation(target_id)
    else:
        raise ClarificationError(f"Unsupported correction kind {correction.kind}")

    catalog = {e.id: e for e in draft.evidence}
    catalog[ref.id] = ref
    gaps = list(draft.unresolved_gaps)
    if isinstance(correction, IngredientQuantityCorrection):
        name = next(value.name.casefold() for value in ingredients if value.id == target_id)
        gaps = [gap for gap in gaps if not (name in gap.casefold() and
                any(word in gap.casefold() for word in ("quantity", "amount", "measure", "unknown")))]
    return {
        "id": _stable_id("draft", draft.id, revision_id),
        "revision_id": revision_id,
        "source_draft_id": draft.source_draft_id or draft.id,
        "revision_number": draft.revision_number + 1,
        "ingredients": ingredients, "actions": actions, "checkpoints": checkpoints,
        "claim_annotations": annotations, "evidence": list(catalog.values()),
        "unresolved_gaps": gaps,
        "resolved_clarification_ids": list(dict.fromkeys([*draft.resolved_clarification_ids,
                                                            item.question.candidate_id])),
        "utensil_capacities": capacities,
    }


def apply_approved_corrections(session: ClarificationSession, *, identity: TrustedIdentityContext,
                               expected_session_version: int, expected_revision_id: str,
                               graph_builder=build_cookgraph,
                               verifier=revalidate_draft) -> ClarificationSession:
    """Apply approved typed corrections, rebuild CookGraph, and revalidate a new draft."""
    _check_session_version(session, expected_session_version)
    if identity.role not in {ClarificationActorRole.OWNER, ClarificationActorRole.REVIEWER}:
        raise ClarificationError("Authorized owner or reviewer identity is required to apply corrections")
    if expected_revision_id != session.current_revision_id:
        raise StaleRevisionError("Recipe draft revision is stale")
    approved = _approved_proposals(session)
    if not approved:
        raise ClarificationError("No approved corrections are ready to apply")
    targets: dict[tuple[str, str], str] = {}
    for _, proposal in approved:
        key = (proposal.target_id, proposal.structured_correction.kind)
        value = json.dumps(proposal.structured_correction.model_dump(mode="json"), sort_keys=True)
        if key in targets and targets[key] != value:
            raise CorrectionConflictError("Conflicting approved corrections target the same claim")
        targets[key] = value
    revision_number = session.current_draft.revision_number + 1
    revision_id = _stable_id("revision", session.id, session.current_revision_id, revision_number,
                             [proposal.id for _, proposal in approved])
    current = session.current_draft
    for item, proposal in approved:
        payload = _apply_one(current, item, proposal, revision_id, session.workflow_version)
        current = DraftRecipe.model_validate({**current.model_dump(mode="python"), **payload})
    graph = graph_builder(current)
    verification = verifier(current, graph)
    if verification.draft_recipe_id != current.id or verification.source_video_id != current.source_video_id:
        raise ClarificationError("Revalidation returned an outcome for a different draft")
    revision = RecipeRevision(revision_id=revision_id, revision_number=revision_number,
                              source_draft_id=session.recipe_id, draft=current, graph=graph,
                              verification=verification,
                              applied_correction_ids=[proposal.id for _, proposal in approved])
    approved_ids = {proposal.id for _, proposal in approved}
    items = []
    for item in session.items:
        proposals = [proposal.model_copy(update={"status": CorrectionReviewStatus.APPLIED})
                     if proposal.id in approved_ids else proposal for proposal in item.proposals]
        if item.status == ClarificationStatus.PENDING:
            question = item.question.model_copy(update={
                "request": item.question.request.model_copy(update={"status": ClarificationStatus.SUPERSEDED})})
            items.append(item.model_copy(update={"question": question, "status": ClarificationStatus.SUPERSEDED,
                                                 "proposals": proposals}))
        else:
            items.append(item.model_copy(update={"proposals": proposals}))
    skipped_candidate_ids = {item.question.candidate_id for item in items
                             if item.status == ClarificationStatus.SKIPPED}
    existing_question_ids = {item.question.request.id for item in items}
    for question in generate_targeted_questions(current, verification):
        if question.candidate_id in skipped_candidate_ids or question.request.id in existing_question_ids:
            continue
        items.append(ClarificationItem(question=question))
        existing_question_ids.add(question.request.id)
    revisions = [*session.revisions, revision]
    return session.model_copy(update={
        "current_revision_id": revision_id, "current_draft": current, "current_graph": graph,
        "current_verification": verification, "items": items, "revisions": revisions,
        "workflow_version": session.workflow_version + 1,
        "status": _session_status(items, verification, just_revalidated=True)})


def unresolved_essential_gaps(session: ClarificationSession) -> list[str]:
    unresolved = set(session.current_verification.essential_unresolved_issue_ids)
    unresolved.update(candidate.id for candidate in session.current_verification.clarification_candidates
                      if candidate.classification == KnowledgeGapClass.ESSENTIAL)
    return sorted(unresolved)


class ClarificationService:
    """Injectable facade. Authentication, persistence and API orchestration stay caller-owned."""

    def __init__(self, *, graph_builder=build_cookgraph, verifier=revalidate_draft) -> None:
        self.graph_builder = graph_builder
        self.verifier = verifier

    def create_session(self, draft: DraftRecipe, verification: VerificationOutcome, *,
                       identity: TrustedIdentityContext,
                       graph: CookGraphBuildResult | None = None) -> ClarificationSession:
        return create_clarification_session(draft, verification, graph or self.graph_builder(draft), identity=identity)

    def questions(self, session: ClarificationSession) -> list[ClarificationQuestion]:
        return list_pending_questions(session)

    def submit_answer(self, session: ClarificationSession, question_id: str, answer: str, *,
                      identity: TrustedIdentityContext, expected_session_version: int,
                      correction: StructuredCorrection | None = None) -> ClarificationSession:
        return submit_expert_answer(session, question_id, answer, identity=identity,
                                    expected_session_version=expected_session_version,
                                    structured_correction=correction)

    def review_correction(self, session: ClarificationSession, correction_id: str, *, approve: bool,
                          identity: TrustedIdentityContext, expected_session_version: int,
                          note: str | None = None) -> ClarificationSession:
        return review_correction(session, correction_id, approve=approve, identity=identity,
                                 expected_session_version=expected_session_version, note=note)

    def skip_question(self, session: ClarificationSession, question_id: str, *,
                      identity: TrustedIdentityContext, expected_session_version: int,
                      reason: str = "Skipped by expert") -> ClarificationSession:
        return skip_question(session, question_id, identity=identity,
                             expected_session_version=expected_session_version, reason=reason)

    def apply_approved(self, session: ClarificationSession, *, identity: TrustedIdentityContext,
                       expected_session_version: int, expected_revision_id: str) -> ClarificationSession:
        return apply_approved_corrections(
            session, identity=identity, expected_session_version=expected_session_version,
            expected_revision_id=expected_revision_id,
            graph_builder=self.graph_builder, verifier=self.verifier)


__all__ = [
    "ClarificationError", "CorrectionConflictError", "StaleRevisionError", "ClarificationService",
    "apply_approved_corrections", "create_clarification_session", "generate_targeted_questions",
    "list_pending_questions", "review_correction", "skip_question", "submit_expert_answer",
    "unresolved_essential_gaps",
]
