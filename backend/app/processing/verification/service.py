"""Deterministic, evidence-preserving recipe verification."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from typing import Iterable

from app.processing.extraction.models import DraftRecipe
from app.processing.graph import (
    CookGraphBuildResult,
    GraphDiagnostic,
    build_cookgraph,
    validate_cookgraph,
    validate_draft_recipe,
)
from app.schemas import (
    CookGraph,
    EvidenceReference,
    EvidenceSourceKind,
    QuantityQualifier,
    RecipeValidationStatus,
    ValidationIssue,
    ValidationIssueKind,
    ValidationSeverity,
)
from app.schemas.recipe import Ingredient, Quantity

from .models import (
    CheckpointReadinessStatus,
    ClaimVerification,
    ClaimVerificationStatus,
    CookSyncCheckpointReadiness,
    KnowledgeGapClass,
    ProposedCorrection,
    VerificationClarificationCandidate,
    VerificationOutcome,
)

_NUMERIC = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?(?:\s*(?:kg|g|mg|ml|l|litre|liter|cup|cups|tbsp|tsp|minute|min|hour|hr|°c|celsius|fahrenheit|°f))?", re.I)
_APPROXIMATE = re.compile(r"\b(?:about|around|approximately|approx|roughly|some|little|few|as needed|to taste|a pinch|pinch|until done|until ready|well browned|थोड़ा|थोड़ी|थोड़े|जितना|स्वादानुसार|andaaz se|andaz se|thoda|thodi|thode|ek katori|एक कटोरी)\b", re.I)
_ESSENTIAL = re.compile(r"\b(?:allerg|allergen|toxic|poison|raw chicken|raw meat|internal temperature|safety|safe|danger|burn|pressure|pressure cooker)\b", re.I)
_UNOBSERVABLE = re.compile(r"\b(?:taste|tastes|flavou?r|seasoned|safe|safety|internal|soft inside|fully cooked)\b", re.I)
_NEGATION = re.compile(r"\b(?:not|isn't|isnt|never|no longer|not yet|नहीं|नही|मत)\b", re.I)


def _stable_id(kind: str, *parts: object) -> str:
    raw = json.dumps([kind, *parts], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{kind}-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _all_refs(draft: DraftRecipe) -> Iterable[tuple[str, EvidenceReference]]:
    for ref in draft.evidence:
        yield "catalog", ref
    for item in draft.ingredients:
        for ref in item.evidence:
            yield item.id, ref
        for state in item.states:
            for ref in state.evidence:
                yield state.id, ref
    for item in draft.actions:
        for ref in item.evidence:
            yield item.id, ref
    for item in draft.action_details:
        for ref in item.evidence:
            yield item.action_id, ref
    for item in draft.checkpoints:
        for ref in item.evidence:
            yield item.action_id, ref
    for item in draft.claim_annotations:
        for ref in item.evidence:
            yield item.entity_id, ref
    for item in draft.original_speech_events + draft.original_word_events + draft.visual_events:
        for ref in item.evidence:
            yield item.id, ref


def _evidence_index(draft: DraftRecipe) -> tuple[dict[str, EvidenceReference], dict[str, str]]:
    refs: dict[str, EvidenceReference] = {}
    conflicts: dict[str, str] = {}
    for _, ref in _all_refs(draft):
        old = refs.get(ref.id)
        if old is not None and old != ref:
            conflicts[ref.id] = "Evidence ID is reused with conflicting provenance or content"
        else:
            refs[ref.id] = ref
    return refs, conflicts


def _text_for(ref: EvidenceReference, draft: DraftRecipe) -> str:
    pieces = [ref.excerpt or ""]
    for event in [*draft.original_speech_events, *draft.original_word_events, *draft.visual_events]:
        if any(item.id == ref.id for item in event.evidence):
            pieces.append(getattr(event, "original_text", None) or getattr(event, "description", ""))
    return " ".join(pieces)


def _annotated(draft: DraftRecipe) -> dict[str, object]:
    return {item.entity_id: item for item in draft.claim_annotations}


def _issue(kind: ValidationIssueKind, severity: ValidationSeverity, message: str,
           entity_ids: Iterable[str], evidence: Iterable[EvidenceReference] = (),
           *, clarification: bool = False, confidence: float | None = None) -> ValidationIssue:
    ids = sorted(set(entity_ids))
    evidence_list = sorted({ref.id: ref for ref in evidence}.values(), key=lambda ref: ref.id)
    issue_id = _stable_id("verify-issue", kind.value, severity.value, message, ids,
                          [ref.model_dump(mode="json") for ref in evidence_list])
    return ValidationIssue(id=issue_id, kind=kind, severity=severity, message=message,
                           related_entity_ids=ids, evidence=evidence_list,
                           requires_human_clarification=clarification, confidence=confidence)


def verify_evidence(draft: DraftRecipe, *, video_duration_seconds: float | None = None) -> list[ValidationIssue]:
    """Check evidence IDs, provenance, excerpts, and source timestamps without judging truth."""
    issues: list[ValidationIssue] = []
    catalog, conflicts = _evidence_index(draft)
    for evidence_id, message in sorted(conflicts.items()):
        issues.append(_issue(ValidationIssueKind.MISSING_EVIDENCE, ValidationSeverity.ERROR,
                             message, [evidence_id], clarification=True))
    for owner, ref in _all_refs(draft):
        evidence_id = ref.id
        bad = ref.source_id != draft.source_video_id
        overrun = video_duration_seconds is not None and any(
            value is not None and value > video_duration_seconds
            for value in (ref.start_seconds, ref.end_seconds))
        if bad or overrun:
            message = "Evidence source video differs from the draft" if bad else "Evidence timestamp exceeds video duration"
            issues.append(_issue(ValidationIssueKind.MISSING_EVIDENCE, ValidationSeverity.ERROR,
                                 message, [owner, evidence_id], [ref], clarification=True))
    for owner, ref in _all_refs(draft):
        if ref.id not in catalog:
            issues.append(_issue(ValidationIssueKind.MISSING_EVIDENCE, ValidationSeverity.ERROR,
                                 "Claim references evidence absent from the draft catalog", [owner, ref.id], [ref], clarification=True))
        elif catalog[ref.id] != ref:
            issues.append(_issue(ValidationIssueKind.MISSING_EVIDENCE, ValidationSeverity.ERROR,
                                 "Evidence ID is reused with conflicting provenance or content", [owner, ref.id], [ref], clarification=True))
    return _deduplicate(issues)


def _claim_text(draft: DraftRecipe, entity_id: str, fallback: str) -> tuple[str, list[EvidenceReference], str]:
    annotations = _annotated(draft)
    annotation = annotations.get(entity_id)
    if annotation is not None:
        return annotation.source_quote, annotation.evidence, annotation.provenance
    for item in [*draft.ingredients, *draft.actions]:
        if item.id == entity_id:
            return fallback, item.evidence, "uncertain"
    for ingredient in draft.ingredients:
        for state in ingredient.states:
            if state.id == entity_id:
                annotation = annotations.get(state.id)
                return (annotation.source_quote if annotation else state.description or state.label,
                        annotation.evidence if annotation else state.evidence,
                        annotation.provenance if annotation else "uncertain")
    return fallback, [], "uncertain"


def validate_quantities(draft: DraftRecipe) -> tuple[list[ValidationIssue], list[ClaimVerification]]:
    """Flag unsupported numeric measurements, requiring direct source support."""
    issues: list[ValidationIssue] = []
    claims: list[ClaimVerification] = []
    for ingredient in draft.ingredients:
        qty = ingredient.quantity if isinstance(ingredient.quantity, Quantity) else Quantity.model_validate(ingredient.quantity)
        quoted, refs, provenance = _claim_text(draft, ingredient.id, qty.source_text or ingredient.name)
        source = " ".join([quoted, *(ref.excerpt or "" for ref in refs)])
        numeric_claim = qty.amount is not None or (qty.source_text and bool(_NUMERIC.search(qty.source_text)))
        amount_text = f"{qty.amount} {qty.unit or ''}".strip() if qty.amount is not None else (qty.source_text or "")
        direct_source = quoted.casefold()
        normalized_amount = str(qty.amount.normalize()) if qty.amount is not None else ""
        numeric_supported = not qty.amount or bool(re.search(r"(?<!\d)" + re.escape(normalized_amount) + r"(?!\d)", source.casefold()))
        unit_supported = not qty.unit or qty.unit.casefold() in source.casefold()
        supported = (not numeric_claim or bool(amount_text and amount_text.casefold() in direct_source)
                     or (qty.amount is not None and numeric_supported and unit_supported))
        # A direct source string is required. A nearby but unrelated number is insufficient.
        if numeric_claim and not supported:
            message = f"Numeric quantity for {ingredient.name} is not directly supported by its cited source phrase"
            issues.append(_issue(ValidationIssueKind.UNSUPPORTED_QUANTITY, ValidationSeverity.ERROR,
                                 message, [ingredient.id], refs, clarification=True))
            status = ClaimVerificationStatus.UNSUPPORTED
        elif provenance in {"inferred", "uncertain"}:
            status = ClaimVerificationStatus.UNCERTAIN
        elif qty.qualifier == QuantityQualifier.UNKNOWN:
            status = ClaimVerificationStatus.SUPPORTED
        else:
            status = ClaimVerificationStatus.SUPPORTED
        claims.append(ClaimVerification(entity_id=ingredient.id, claim_type="quantity", status=status,
                                        evidence_ids=[ref.id for ref in refs],
                                        rationale=("Numeric value is present in the cited phrase" if supported and numeric_claim
                                                   else "No exact measurement is asserted" if qty.qualifier == QuantityQualifier.UNKNOWN
                                                   else "Quantity provenance remains uncertain" if status == ClaimVerificationStatus.UNCERTAIN
                                                   else "Quantity is supported by its direct source phrase")))
    # Numeric measures inside instruction or condition text must also have a direct quote.
    for action in draft.actions:
        quoted, refs, provenance = _claim_text(draft, action.id, action.instruction)
        if _NUMERIC.search(action.instruction) and not all(
            match.group(0).casefold() in quoted.casefold() for match in _NUMERIC.finditer(action.instruction)
        ):
            issues.append(_issue(ValidationIssueKind.UNSUPPORTED_QUANTITY, ValidationSeverity.ERROR,
                                 "Numeric temperature or duration in an action is absent from its direct source phrase",
                                 [action.id], refs, clarification=True, confidence=action.confidence))
        elif _NUMERIC.search(action.instruction):
            claims.append(ClaimVerification(entity_id=action.id, claim_type="measurement",
                                            status=ClaimVerificationStatus.SUPPORTED,
                                            evidence_ids=[ref.id for ref in refs],
                                            rationale="Numeric instruction measurement occurs in its direct source phrase"))
    return _deduplicate(issues), claims


def detect_contradictions(draft: DraftRecipe) -> tuple[list[ValidationIssue], list[ClaimVerification]]:
    """Detect only explicit negation of a same-subject claim in overlapping evidence."""
    issues: list[ValidationIssue] = []
    claims: list[ClaimVerification] = []
    speeches = draft.original_speech_events
    visuals = draft.visual_events
    for speech in speeches:
        if not _NEGATION.search(speech.original_text):
            continue
        for visual in visuals:
            if speech.end_seconds < visual.start_seconds or visual.end_seconds < speech.start_seconds:
                continue
            speech_words = set(re.findall(r"[\w]+", speech.original_text.casefold()))
            visual_words = set(re.findall(r"[\w]+", visual.description.casefold()))
            shared = speech_words & visual_words - {"not", "no", "never", "is", "the", "a", "and", "isn't", "brown", "cooked", "ready", "done", "raw"}
            if len(shared) < 1 or visual.confidence is None or visual.confidence < 0.65 or (speech.confidence is not None and speech.confidence < 0.65):
                continue
            ids = [speech.id, visual.id]
            refs = [*speech.evidence, *visual.evidence]
            issues.append(_issue(ValidationIssueKind.CONTRADICTION, ValidationSeverity.ERROR,
                                 "Explicit speech negation conflicts with an overlapping visual description sharing a subject term",
                                 ids, refs, clarification=True, confidence=min(visual.confidence, speech.confidence or 1.0)))
            claims.append(ClaimVerification(entity_id=speech.id, claim_type="cross_modal_contradiction",
                                            status=ClaimVerificationStatus.CONTRADICTORY,
                                            evidence_ids=[ref.id for ref in refs],
                                            rationale="Explicit, overlapping descriptions conflict. Human review is required."))
    return _deduplicate(issues), claims


def assess_graph_consistency(draft: DraftRecipe, graph: CookGraph | CookGraphBuildResult | None = None) -> list[ValidationIssue]:
    """Reuse CookGraph's structural and cycle diagnostics for recipe consistency."""
    built = graph if isinstance(graph, CookGraphBuildResult) else None
    cookgraph = built.graph if built else graph
    if cookgraph is None:
        built = build_cookgraph(draft)
        cookgraph = built.graph
    diagnostics = [*validate_draft_recipe(draft), *validate_cookgraph(cookgraph)]
    if cookgraph.draft_recipe_id != draft.id or cookgraph.source_video_id != draft.source_video_id:
        diagnostics.append(GraphDiagnostic(code="graph_identity_mismatch", message="CookGraph belongs to a different draft or video", entity_ids=[draft.id, cookgraph.id]))
    result = []
    for diagnostic in diagnostics:
        severity = ValidationSeverity.WARNING if diagnostic.severity == "warning" else ValidationSeverity.ERROR
        result.append(_issue(ValidationIssueKind.INVALID_STATE_TRANSITION, severity,
                             f"CookGraph {diagnostic.code}: {diagnostic.message}",
                             diagnostic.entity_ids, clarification=severity == ValidationSeverity.ERROR))
    return _deduplicate(result)


