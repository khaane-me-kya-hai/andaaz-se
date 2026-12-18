"""Map a reviewed expert answer to explicit claim deltas and human evidence."""

import re
from collections import Counter

from app.agents.contracts import ExtractedClaim, ExtractionOutcome
from app.processing.graph.contracts import stable_id
from app.processing.verification.measurements import literal_cues, measurement, traditional
from app.schemas import EvidenceReference, Quantity

from .contracts import (
    ActionOrderAnswer, AnswerSubmission, ClaimChange, ClarificationCase, ConditionRuleAnswer,
    IngredientStateAnswer, QuantityAnswer, UnknownAnswer, UtensilUseAnswer, WordingAnswer,
)

_EXPECTED_KINDS = {
    "quantity": {"quantity"},
    "duration": {"duration", "observable_cue"},
    "temperature": {"temperature", "observable_cue"},
    "observable_cue": {"observable_cue", "ingredient_state"},
    "procedure": {"ingredient", "action", "action_order", "prerequisite", "ingredient_state",
                  "observable_cue", "conditional", "utensil_usage"},
}


class InvalidCorrection(ValueError):
    """An answer is incompatible with the question or draft."""


def _new_id(answer_id: str, role: str) -> str:
    return f"expert-{stable_id('expert-claim', [answer_id, role]).split(':', 1)[1][:40]}"


