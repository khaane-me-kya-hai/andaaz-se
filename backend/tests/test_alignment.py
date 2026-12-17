"""Synthetic contracts only. No AWS responses or calls."""

import pytest

from app.processing.alignment import (
    AlignmentConfig, AlignmentError, align_events, align_results,
    interval_distance, interval_overlap, reassess_after_evidence,
)
from app.processing.transcription.service import TranscriptionResult
from app.processing.vision.models import VisionAnalysisResult, VisionObservation
from app.schemas import EvidenceReference, EvidenceSourceKind, SpeechEvent, VisualEvent


def speech(id="s1", text="Stir the onions", start=1.0, end=2.0, confidence=None):
    return SpeechEvent(id=id, start_seconds=start, end_seconds=end, original_text=text,
                       confidence=confidence, evidence=[EvidenceReference(id="audio-" + id,
                       source_kind=EvidenceSourceKind.SPEECH, source_id="video-1",
                       start_seconds=start, end_seconds=end, excerpt=text)])


def visual(id="v1", text="A hand stirs onions", time=2.0, confidence=None):
    return VisualEvent(id=id, start_seconds=time, end_seconds=time, description=text,
                       confidence=confidence, evidence=[EvidenceReference(id="frame-" + id,
                       source_kind=EvidenceSourceKind.VISUAL, source_id="video-1",
                       start_seconds=time, end_seconds=time, uri="s3://private/evidence/" + id)])


def test_interval_geometry_and_narration_lead_lag():
    assert interval_overlap(1, 3, 2, 4) == 1
    assert interval_distance(1, 2, 3, 4) == 1
    lead = align_events("video-1", [speech()], [visual(time=3)])
    lag = align_events("video-1", [speech(start=4, end=5)], [visual(time=3)])
    assert len(lead.matches) == len(lag.matches) == 1
    assert lead.aligned_events[0].evidence[1].start_seconds == 3


def test_one_to_many_and_many_to_one_with_stable_ids():
    s = speech(text="Stir and mix onions")
    v = [visual("v1", "Stir onions", 1.5), visual("v2", "Mix onions", 1.8)]
    a = align_events("video-1", [s], v)
    b = align_events("video-1", [s], list(reversed(v)))
    assert len(a.matches) == 2
    assert a.model_dump(mode="json") == b.model_dump(mode="json")
    assert a.aligned_events[0].visual_event_ids == ["v1", "v2"]
    many = align_events("video-1", [speech("s1", "stir onions"), speech("s2", "mix onions")], [visual(text="stir and mix onions")])
    assert len(many.aligned_events[0].speech_event_ids) == 2


def test_semantic_gate_preserves_unrelated_overlap_and_silent_inputs():
    result = align_events("video-1", [speech(text="Chop tomato")], [visual(text="A spoon is visible")])
    assert result.matches == []
    assert result.unmatched_speech_event_ids == ["s1"]
    assert result.unmatched_visual_event_ids == ["v1"]
    assert len(align_events("video-1", [], [visual()]).aligned_events) == 1
    assert len(align_events("video-1", [speech()], []).aligned_events) == 1


def test_conflicting_ingredient_and_unsupported_visual_quantity():
    contradiction = align_events("video-1", [speech(text="Add tomato")], [visual(text="Onion is added")])
    assert contradiction.matches == []
    assert contradiction.rejected_pairs[0].relationship == "contradictory"
    assert any("conflicting" in item.rationale for item in contradiction.sufficiency)
    quantity = align_events("video-1", [], [visual(text="2 cups of onion")])
    assert not quantity.sufficiency[0].sufficient
    assert "unsupported" in quantity.sufficiency[0].rationale


def test_hindi_hinglish_and_uncertain_vision():
    result = align_events("video-1", [speech(text="प्याज भूनो")], [visual(text="Pyaz being browned")])
    assert result.matches
    obs = VisionObservation(kind="gesture", description="Perhaps stirring", certainty="uncertain", confidence=0.3, supporting_frame_ids=["frame-v1"])
    uncertain = align_events("video-1", [speech()], [visual()], observations=[obs])
    assert uncertain.matches
    assert not uncertain.sufficiency[0].sufficient


def test_contract_integration_and_word_provenance():
    trans = TranscriptionResult(source_video_id="video-1", audio_sha256="hash", language="en-IN", job_name="mock", audio_s3_key="audio/key", result_s3_key="result/key", cache_hit=True, word_events=[speech("word", "Stir", 1, 1.2)], speech_events=[speech()])
    vis = VisionAnalysisResult(source_video_id="video-1", observations=[], visual_events=[visual()], frames_analyzed=1, request_count=0, cache_key="mock")
    result = align_results(trans, vis)
    assert result.matches
    assert {e.id for e in result.aligned_events[0].evidence} >= {"audio-s1", "audio-word", "frame-v1"}
    assert next(e.uri for e in result.aligned_events[0].evidence if e.id == "frame-v1") == "s3://private/evidence/v1"


def test_conflicting_source_rejected_and_retrieval_cap():
    bad = visual().model_copy(update={"evidence": [EvidenceReference(id="bad", source_kind="visual", source_id="other")]})
    with pytest.raises(AlignmentError):
        align_events("video-1", [speech()], [bad])
    result = align_events("video-1", [speech()], [])
    assert result.retrieval_recommendations[0].missing_evidence_type == "visual"
    assert result.retrieval_recommendations[0].start_seconds == 0
    updated = reassess_after_evidence(result, speech_events=[speech()], visual_events=[visual()], additional_attempts_used=2)
    assert updated.sufficiency[0].additional_attempts_used == 2
    assert updated.retrieval_recommendations == []
    with pytest.raises(AlignmentError):
        reassess_after_evidence(result, speech_events=[speech()], visual_events=[], additional_attempts_used=3)


def test_weight_validation():
    with pytest.raises(AlignmentError):
        align_events("video-1", [], [], config=AlignmentConfig(temporal_weight=0.1))


def test_unrelated_actions_are_unknown_and_remain_separate():
    result = align_events("video-1", [speech("s1", "Stir onion"), speech("s2", "Chop onion")],
                          [visual("v1", "Stir onion"), visual("v2", "Chop onion")])
    assert {(match.speech_event_id, match.visual_event_id) for match in result.matches} == {
        ("s1", "v1"), ("s2", "v2")}
    assert len(result.aligned_events) == 2
    assert all(pair.relationship == "unknown" for pair in result.rejected_pairs)


def test_visual_only_state_is_valid_and_unsupported_quantity_is_not():
    state = align_events("video-1", [], [visual(text="Onion is brown")])
    assert state.sufficiency[0].sufficient
    assert state.retrieval_recommendations == []
    quantity = align_events("video-1", [], [visual(text="2 cups of onion")])
    assert not quantity.sufficiency[0].sufficient
    assert quantity.retrieval_recommendations == []
    unsupported_speech = speech(text="Add 2 cups of onion").model_copy(update={"evidence": []})
    result = align_events("video-1", [unsupported_speech], [])
    assert any("unsupported quantity" in item.rationale for item in result.sufficiency)


def test_matching_semantics_outside_tolerance_stay_unmatched():
    result = align_events("video-1", [speech(start=1, end=2)], [visual(time=4.01)],
                          config=AlignmentConfig(tolerance_seconds=2))
    assert result.matches == []
    assert len(result.aligned_events) == 2