def assess_cooksync_readiness(draft: DraftRecipe, graph: CookGraph | None = None) -> list[CookSyncCheckpointReadiness]:
    """Assess whether each action has usable visual checkpoints or an explicit confirmation path."""
    readiness: list[CookSyncCheckpointReadiness] = []
    for action in draft.actions:
        checkpoints = [cp for cp in draft.checkpoints if cp.action_id == action.id]
        if not checkpoints:
            readiness.append(CookSyncCheckpointReadiness(
                action_id=action.id, status=CheckpointReadinessStatus.MISSING_ESSENTIAL_INFORMATION,
                ready=False, prerequisites_evaluable=not bool(action.depends_on_action_ids),
                rationale="No explicit CookSync checkpoint is available for this action"))
            continue
        for cp in checkpoints:
            refs = cp.evidence
            has_segment = any(ref.start_seconds is not None and ref.end_seconds is not None and ref.end_seconds >= ref.start_seconds
                              for ref in refs if ref.source_kind == EvidenceSourceKind.VISUAL)
            phrase_supported = bool(cp.source_quote and any(
                cp.source_quote.casefold() in ((ref.excerpt or "") + " " + _text_for(ref, draft)).casefold()
                for ref in refs
            ))
            states = {state.id for ingredient in draft.ingredients for state in ingredient.states}
            states_ready = all(value is None or value in states for value in (cp.expected_start_state_id, cp.expected_result_state_id))
            prereqs = not bool(action.depends_on_action_ids) or all(dep in {item.id for item in draft.actions} for dep in action.depends_on_action_ids)
            if not states_ready or not prereqs or not phrase_supported:
                status = CheckpointReadinessStatus.UNSUPPORTED
                ready = False
                reason = "Checkpoint evidence, state references, or prerequisites do not support runtime comparison"
            elif cp.observable and has_segment and not _UNOBSERVABLE.search(cp.description):
                status = CheckpointReadinessStatus.CAMERA_OBSERVABLE
                ready = True
                reason = "Observable checkpoint has a supported description and timestamped visual reference"
            elif not cp.observable and cp.requires_user_confirmation:
                status = CheckpointReadinessStatus.USER_CONFIRMATION
                ready = True
                reason = "Unobservable checkpoint has an explicit user-confirmation path"
            elif not cp.observable:
                status = CheckpointReadinessStatus.USER_CONFIRMATION
                ready = False
                reason = "Unobservable checkpoint lacks the required confirmation path"
            else:
                status = CheckpointReadinessStatus.MISSING_ESSENTIAL_INFORMATION
                ready = False
                reason = "Observable checkpoint lacks a usable visual reference segment"
            readiness.append(CookSyncCheckpointReadiness(
                checkpoint_id=_stable_id("checkpoint", draft.id, str(draft.checkpoints.index(cp))),
                action_id=action.id, status=status, ready=ready,
                requires_user_confirmation=cp.requires_user_confirmation,
                expected_start_state_id=cp.expected_start_state_id,
                expected_result_state_id=cp.expected_result_state_id,
                has_usable_reference_segment=has_segment, prerequisites_evaluable=prereqs,
                rationale=reason, evidence=refs))
    return readiness