class _Planner:
    def __init__(self, extraction: ExtractionOutcome, case: ClarificationCase, submission: AnswerSubmission) -> None:
        self.extraction = extraction
        self.case = case
        self.submission = submission
        counts = Counter(claim.id for claim in extraction.claims)
        self.claims = {claim.id: claim for claim in extraction.claims if counts[claim.id] == 1}
        self.scope = {case.request.claim_id, *case.request.related_entity_ids}
        self.changes: list[ClaimChange] = []

    def require(self, key: str, kind: str) -> ExtractedClaim:
        claim = self.claims.get(key)
        if claim is None or claim.kind != kind:
            raise InvalidCorrection(f"A referenced claim is missing or is not a {kind}")
        return claim

    def action_target(self, key: str, target: ExtractedClaim) -> None:
        self.require(key, "action")
        if key not in self.scope or (target.kind == "action" and target.id != key):
            raise InvalidCorrection("The corrected action must be in the question scope")

    def update(
        self, before: ExtractedClaim | None, *, role: str, kind: str, text: str,
        links: list[str] | None = None, amount: Quantity | None = None,
    ) -> ExtractedClaim:
        key = before.id if before is not None else _new_id(self.submission.id, role)
        if any(change.after.id == key for change in self.changes) or (before is None and key in self.claims):
            raise InvalidCorrection("A correction cannot write the same claim twice")
        evidence_id = stable_id("expert-evidence-v1", [self.submission.id, key])
        ref = EvidenceReference(
            id=evidence_id, source_kind="human", source_id=self.extraction.source_video_id, excerpt=text,
        )
        previous_refs = before.evidence if before is not None else []
        previous_ids = before.evidence_ids if before is not None else []
        previous_events = before.source_event_ids if before is not None else []
        claim = ExtractedClaim(
            id=key, kind=kind, basis="stated", source_text=text, gap_kind=None, quantity=amount,
            evidence_ids=[*previous_ids, evidence_id], evidence=[*previous_refs, ref],
            source_event_ids=[*previous_events, evidence_id],
            start_seconds=before.start_seconds if before is not None else None,
            end_seconds=before.end_seconds if before is not None else None,
            related_claim_ids=links if links is not None else (before.related_claim_ids if before is not None else []),
        )
        self.changes.append(ClaimChange(before=before, after=claim))
        return claim

    def correct_quantity(self, answer: QuantityAnswer, target: ExtractedClaim) -> None:
        if target.kind == "ingredient":
            ingredient, before = target.id, None
        elif target.kind in {"quantity", "knowledge_gap"}:
            before = target
            related = {key for key in target.related_claim_ids if key in self.claims and self.claims[key].kind == "ingredient"}
            if len(related) != 1:
                raise InvalidCorrection("Select a quantity or a single linked ingredient for this answer")
            ingredient, = related
        else:
            raise InvalidCorrection("A quantity answer must target an ingredient or its quantity gap")
        parsed = measurement(answer.text)
        if answer.amount is not None:
            supplied = answer.amount
            if supplied.source_text not in (None, answer.text):
                raise InvalidCorrection("The quantity wording must match the expert's answer")
            if supplied.amount is not None and (
                parsed is None or supplied.amount != parsed.amount
                or (supplied.unit or "").casefold() != (parsed.unit or "").casefold()
                or supplied.qualifier != parsed.qualifier
            ):
                raise InvalidCorrection("The structured amount, unit, or precision differs from the answer wording")
            amount = supplied.model_copy(update={"source_text": answer.text})
        else:
            amount = parsed if parsed is not None and not traditional(answer.text) else Quantity(source_text=answer.text)
        self.update(before, role="quantity", kind="quantity", text=answer.text, links=[ingredient], amount=amount)

    def correct_wording(self, answer: WordingAnswer, target: ExtractedClaim) -> None:
        if answer.kind in {"duration", "temperature"} and re.search(r"\d", answer.text) and not literal_cues(answer.text, answer.kind):
            raise InvalidCorrection(f"A numerical {answer.kind} needs an explicit unit")
        if answer.kind in {"ingredient", "action"}:
            if target.kind not in {answer.kind, "knowledge_gap"}:
                raise InvalidCorrection("The answer cannot replace a different kind of claim")
            self.update(target, role=answer.kind, kind=answer.kind, text=answer.text,
                        links=[] if target.kind == "knowledge_gap" else None)
        elif target.kind in {"checkpoint", "condition"} or (
            target.kind == "action" and answer.kind in {"duration", "temperature"}
        ):
            self.update(target, role="cue", kind=target.kind, text=answer.text)
        elif target.kind in {"action", "knowledge_gap"}:
            linked = [key for key in target.related_claim_ids if key in self.claims and self.claims[key].kind == "action"]
            action = target.id if target.kind == "action" else linked[0] if len(linked) == 1 else None
            if action is None:
                raise InvalidCorrection("Select the action or its condition for this cue")
            kind = "checkpoint" if answer.kind == "observable_cue" else "condition"
            self.update(target if target.kind == "knowledge_gap" else None, role="cue", kind=kind,
                        text=answer.text, links=[action])
        else:
            raise InvalidCorrection("The selected claim does not accept this answer")

    def correct_relationship(
        self, answer: ActionOrderAnswer | ConditionRuleAnswer | UtensilUseAnswer, target: ExtractedClaim,
    ) -> None:
        self.action_target(answer.action_id, target)
        if isinstance(answer, ActionOrderAnswer):
            self.require(answer.prerequisite_action_id, "action")
            if answer.action_id == answer.prerequisite_action_id:
                raise InvalidCorrection("An action cannot be its own prerequisite")
            kind = "action_dependency"
            links = [answer.prerequisite_action_id, answer.action_id]
        elif isinstance(answer, ConditionRuleAnswer):
            kind = "precondition" if answer.kind == "prerequisite" else "conditional"
            if answer.condition_id is not None:
                condition_id = self.require(answer.condition_id, "condition").id
            else:
                assert answer.condition_text is not None
                condition_id = self.update(None, role="condition", kind="condition", text=answer.condition_text,
                                           links=[]).id
            links = [condition_id, answer.action_id]
        else:
            kind = "utensil_use"
            if answer.utensil_id is not None:
                utensil_id = self.require(answer.utensil_id, "utensil").id
            else:
                assert answer.utensil_name is not None
                utensil_id = self.update(None, role="utensil", kind="utensil", text=answer.utensil_name,
                                         links=[]).id
            links = [utensil_id, answer.action_id]
        if target.kind not in {"action", "knowledge_gap", kind}:
            raise InvalidCorrection("This answer cannot replace the selected relationship")
        self.update(None if target.kind == "action" else target, role=kind, kind=kind, text=answer.text, links=links)

    def plan(self) -> list[ClaimChange]:
        answer = self.submission.answer
        if isinstance(answer, UnknownAnswer):
            return []
        if answer.kind not in _EXPECTED_KINDS[self.case.request.expected_answer_type]:
            raise InvalidCorrection("The answer type does not match the clarification request")
        key = answer.target_claim_id or self.case.request.claim_id
        if key not in self.scope or key not in self.claims:
            raise InvalidCorrection("The selected claim is outside this question's scope")
        target = self.claims[key]
        if isinstance(answer, QuantityAnswer):
            self.correct_quantity(answer, target)
        elif isinstance(answer, WordingAnswer):
            self.correct_wording(answer, target)
        elif isinstance(answer, IngredientStateAnswer):
            if target.kind not in {"ingredient_state", "knowledge_gap", "ingredient"}:
                raise InvalidCorrection("An ingredient state requires a state, ingredient or state gap")
            self.require(answer.ingredient_id, "ingredient")
            if target.kind == "ingredient" and answer.ingredient_id != target.id:
                raise InvalidCorrection("The state must describe the selected ingredient")
            if target.kind == "ingredient_state" and target.related_claim_ids != [answer.ingredient_id]:
                raise InvalidCorrection("A correction cannot move a state to another ingredient")
            self.update(None if target.kind == "ingredient" else target, role="state", kind="ingredient_state",
                        text=answer.text, links=[answer.ingredient_id])
        else:
            self.correct_relationship(answer, target)
        return self.changes


def plan_correction(
    extraction: ExtractionOutcome, case: ClarificationCase, submission: AnswerSubmission,
) -> list[ClaimChange]:
    return _Planner(extraction, case, submission).plan()
