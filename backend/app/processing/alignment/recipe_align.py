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


_TERMS: dict[str, set[str]] = {
    "stir": {"stir", "stirring", "saute", "bhuno", "bhune", "भून", "भूनो", "चलाओ", "hilao"},
    "pour": {"pour", "add", "daalo", "dalo", "डालो", "डालें", "उंडेल"},
    "sprinkle": {"sprinkle", "छिड़क", "chhidko", "chhidak"},
    "knead": {"knead", "गूंध", "gundho", "goondho"},
    "mix": {"mix", "मिलाओ", "milao", "mixing"},
    "chop": {"chop", "cut", "काट", "kaato", "kato"},
    "flip": {"flip", "पलटो", "palto"},
    "onion": {"onion", "onions", "pyaz", "pyaaz", "प्याज", "प्याज़"},
    "tomato": {"tomato", "tomatoes", "tamatar", "टमाटर"},
    "oil": {"oil", "tel", "तेल"},
    "salt": {"salt", "namak", "नमक"},
    "water": {"water", "pani", "paani", "पानी"},
    "flour": {"flour", "atta", "aata", "आटा"},
    "pan": {"pan", "kadhai", "kadai", "कढ़ाई", "पैन"},
    "spoon": {"spoon", "chammach", "चम्मच"},
    "bowl": {"bowl", "कटोरा", "katora"},
    "brown": {"brown", "browned", "भूरा", "bhura"},
    "chopped": {"chopped", "कटा", "kata"},
    "soft": {"soft", "नरम", "naram"},
}
_ACTIONS = {"stir", "pour", "sprinkle", "knead", "mix", "chop", "flip"}
_INGREDIENTS = {"onion", "tomato", "oil", "salt", "water", "flour"}
_NEGATION = {"no", "not", "without", "नहीं", "nahi", "nahin"}


def interval_overlap(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, min(a_end, b_end) - max(a_start, b_start))


def interval_distance(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    return max(0.0, b_start - a_end, a_start - b_end)


def _terms(text: str) -> set[str]:
    words = set(re.findall(r"[\w\u0900-\u097f]+", text.casefold()))
    return {name for name, variants in _TERMS.items() if words & variants}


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


def _relationship(speech: SpeechEvent, visual: VisualEvent, uncertain: bool) -> tuple[str, float, str]:
    speech_terms = _terms(speech.original_text)
    visual_terms = _terms(visual.description + " " + " ".join(visual.objects))
    if visual.gesture:
        visual_terms.add(visual.gesture.value)
    shared = speech_terms & visual_terms
    incompatible_ingredients = bool(speech_terms & _INGREDIENTS and visual_terms & _INGREDIENTS and not shared & _INGREDIENTS)
    unrelated_actions = bool(speech_terms & _ACTIONS and visual_terms & _ACTIONS and not shared & _ACTIONS)
    negated = bool(set(re.findall(r"[\w\u0900-\u097f]+", speech.original_text.casefold())) & _NEGATION)
    if unrelated_actions:
        return "unknown", 0.0, "different actions do not establish support or contradiction"
    if incompatible_ingredients or (negated and shared):
        return "contradictory", 0.0, "conflicting ingredient or negation terms"
    if shared:
        score = min(1.0, 0.55 + 0.15 * len(shared))
        if uncertain:
            score *= 0.6
        return "compatible", score, "shared terms: " + ", ".join(sorted(shared))
    return "unknown", 0.0, "no shared supported cooking term"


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
    edges: dict[str, set[str]] = defaultdict(set)
    # A forward window limits comparisons for long videos while retaining simultaneous matches.
    left = 0
    for s in speech:
        while left < len(visual) and visual[left].end_seconds < s.start_seconds - cfg.tolerance_seconds:
            left += 1
        for v in visual[left:]:
            if v.start_seconds > s.end_seconds + cfg.tolerance_seconds:
                break
            distance = interval_distance(s.start_seconds, s.end_seconds, v.start_seconds, v.end_seconds)
            temporal = 1.0 if distance == 0 else max(0.0, 1.0 - distance / max(cfg.tolerance_seconds, 1e-9))
            uncertain = any(ref.id in uncertain_frames for ref in v.evidence) or v.description.startswith("Uncertain observation:")
            relation, semantic, reason = _relationship(s, v, uncertain)
            if relation != "compatible" or semantic < cfg.minimum_semantic_score:
                rejected.append(MatchExplanation(speech_event_id=s.id, visual_event_id=v.id, relationship=relation, temporal_score=round(temporal, 6), semantic_score=semantic, evidence_score=0.0, score=0.0, reason=reason))
                continue
            quality = (0.5 if s.evidence else 0.25) + (0.5 if v.evidence else 0.25)
            source_confidence = min(s.confidence if s.confidence is not None else 0.5, v.confidence if v.confidence is not None else 0.5)
            score = round(min(1.0, cfg.temporal_weight * temporal + cfg.semantic_weight * semantic + cfg.evidence_weight * quality) * (0.6 + 0.4 * source_confidence), 6)
            if score < cfg.match_threshold:
                continue
            edges[s.id].add(v.id)
            matches.append(MatchExplanation(speech_event_id=s.id, visual_event_id=v.id, relationship=relation, temporal_score=round(temporal, 6), semantic_score=round(semantic, 6), evidence_score=quality, score=score, reason=f"{reason}; interval distance {distance:.3f}s; {'uncertain' if uncertain else 'visible'} visual evidence"))
    speech_by_id = {e.id: e for e in speech}
    visual_by_id = {e.id: e for e in visual}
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
    for event in result.aligned_events:
        text = " ".join(speech[sid].original_text for sid in event.speech_event_ids)
        vision_text = " ".join(visual[vid].description for vid in event.visual_event_ids)
        issues: list[tuple[str, str, str]] = []
        if event.speech_event_ids and not event.visual_event_ids and _terms(text) & (_ACTIONS | _INGREDIENTS):
            issues.append(("missing visual evidence", "visual", "high"))
        if event.visual_event_ids and not event.speech_event_ids and _terms(vision_text) & _ACTIONS:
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