def _knowledge_gaps(draft: DraftRecipe, issues: list[ValidationIssue]) -> tuple[list[VerificationClarificationCandidate], list[str]]:
    candidates: dict[str, VerificationClarificationCandidate] = {}
    nonessential: list[str] = []
    issue_by_entity: dict[str, list[ValidationIssue]] = defaultdict(list)
    for issue in issues:
        for entity_id in issue.related_entity_ids:
            issue_by_entity[entity_id].append(issue)
    annotations = _annotated(draft)
    entities = [(item.id, item.name, item.quantity.source_text or "", item.evidence) for item in draft.ingredients]
    entities += [(item.id, item.instruction, item.condition or "", item.evidence) for item in draft.actions]
    for entity_id, label, qualifier, refs in entities:
        related = issue_by_entity.get(entity_id, [])
        unknown_quantity = any(ingredient.id == entity_id and ingredient.quantity.qualifier == QuantityQualifier.UNKNOWN for ingredient in draft.ingredients)
        uncertain_provenance = annotations.get(entity_id) is not None and annotations[entity_id].provenance in {"uncertain", "inferred"}
        ambiguous_condition = bool(qualifier and _APPROXIMATE.search(qualifier)) or bool(_APPROXIMATE.search(label))
        if not (related or unknown_quantity or uncertain_provenance or ambiguous_condition):
            continue
        source_quote = annotations[entity_id].source_quote if entity_id in annotations else (qualifier or label)
        essential = bool(_ESSENTIAL.search(label + " " + source_quote)) or any(
            issue.kind in {ValidationIssueKind.MISSING_EVIDENCE, ValidationIssueKind.INVALID_STATE_TRANSITION,
                           ValidationIssueKind.CONTRADICTION, ValidationIssueKind.UNSUPPORTED_QUANTITY}
            for issue in related
        )
        classification = KnowledgeGapClass.ESSENTIAL if essential else KnowledgeGapClass.NONESSENTIAL
        reason = related[0].message if related else "Original source leaves this detail qualitative or unknown"
        missing = "Clarify the supported quantity or source" if unknown_quantity else (
            "Clarify the condition or intended state" if ambiguous_condition else "Confirm whether this uncertain claim is accurate")
        item = VerificationClarificationCandidate(
            id=_stable_id("clarification-candidate", entity_id, reason, source_quote),
            related_entity_ids=[entity_id], original_instruction=label,
            evidence=refs, reason=reason, missing_information=missing,
            priority="high" if essential else "normal", classification=classification)
        candidates[item.id] = item
        if classification != KnowledgeGapClass.ESSENTIAL:
            nonessential.append(entity_id)
    for gap in draft.unresolved_gaps:
        essential = bool(_ESSENTIAL.search(gap))
        classification = KnowledgeGapClass.ESSENTIAL if essential else KnowledgeGapClass.INFORMATIONAL
        candidate = VerificationClarificationCandidate(
            id=_stable_id("clarification-candidate", draft.id, gap), related_entity_ids=[],
            original_instruction=gap, evidence=[], reason="Extraction recorded an unresolved gap",
            missing_information=gap, priority="high" if essential else "low", classification=classification)
        candidates[candidate.id] = candidate
        if not essential:
            nonessential.append(candidate.id)
    return [candidates[key] for key in sorted(candidates)], sorted(set(nonessential))


