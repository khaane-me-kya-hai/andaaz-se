"""Deterministic, evidence-preserving speech and vision alignment."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from typing import Literal, Sequence

from pydantic import Field

from app.processing.transcription.service import TranscriptionResult
from app.processing.vision.models import VisionAnalysisResult, VisionObservation
from app.schemas import (
    AlignedEvent, ContractId, ContractModel, EvidenceReference,
    EvidenceSufficiencyResult, MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS,
    SpeechEvent, VisualEvent,
)

from .vocabulary import (
    ACTIONS, INGREDIENTS, STATES, TOOLS, concepts, mentions_label, negated, object_labels, parse, tokens,
)


class AlignmentError(ValueError):
    """Invalid or conflicting alignment input."""


class AlignmentConfig(ContractModel):
    tolerance_seconds: float = Field(default=2.0, ge=0, le=30)
    temporal_weight: float = Field(default=0.35, ge=0, le=1)
    semantic_weight: float = Field(default=0.45, ge=0, le=1)
    evidence_weight: float = Field(default=0.20, ge=0, le=1)
    match_threshold: float = Field(default=0.48, ge=0, le=1)
    minimum_semantic_score: float = Field(default=0.25, ge=0, le=1)
    retrieval_window_seconds: float = Field(default=2.0, gt=0, le=30)


class MatchExplanation(ContractModel):
    speech_event_id: ContractId
    visual_event_id: ContractId
    relationship: Literal["compatible", "unknown", "contradictory"]
    temporal_score: float = Field(ge=0, le=1)
    semantic_score: float = Field(ge=0, le=1)
    evidence_score: float = Field(ge=0, le=1)
    score: float = Field(ge=0, le=1)
    reason: str


class RetrievalRecommendation(ContractModel):
    aligned_event_id: ContractId
    reason: str
    missing_evidence_type: Literal["visual", "speech", "clarification"]
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(ge=0)
    priority: Literal["high", "medium", "low"]


class AlignmentResult(ContractModel):
    source_video_id: ContractId
    aligned_events: list[AlignedEvent] = Field(default_factory=list)
    matches: list[MatchExplanation] = Field(default_factory=list)
    rejected_pairs: list[MatchExplanation] = Field(default_factory=list)
    unmatched_speech_event_ids: list[ContractId] = Field(default_factory=list)
    unmatched_visual_event_ids: list[ContractId] = Field(default_factory=list)
    sufficiency: list[EvidenceSufficiencyResult] = Field(default_factory=list)
    retrieval_recommendations: list[RetrievalRecommendation] = Field(default_factory=list)


def interval_overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def interval_distance(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, b_start - a_end, a_start - b_end)


def _visual_terms(event: VisualEvent) -> set[str]:
    terms = concepts(event.description)
    for obj in event.objects:
        terms.update(concepts(obj))
    if event.gesture and event.gesture.value in ACTIONS:
        terms.add(event.gesture.value)
    return terms


def _frame_distance(speech: SpeechEvent, visual: VisualEvent) -> float:
    # Two supporting images at the ends of a long span do not show its middle.
    points = [ref.start_seconds for ref in visual.evidence
              if ref.source_kind.value == "visual" and ref.start_seconds is not None
              and ref.end_seconds in (None, ref.start_seconds)]
    if points:
        return min(interval_distance(speech.start_seconds, speech.end_seconds, t, t) for t in points)
    return interval_distance(speech.start_seconds, speech.end_seconds, visual.start_seconds, visual.end_seconds)


def _dedup_evidence(items: Sequence[EvidenceReference]) -> list[EvidenceReference]:
    found: dict[str, EvidenceReference] = {}
    for item in items:
        existing = found.get(item.id)
        if existing is not None and existing != item:
            raise AlignmentError(f"Conflicting evidence reference ID: {item.id}")
        found[item.id] = item
    return list(found.values())


def _id(source: str, speech_ids: Sequence[str], visual_ids: Sequence[str]) -> str:
    payload = json.dumps([source, sorted(speech_ids), sorted(visual_ids)], separators=(",", ":"))
    return "aligned-" + hashlib.sha256(payload.encode()).hexdigest()[:24]


def _observation_labels(
    visual: Sequence[VisualEvent], observations: Sequence[VisionObservation],
) -> dict[str, tuple[tuple[str, ...], ...]]:
    # Bind a typed name to the exact description AND its real frame IDs.
    labels = {
        (obs.description, frozenset(obs.supporting_frame_ids)): object_labels(obs.description)
        for obs in observations
        if obs.kind in {"ingredient", "utensil"} and obs.certainty == "visible"
    }
    return {
        event.id: labels.get((event.description, frozenset(
            ref.id for ref in event.evidence if ref.source_kind.value == "visual"
        )), ())
        for event in visual
    }


_PARTIAL = "partial support: "


def _relationship(
    spoken: set[str], seen: set[str], *, uncertain: bool, negative: bool, unknown_target: bool,
    exact_label: bool, simultaneous: bool,
) -> tuple[str, float, str]:
    shared = spoken & seen
    foods = shared & INGREDIENTS
    actions = shared & ACTIONS
    if negative:
        return "unknown", 0.0, "negation prevents positive support"
    if spoken & ACTIONS and seen & ACTIONS and not actions:
        return "unknown", 0.0, "different actions do not establish support or contradiction"
    if spoken & INGREDIENTS and seen & INGREDIENTS and not foods:
        # Different foods can be present at the same time. Reserve conflict
        # for different targets of the same explicit action.
        if actions:
            return "contradictory", 0.0, "different named ingredients for the same action"
        return "unknown", 0.0, "different ingredients without a shared action"
    if ("raw" in spoken and "cooked" in seen) or ("cooked" in spoken and "raw" in seen):
        return "unknown", 0.0, "different preparation states"
    if actions and (spoken & INGREDIENTS) - foods and (seen & INGREDIENTS) - foods:
        return "unknown", 0.0, "partial ingredient overlap with different action targets"
    if not foods:
        if not uncertain and simultaneous:
            if exact_label and not (spoken | seen) & INGREDIENTS:
                return "compatible", 0.60, _PARTIAL + "literal object name in this observation"
            # The action is independently visible with an implement, but its
            # target may be obscured. Do not infer the food, duration or result.
            if (actions - {"pour", "heat", "cook"} and seen & TOOLS and not seen & INGREDIENTS
                    and spoken & INGREDIENTS and not ((spoken & TOOLS) - seen)):
                return "compatible", 0.60, _PARTIAL + "visible action with tool: " + ", ".join(sorted(actions))
        if unknown_target and (actions or shared & TOOLS):
            return "unknown", 0.0, "unrecognized narration cannot be linked by action or tool alone"
        if actions and spoken & INGREDIENTS:
            return "unknown", 0.0, "action lacks the named ingredient"
        if not actions and shared & TOOLS and not (spoken | seen) & (ACTIONS | INGREDIENTS):
            return "compatible", 0.42 if uncertain else 0.70, "shared utensil: " + ", ".join(sorted(shared & TOOLS))
        if shared & TOOLS and not actions:
            return "unknown", 0.0, "shared utensil alone cannot support a cooking step"
        if actions and not seen & INGREDIENTS and not spoken & INGREDIENTS and (spoken | seen) & TOOLS and not shared & TOOLS:
            return "unknown", 0.0, "action has no shared utensil or ingredient"
        if not actions or actions <= {"pour", "heat", "cook"}:
            return "unknown", 0.0, "no specific shared ingredient or action"
    anchors = foods | actions | (shared & STATES)
    score = min(1.0, 0.55 + 0.15 * len(anchors))
    return "compatible", score * (0.6 if uncertain else 1), "shared terms: " + ", ".join(sorted(anchors))


def _source_video_ok(source_video_id: str, speech: Sequence[SpeechEvent], visual: Sequence[VisualEvent]) -> None:
    for event in [*speech, *visual]:
        for ref in event.evidence:
            if ref.source_id != source_video_id:
                raise AlignmentError(f"Evidence {ref.id} points to another source video")


def align_events(
    source_video_id: ContractId,
    speech_events: Sequence[SpeechEvent],
    visual_events: Sequence[VisualEvent],
    *,
    word_events: Sequence[SpeechEvent] = (),
    observations: Sequence[VisionObservation] = (),
    config: AlignmentConfig | None = None,
) -> AlignmentResult:
    """Align intervals with semantic gates and retain all unmatched inputs."""
    cfg = config or AlignmentConfig()
    if not math.isclose(cfg.temporal_weight + cfg.semantic_weight + cfg.evidence_weight, 1.0, abs_tol=1e-9):
        raise AlignmentError("Alignment weights must sum to one")
    speech = sorted(speech_events, key=lambda e: (e.start_seconds, e.end_seconds, e.id))
    visual = sorted(visual_events, key=lambda e: (e.start_seconds, e.end_seconds, e.id))
    _source_video_ok(source_video_id, [*speech, *word_events], visual)
    if len({e.id for e in speech}) != len(speech) or len({e.id for e in visual}) != len(visual):
        raise AlignmentError("Duplicate event IDs")
    uncertain_frames = {frame_id for obs in observations if obs.certainty == "uncertain" for frame_id in obs.supporting_frame_ids}
    by_word = sorted(word_events, key=lambda e: (e.start_seconds, e.id))
    matches: list[MatchExplanation] = []
    rejected: list[MatchExplanation] = []
    candidates: dict[str, list[MatchExplanation]] = defaultdict(list)
    labels = _observation_labels(visual, observations)
    visual_terms = {v.id: _visual_terms(v) for v in visual}
    visual_negative = {v.id for v in visual if negated(v.description) or any(map(negated, v.objects))}
    # A forward window limits comparisons for long videos while retaining simultaneous matches.
    left = 0
    for s in speech:
        spoken, unknown_target = parse(s.original_text)
        negative = negated(s.original_text)
        words = tokens(s.original_text)
        while left < len(visual) and visual[left].end_seconds < s.start_seconds - cfg.tolerance_seconds:
            left += 1
        for i in range(left, len(visual)):
            v = visual[i]
            if v.start_seconds > s.end_seconds + cfg.tolerance_seconds:
                break
            if v.end_seconds < s.start_seconds - cfg.tolerance_seconds:
                continue
            distance = _frame_distance(s, v)
            if distance > cfg.tolerance_seconds:
                rejected.append(MatchExplanation(
                    speech_event_id=s.id, visual_event_id=v.id, relationship="unknown",
                    temporal_score=0, semantic_score=0, evidence_score=0, score=0,
                    reason="no supporting frame within temporal tolerance",
                ))
                continue
            temporal = 1.0 if distance == 0 else max(0.0, 1.0 - distance / max(cfg.tolerance_seconds, 1e-9))
            uncertain = any(ref.id in uncertain_frames for ref in v.evidence) or v.description.startswith("Uncertain observation:")
            relation, semantic, reason = _relationship(
                spoken, visual_terms[v.id], uncertain=uncertain,
                negative=negative or v.id in visual_negative, unknown_target=unknown_target,
                exact_label=mentions_label(words, labels[v.id]), simultaneous=distance == 0,
            )
            if relation == "compatible" and semantic < cfg.minimum_semantic_score:
                reason += "; below semantic threshold"
            if relation != "compatible" or semantic < cfg.minimum_semantic_score:
                rejected.append(MatchExplanation(speech_event_id=s.id, visual_event_id=v.id, relationship=relation, temporal_score=round(temporal, 6), semantic_score=semantic, evidence_score=0.0, score=0.0, reason=reason))
                continue
            quality = (0.5 if s.evidence else 0.25) + (0.5 if v.evidence else 0.25)
            source_confidence = min(s.confidence if s.confidence is not None else 0.5, v.confidence if v.confidence is not None else 0.5)
            score = round(min(1.0, cfg.temporal_weight * temporal + cfg.semantic_weight * semantic + cfg.evidence_weight * quality) * (0.6 + 0.4 * source_confidence), 6)
            if score < cfg.match_threshold:
                rejected.append(MatchExplanation(
                    speech_event_id=s.id, visual_event_id=v.id, relationship=relation,
                    temporal_score=round(temporal, 6), semantic_score=semantic, evidence_score=quality,
                    score=score, reason=reason + "; below match threshold",
                ))
                continue
            candidates[v.id].append(MatchExplanation(speech_event_id=s.id, visual_event_id=v.id, relationship=relation, temporal_score=round(temporal, 6), semantic_score=round(semantic, 6), evidence_score=quality, score=score, reason=f"{reason}; interval distance {distance:.3f}s; {'uncertain' if uncertain else 'visible'} visual evidence"))
    speech_by_id = {e.id: e for e in speech}
    visual_by_id = {e.id: e for e in visual}
    edges: dict[str, set[str]] = defaultdict(set)
    for vid, pairs in candidates.items():
        # A still object cannot tie consecutive instructions into a single
        # action. Keep only a unique nearest narration for static evidence.
        if len(pairs) > 1 and any(pair.reason.startswith(_PARTIAL) for pair in pairs):
            # A weak association must not merge multiple independent steps.
            strong = [pair for pair in pairs if not pair.reason.startswith(_PARTIAL)]
            for pair in pairs:
                if pair.reason.startswith(_PARTIAL):
                    rejected.append(pair.model_copy(update={
                        "relationship": "unknown", "reason": "ambiguous partial support",
                    }))
            pairs = strong
        if len(pairs) > 1 and not visual_terms[vid] & ACTIONS:
            nearest = max(pair.temporal_score for pair in pairs)
            tied = sum(pair.temporal_score == nearest for pair in pairs) > 1
            for pair in pairs:
                if tied or pair.temporal_score != nearest:
                    rejected.append(pair.model_copy(update={
                        "relationship": "unknown",
                        "reason": "ambiguous static observation" if tied else "closer narration for static observation",
                    }))
                    continue
                matches.append(pair)
        else:
            matches.extend(pairs)
    for pair in matches:
        edges[pair.speech_event_id].add(pair.visual_event_id)
    rejected.sort(key=lambda pair: (pair.speech_event_id, pair.visual_event_id))
    # Connected components express one-to-many and many-to-one relationships.
    adjacency: dict[str, set[str]] = defaultdict(set)
    for sid, vids in edges.items():
        for vid in vids:
            adjacency["s:" + sid].add("v:" + vid)
            adjacency["v:" + vid].add("s:" + sid)
    seen: set[str] = set()
    groups: list[tuple[list[str], list[str]]] = []
    for node in sorted(adjacency):
        if node in seen:
            continue
        stack = [node]
        group: set[str] = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            group.add(current)
            stack.extend(adjacency[current] - seen)
        groups.append((sorted(n[2:] for n in group if n.startswith("s:")), sorted(n[2:] for n in group if n.startswith("v:"))))
    matched_s = {sid for sids, _ in groups for sid in sids}
    matched_v = {vid for _, vids in groups for vid in vids}
    groups.extend(([s.id], []) for s in speech if s.id not in matched_s)
    groups.extend(([], [v.id]) for v in visual if v.id not in matched_v)
    aligned: list[AlignedEvent] = []
    for sids, vids in groups:
        source_events = [*(speech_by_id[sid] for sid in sids), *(visual_by_id[vid] for vid in vids)]
        start = min(e.start_seconds for e in source_events)
        end = max(e.end_seconds for e in source_events)
        supporting_words = [w for w in by_word if any(w.start_seconds >= speech_by_id[sid].start_seconds and w.end_seconds <= speech_by_id[sid].end_seconds for sid in sids)]
        evidence = _dedup_evidence([ref for e in [*source_events, *supporting_words] for ref in e.evidence])
        pair_scores = [m.score for m in matches if m.speech_event_id in sids and m.visual_event_id in vids]
        confidence = max(pair_scores) if pair_scores else min((e.confidence if e.confidence is not None else 0.5) for e in source_events)
        aligned.append(AlignedEvent(id=_id(source_video_id, sids, vids), start_seconds=start, end_seconds=end, speech_event_ids=sids, visual_event_ids=vids, evidence=evidence, confidence=round(confidence, 6)))
    aligned.sort(key=lambda e: (e.start_seconds, e.end_seconds, e.id))
    matches.sort(key=lambda m: (m.speech_event_id, m.visual_event_id))
    result = AlignmentResult(source_video_id=source_video_id, aligned_events=aligned, matches=matches, rejected_pairs=rejected, unmatched_speech_event_ids=[s.id for s in speech if s.id not in matched_s], unmatched_visual_event_ids=[v.id for v in visual if v.id not in matched_v])
    result.sufficiency, result.retrieval_recommendations = assess_evidence_sufficiency(result, speech_events=speech, visual_events=visual, observations=observations, config=cfg)
    return result


def align_results(transcription: TranscriptionResult, vision: VisionAnalysisResult, *, config: AlignmentConfig | None = None) -> AlignmentResult:
    if transcription.source_video_id != vision.source_video_id:
        raise AlignmentError("Transcription and vision source video IDs differ")
    return align_events(transcription.source_video_id, transcription.speech_events, vision.visual_events, word_events=transcription.word_events, observations=vision.observations, config=config)


def assess_evidence_sufficiency(result: AlignmentResult, *, speech_events: Sequence[SpeechEvent], visual_events: Sequence[VisualEvent], observations: Sequence[VisionObservation] = (), config: AlignmentConfig | None = None, additional_attempts_used: int = 0) -> tuple[list[EvidenceSufficiencyResult], list[RetrievalRecommendation]]:
    if not 0 <= additional_attempts_used <= MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS:
        raise AlignmentError("At most two additional retrieval attempts are supported")
    cfg = config or AlignmentConfig()
    speech = {e.id: e for e in speech_events}
    visual = {e.id: e for e in visual_events}
    uncertain_ids = {fid for o in observations if o.certainty == "uncertain" for fid in o.supporting_frame_ids}
    assessments: list[EvidenceSufficiencyResult] = []
    recommendations: list[RetrievalRecommendation] = []
    supported = defaultdict(set)
    partial = set()
    for match in result.matches:
        if match.reason.startswith(_PARTIAL):
            partial.add(match.speech_event_id)
            continue
        supported[match.speech_event_id].update(_visual_terms(visual[match.visual_event_id]))
    for event in result.aligned_events:
        text = " ".join(speech[sid].original_text for sid in event.speech_event_ids)
        vision_text = " ".join(visual[vid].description for vid in event.visual_event_ids)
        issues: list[tuple[str, str, str]] = []
        spoken = [concepts(speech[sid].original_text) for sid in event.speech_event_ids]
        if any(negated(speech[sid].original_text) for sid in event.speech_event_ids):
            issues.append(("negated narration requires review", "clarification", "high"))
        elif not event.visual_event_ids and any(terms & (ACTIONS | INGREDIENTS) for terms in spoken):
            issues.append(("missing visual evidence", "visual", "high"))
        elif event.visual_event_ids and any(
            (sid in partial and not supported[sid]) or (terms & (ACTIONS | INGREDIENTS | STATES)) - supported[sid]
            for sid, terms in zip(event.speech_event_ids, spoken, strict=True)
        ):
            issues.append(("partial visual support for narrated ingredients, states or actions", "visual", "high"))
        if not event.speech_event_ids and any(_visual_terms(visual[vid]) & ACTIONS for vid in event.visual_event_ids):
            issues.append(("missing narrated action", "speech", "medium"))
        if any(ref.id in uncertain_ids for ref in event.evidence) or "Uncertain observation:" in vision_text:
            issues.append(("uncertain visual or gesture identity", "visual", "medium"))
        if any(pair.relationship == "contradictory" and (pair.speech_event_id in event.speech_event_ids or pair.visual_event_id in event.visual_event_ids) for pair in result.rejected_pairs):
            issues.append(("conflicting speech and visual observations", "clarification", "high"))
        if re.search(r"\b\d+(?:\.\d+)?\s*(?:g|kg|ml|l|cup|cups|tsp|tbsp|grams?)\b", text.casefold()):
            if not event.evidence:
                issues.append(("unsupported quantity in speech", "clarification", "high"))
        if re.search(r"\b\d+(?:\.\d+)?\s*(?:g|kg|ml|l|cup|cups|tsp|tbsp|grams?)\b", vision_text.casefold()) and not event.speech_event_ids:
            issues.append(("unsupported visually inferred quantity", "clarification", "high"))
        if event.end_seconds - event.start_seconds > 10 and len([ref for ref in event.evidence if ref.source_kind.value == "visual"]) < 2 and event.speech_event_ids:
            issues.append(("insufficient temporal visual coverage", "visual", "medium"))
        sufficient = not issues
        rationale = "; ".join(reason for reason, _, _ in issues) if issues else "available evidence supports the stated event without requiring both modalities"
        assessments.append(EvidenceSufficiencyResult(id="sufficiency-" + event.id, sufficient=sufficient, rationale=rationale, confidence=event.confidence, evidence=event.evidence, additional_attempts_used=additional_attempts_used))
        if additional_attempts_used < MAX_ADDITIONAL_EVIDENCE_RETRIEVAL_ATTEMPTS:
            for reason, missing, priority in issues:
                if missing == "clarification":
                    continue
                recommendations.append(RetrievalRecommendation(aligned_event_id=event.id, reason=reason, missing_evidence_type=missing, start_seconds=max(0.0, event.start_seconds - cfg.retrieval_window_seconds), end_seconds=event.end_seconds + cfg.retrieval_window_seconds, priority=priority))
    return assessments, recommendations


def reassess_after_evidence(result: AlignmentResult, *, speech_events: Sequence[SpeechEvent], visual_events: Sequence[VisualEvent], word_events: Sequence[SpeechEvent] = (), observations: Sequence[VisionObservation] = (), additional_attempts_used: int = 1, config: AlignmentConfig | None = None) -> AlignmentResult:
    """Recompute alignment with newly supplied evidence without performing retrieval."""
    updated = align_events(result.source_video_id, speech_events, visual_events, word_events=word_events, observations=observations, config=config)
    updated.sufficiency, updated.retrieval_recommendations = assess_evidence_sufficiency(updated, speech_events=speech_events, visual_events=visual_events, observations=observations, config=config, additional_attempts_used=additional_attempts_used)
    return updated
