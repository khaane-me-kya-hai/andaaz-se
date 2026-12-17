"""Classify cues and prepare only actionable expert questions."""

import re

from app.schemas import ValidationIssueKind as Kind, ValidationSeverity as Severity

from .context import UNCERTAIN, ValidationContext, normalized
from .contracts import CheckpointAssessment, CheckpointClassification
from .measurements import measurement, traditional

_NONVISUAL = re.compile(
    r"\b(?:taste[sd]?|smell[s]?|aroma|fragrance|internal (?:food )?(?:temperature|temp)|"
    r"core (?:temperature|temp)|safe to (?:eat|serve|consume)|safe for consumption|food safety|"
    r"safely cooked|पकने की गंध|स्वाद|खुशबू)\b", re.IGNORECASE,
)
_VAGUE_CUE = re.compile(
    r"\b(?:until (?:it is |it's )?done|when (?:it is |it's )?ready|"
    r"unclear|unknown|jab tak ho jaye)\b", re.IGNORECASE,
)
_OCCLUDED = re.compile(r"\b(?:hidden|cannot see|not visible|occluded|obscured|out of view)\b", re.IGNORECASE)
_QUESTIONS = {
    "quantity": ("quantity", "What amount or customary measure should be used for this ingredient?"),
    "duration": ("duration", "How does the cook decide when this step has lasted long enough?"),
    "temperature": ("temperature", "What heat setting or independently measured temperature does this step require?"),
    "state": ("observable_cue", "What tells the cook that this ingredient has reached the intended state?"),
    "precondition": ("observable_cue", "What should the cook confirm before starting this step?"),
    "technique": ("procedure", "What action or technique should the cook use at this point?"),
}


def check_checkpoints(ctx: ValidationContext) -> None:
    subjects: dict[str, set[str]] = {}
    for action_id, requirements in ctx.prerequisites.items():
        for key in set(requirements.precondition_ids + requirements.conditional_ids):
            subjects.setdefault(key, set()).add(action_id)
        for checkpoint in ctx.graph.checkpoints(action_id):
            subjects.setdefault(checkpoint.id, set()).add(action_id)

    for key, claim in sorted(ctx.claims.items()):
        if claim.kind not in {"condition", "checkpoint", "visual_cue", "ingredient_state"}:
            continue
        refs = ctx.citations[key]
        actions = sorted(subjects.get(key, ()))
        names_nonvisual = bool(_NONVISUAL.search(claim.source_text))
        visual_only = bool(refs) and all(ref.source_kind == "visual" for ref in refs)
        bad_visual = names_nonvisual and (claim.basis == "observed" or (visual_only and claim.basis == "inferred"))
        if bad_visual:
            ctx.issue("checkpoint.nonvisual_from_images", "checkpoint", Kind.MISSING_EVIDENCE, Severity.ERROR,
                      "Images alone do not establish taste, smell, internal temperature, or cooking safety.", [key, *actions])

        classification: CheckpointClassification
        if not refs or key in ctx.invalid_citations or bad_visual:
            classification = "insufficient_evidence"
        elif actions and _VAGUE_CUE.search(claim.source_text) and (claim.kind == "condition" or claim.basis in UNCERTAIN):
            classification = "expert_clarification"
            ctx.ask(claim, "observable_cue", "What cue or check tells the cook this step is ready?",
                    "The procedure relies on a checkpoint whose target is unresolved.",
                    subject=",".join(actions), related_ids=actions)
        elif claim.basis in UNCERTAIN:
            if _OCCLUDED.search(claim.source_text) and not names_nonvisual:
                classification = "insufficient_evidence"
            elif names_nonvisual or actions:
                classification = "user_confirmation"
            else:
                classification = "insufficient_evidence"
        elif claim.basis == "observed" and not names_nonvisual and any(ref.source_kind == "visual" for ref in refs):
            classification = "visually_observable"
        else:
            classification = "user_confirmation"
        if claim.kind in {"condition", "checkpoint"}:
            ctx.checkpoints.append(CheckpointAssessment(
                claim_id=key, action_ids=actions, classification=classification, evidence=refs,
            ))

    _clarify_gaps(ctx)
    _clarify_candidates(ctx)


def _clarify_gaps(ctx: ValidationContext) -> None:
    for key, gap in sorted(ctx.claims.items()):
        if gap.kind != "knowledge_gap" or gap.gap_kind not in _QUESTIONS or key in ctx.invalid_citations:
            continue
        targets = [ctx.claims[ref] for ref in gap.related_claim_ids if ref in ctx.claims]
        if not targets:
            continue  # An unscoped observation is retained without assigning it to a step.
        if gap.gap_kind == "quantity" and (
            traditional(gap.source_text) or any(target.kind == "quantity" and target.quantity is not None
                                               and target.quantity.amount is not None
                                               and target.id not in ctx.invalid_citations
                                               and not any(issue.category == "measurement" and target.id in issue.related_entity_ids
                                                           for issue in ctx.issues.values())
                                               for target in targets)
        ):
            continue
        if any(target.kind in {"condition", "checkpoint"} and target.basis not in UNCERTAIN
               and target.id not in ctx.invalid_citations and normalized(target.source_text) == normalized(gap.source_text)
               for target in targets):
            continue
        answer, question = _QUESTIONS[gap.gap_kind]
        ctx.ask(gap, answer, question, "The evidence leaves a specific part of the linked step unresolved.",
                subject=",".join(sorted(target.id for target in targets)))


def _clarify_candidates(ctx: ValidationContext) -> None:
    aligned = {event.id: event for event in ctx.doc.aligned_events}
    for candidate in ctx.doc.unresolved_candidates:
        reason = normalized(candidate.reason)
        gap_kind = next((kind for kind in ("quantity", "duration", "temperature", "precondition")
                         if re.search(rf"\b{kind}\b", reason)), None)
        if gap_kind is None:
            continue  # Missing visual or speech coverage alone is not a question for an expert.
        group = aligned.get(candidate.aligned_event_id)
        events = set(group.speech_event_ids + group.visual_event_ids) if group else set()
        candidate_ids = {ref.id for ref in candidate.evidence}
        relevant = [
            claim for key, claim in sorted(ctx.claims.items())
            if key not in ctx.invalid_citations and (events.intersection(claim.source_event_ids)
                                                     or candidate_ids.intersection(claim.evidence_ids))
        ]
        if gap_kind == "quantity" and any(
            claim.kind == "quantity" and (traditional(claim.source_text) or
                                           measurement(claim.source_text) is not None
                                           and ctx.spoken_quote(claim.source_text, ctx.citations[claim.id]))
            for claim in relevant
        ):
            continue
        answer, question = _QUESTIONS[gap_kind]
        for claim in relevant:
            if claim.basis not in UNCERTAIN or not (
                claim.kind == "knowledge_gap" and claim.gap_kind == gap_kind and claim.related_claim_ids
                or gap_kind == "quantity" and claim.kind == "quantity"
                or gap_kind == "precondition" and claim.kind == "condition"
                and any(claim.id in req.precondition_ids + req.conditional_ids for req in ctx.prerequisites.values())
            ):
                continue
            if any(request.expected_answer_type == answer and claim.id in request.related_entity_ids
                   for request in ctx.requests.values()):
                continue
            ctx.ask(claim, answer, question, "Upstream evidence leaves this specific cooking detail unresolved.",
                    subject=",".join(sorted(claim.related_claim_ids)) or claim.id)