def detect_knowledge_gaps(draft: DraftRecipe, issues: list[ValidationIssue] | None = None) -> list[VerificationClarificationCandidate]:
    """Expose evidence-linked clarification candidates without initiating clarification."""
    candidates, _ = _knowledge_gaps(draft, issues or [])
    return candidates


def _deduplicate(issues: Iterable[ValidationIssue]) -> list[ValidationIssue]:
    unique = {item.id: item for item in issues}
    return [unique[key] for key in sorted(unique)]


def _claim_audit(draft: DraftRecipe, evidence_issues: list[ValidationIssue],
                 quantity_claims: list[ClaimVerification], contradiction_claims: list[ClaimVerification]) -> list[ClaimVerification]:
    results = {item.entity_id + ":" + item.claim_type: item for item in [*quantity_claims, *contradiction_claims]}
    blocked = {entity for issue in evidence_issues for entity in issue.related_entity_ids}
    for ingredient in draft.ingredients:
        key = ingredient.id + ":quantity"
        if ingredient.id in blocked and key not in results:
            results[key] = ClaimVerification(entity_id=ingredient.id, claim_type="ingredient_identity",
                                             status=ClaimVerificationStatus.UNCERTAIN,
                                             evidence_ids=[ref.id for ref in ingredient.evidence],
                                             rationale="Evidence provenance could not be verified")
        elif key not in results:
            _, refs, provenance = _claim_text(draft, ingredient.id, ingredient.name)
            results[key] = ClaimVerification(entity_id=ingredient.id, claim_type="ingredient_identity",
                                             status=ClaimVerificationStatus.UNCERTAIN if provenance in {"inferred", "uncertain"} else ClaimVerificationStatus.SUPPORTED,
                                             evidence_ids=[ref.id for ref in refs],
                                             rationale="Lexical extraction provenance retained. This verifier does not infer semantic identity from images.")
    for action in draft.actions:
        key = action.id + ":action"
        if key not in results:
            _, refs, provenance = _claim_text(draft, action.id, action.instruction)
            results[key] = ClaimVerification(entity_id=action.id, claim_type="action",
                                             status=ClaimVerificationStatus.UNCERTAIN if provenance in {"inferred", "uncertain"} else ClaimVerificationStatus.SUPPORTED,
                                             evidence_ids=[ref.id for ref in refs],
                                             rationale="Action source annotation retained; no additional semantic interpretation was performed")
    return [results[key] for key in sorted(results)]


def _is_essential_issue(issue: ValidationIssue, draft: DraftRecipe) -> bool:
    if issue.kind == ValidationIssueKind.MISSING_EVIDENCE:
        return True
    if issue.kind == ValidationIssueKind.CONTRADICTION:
        return True
    if issue.kind == ValidationIssueKind.INVALID_STATE_TRANSITION:
        return "warning" not in issue.message.casefold()
    if issue.kind == ValidationIssueKind.UNSUPPORTED_QUANTITY:
        return any(entity_id in {item.id for item in draft.ingredients} for entity_id in issue.related_entity_ids)
    related = " ".join(issue.related_entity_ids)
    return bool(_ESSENTIAL.search(related + " " + issue.message))


def verify_draft(draft: DraftRecipe, graph: CookGraph | CookGraphBuildResult | None = None,
                 *, video_duration_seconds: float | None = None) -> VerificationOutcome:
    """Run all local deterministic checks and return a stable JSON-ready outcome."""
    graph_result = graph if isinstance(graph, CookGraphBuildResult) else None
    graph_value = graph_result.graph if graph_result else graph
    if graph_value is None:
        graph_result = build_cookgraph(draft)
        graph_value = graph_result.graph
    evidence_issues = verify_evidence(draft, video_duration_seconds=video_duration_seconds)
    quantity_issues, quantity_claims = validate_quantities(draft)
    contradiction_issues, contradiction_claims = detect_contradictions(draft)
    graph_issues = assess_graph_consistency(draft, graph_value)
    all_issues = _deduplicate([*evidence_issues, *quantity_issues, *contradiction_issues, *graph_issues])
    candidates, nonessential = _knowledge_gaps(draft, all_issues)
    readiness = assess_cooksync_readiness(draft, graph_value)
    fatal = any("source video" in issue.message.casefold() or "timestamp exceeds" in issue.message.casefold()
                or "conflicting provenance" in issue.message.casefold() for issue in evidence_issues)
    blockers = {issue.id for issue in all_issues if issue.severity == ValidationSeverity.ERROR and _is_essential_issue(issue, draft)}
    unresolved_essential = sorted(blockers)
    status = RecipeValidationStatus.REJECTED if fatal else (
        RecipeValidationStatus.NEEDS_CLARIFICATION if unresolved_essential else RecipeValidationStatus.VALIDATED)
    nonessential.extend(readiness_item.action_id for readiness_item in readiness if not readiness_item.ready)
    nonessential = sorted(set(nonessential))
    claims = _claim_audit(draft, evidence_issues, quantity_claims, contradiction_claims)
    content = {
        "draft": draft.model_dump(mode="json"), "graph": graph_value.model_dump(mode="json"),
        "issues": [item.model_dump(mode="json") for item in all_issues],
        "status": status.value, "duration": video_duration_seconds,
    }
    validation_id = _stable_id("validation", content)
    return VerificationOutcome(
        validation_id=validation_id, draft_recipe_id=draft.id, graph_id=graph_value.id,
        source_video_id=draft.source_video_id, status=status, issues=all_issues,
        claim_verifications=claims, essential_unresolved_issue_ids=unresolved_essential,
        nonessential_uncertainties=nonessential, clarification_candidates=candidates,
            cooksync_readiness=readiness, proposed_corrections=[])


def revalidate_draft(draft: DraftRecipe, graph: CookGraph | CookGraphBuildResult | None = None,
                     *, video_duration_seconds: float | None = None) -> VerificationOutcome:
    """Re-run checks after an external human revision. Never edits the draft."""
    return verify_draft(draft, graph, video_duration_seconds=video_duration_seconds)
