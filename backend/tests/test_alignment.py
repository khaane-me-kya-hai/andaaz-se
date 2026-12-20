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


@pytest.mark.parametrize("narration,description", [
    ("गाजर को ढक कर पकने देंगे।", "grated carrots in a pan"),
    ("अब काजू काटेंगे।", "cutting cashew nuts"),
    ("बादाम लंबाई में काटते हैं", "slicing almonds"),
    ("इलायची छीलकर कूट लेंगे", "crushing cardamom pods"),
    ("आलू छीलें", "peeling potatoes"),
    ("लहसुन काटिए", "chopping garlic cloves"),
    ("पानी उबालेंगे", "boiling water"),
    ("कढ़ाई में जीरा डालें", "adding cumin seeds to a pan"),
    ("दूध डालकर मिलाएँ", "mixing milk"),
    ("adrak kaatenge", "slicing ginger"),
    ("haldi daalo", "turmeric added"),
    ("PALAK ko wash karo", "washing spinach"),
    ("ghee daalenge", "pouring clarified butter"),
    ("bhindi kaato", "cutting okra"),
    ("mix dahi", "mixing yogurt"),
    ("आटे को गूंधेंगे", "kneading wheat flour"),
    ("चावल छान लें", "draining rice"),
    ("पत्ता गोभी काटें", "slicing cabbage"),
    ("तेल में पनीर तलेंगे", "frying paneer in oil"),
    ("चाय उबालें", "tea boiling"),
    ("whisk eggs", "whisking an egg"),
    ("grate cheese", "grating cheese"),
    ("soak chickpeas", "soaking chana"),
    ("roll the dough", "rolling dough"),
    ("melted chocolate", "chocolate in a bowl"),
    ("cook pasta", "pasta in a pot"),
    ("कुकर", "pressure cooker"),
    ("कद्दूकस की गाजर", "grated carrot"),
])
def test_multilingual_support(narration, description):
    result = align_events("video-1", [speech(text=narration)], [visual(text=description)])
    assert len(result.matches) == 1
    assert len(result.aligned_events) == 1
    assert result.aligned_events[0].evidence[0].excerpt == narration


@pytest.mark.parametrize("narration,description", [
    ("नमक मत डालो", "adding salt"),
    ("पानी नहीं डालेंगे", "pour water"),
    ("don't add sugar", "adding sugar"),
    ("add sugar", "no sugar visible"),
    ("cut potatoes", "cutting sweet potatoes"),
    ("add milk", "pouring coconut milk"),
    ("mix flour", "mixing gram flour"),
    ("kali mirch daalo", "adding chilli"),
    ("कटोरी में बादाम", "glass bowl of sugar"),
    ("heat the pan", "carrots in a pan"),
    ("chop carrots", "boiling carrots"),
    ("raw chicken", "cooked chicken"),
    ("add salt to rice", "adding sugar to rice"),
    ("chop onion", "chopping something"),
    ("add saffron", "add something"),
    ("आलू काटेंगे", "cutting almonds"),
    ("cutlet", "cutting"),
    ("pantry", "pan"),
    ("oil", "boiling"),
    ("butter", "clarified butter"),
    ("unrecognized narration", "green bowl"),
    ("stir", "chopped onion"),
])
def test_do_not_force_a_match(narration, description):
    result = align_events("video-1", [speech(text=narration)], [visual(text=description)])
    assert not result.matches
    assert len(result.aligned_events) == 2
    assert result.rejected_pairs[0].reason


def test_actual_frames_not_span_and_below_threshold_diagnostics():
    first = visual(time=1)
    wide = first.model_copy(update={"end_seconds": 20, "evidence": first.evidence + visual("end", time=20).evidence})
    result = align_events("video-1", [speech(start=9, end=10)], [wide])
    assert not result.matches
    assert "no supporting frame" in result.rejected_pairs[0].reason
    low = align_events("video-1", [speech()], [visual(time=3.95)], config=AlignmentConfig(match_threshold=0.95))
    assert not low.matches
    assert "below match threshold" in low.rejected_pairs[0].reason


def test_ingredient_link_is_not_action_confirmation_and_retrieval_is_bounded():
    s = speech(text="गाजर ढक कर पकने देंगे")
    v = visual(text="grated carrots")
    result = align_events("video-1", [s], [v])
    assert result.matches and not result.sufficiency[0].sufficient
    assert "partial" in result.retrieval_recommendations[0].reason
    updated = reassess_after_evidence(result, speech_events=[s], visual_events=[v], additional_attempts_used=2)
    assert not updated.retrieval_recommendations and not updated.sufficiency[0].sufficient


def test_replay_uses_saved_contracts_and_refuses_to_replace_files(tmp_path, monkeypatch, capsys):
    import json
    import sys
    from scripts import recipealign_replay

    t = TranscriptionResult(source_video_id="video-1", audio_sha256="hash", language="hi-IN",
                            job_name="mock", audio_s3_key="audio/key", result_s3_key="result/key",
                            cache_hit=True, speech_events=[speech(text="बादाम काटेंगे")])
    v = VisionAnalysisResult(source_video_id="video-1", visual_events=[visual(text="cutting almonds")],
                             frames_analyzed=1, request_count=1, cache_key="mock")
    transcript, vision, out = (tmp_path / name for name in ["speech.json", "vision.json", "new.json"])
    transcript.write_text(json.dumps({"status": "transcription_succeeded", "transcription": t.model_dump(mode="json")}))
    vision.write_text(v.model_dump_json(), encoding="utf-8")
    argv = ["replay", "--transcript", str(transcript), "--vision", str(vision), "--video-id", "video-1"]
    monkeypatch.setattr(sys, "argv", argv + ["--output", str(out)])
    assert recipealign_replay.main() == 0
    assert len(json.loads(out.read_text(encoding="utf-8"))["matches"]) == 1
    summary = capsys.readouterr().out
    assert "Matches=1" in summary and "s3://" not in summary and "बादाम" not in summary
    with pytest.raises(SystemExit, match="2"):
        recipealign_replay.main()
    monkeypatch.setattr(sys, "argv", argv[:-1] + ["other-source"])
    with pytest.raises(SystemExit, match="2"):
        recipealign_replay.main()


def test_static_food_does_not_bridge_distinct_actions():
    steps = [speech("one", "chop carrots", 1, 2), speech("two", "fry carrots", 3, 4)]
    tied = align_events("video-1", steps, [visual(text="carrots", time=2.5)])
    assert not tied.matches and len(tied.aligned_events) == 3
    assert all("ambiguous" in pair.reason for pair in tied.rejected_pairs)
    nearer = align_events("video-1", steps, [visual(text="carrots", time=3)])
    assert [m.speech_event_id for m in nearer.matches] == ["two"]
    assert nearer.unmatched_speech_event_ids == ["one"]
    assert all(not item.sufficient for item in nearer.sufficiency)


def test_unknown_action_target_is_not_confirmed_by_shared_pan_or_wrong_tool():
    result = align_events("video-1", [speech(text="stir in a bowl")], [visual(text="stir in a pan")])
    assert not result.matches


def test_multilingual_partial_link_reassesses_new_frames_and_preserves_identity():
    s = speech(text="काजू काटेंगे")
    first = visual("nuts", "cashews")
    start = align_events("video-1", [s], [first])
    assert not start.sufficiency[0].sufficient
    additional = visual("cut", "slicing cashew nuts", time=1.5)
    after = reassess_after_evidence(start, speech_events=[s], visual_events=[first, additional])
    assert after.sufficiency[0].sufficient
    assert {ref.id for ref in after.aligned_events[0].evidence} == {"audio-s1", "frame-nuts", "frame-cut"}
    assert not after.retrieval_recommendations


def test_shared_verb_cannot_hide_unknown_foods_but_clear_pronouns_still_work():
    for text in ("chop kohlrabi", "chop turnip"):
        assert not align_events("video-1", [speech(text=text)], [visual(text="chopping rutabaga")]).matches
    assert align_events("video-1", [speech(text="इन्हें काटेंगे")], [visual(text="chopping nuts")]).matches


def test_occluded_target_can_link_to_simultaneous_tool_action_but_is_not_verified():
    narration = speech(text="अब हम सब्जी और आलू को ढक कर दस मिनट पकने देंगे", start=5.38, end=9.64)
    lid = visual(text="metal lid covering the pan", time=6)
    result = align_events("video-1", [narration], [lid])
    assert len(result.matches) == 1
    assert "partial support" in result.matches[0].reason
    assert not result.sufficiency[0].sufficient
    assert result.retrieval_recommendations[0].missing_evidence_type == "visual"
    for text in ("metal lid on the pan", "lid covering chicken in a pan", "pan"):
        assert not align_events("video-1", [narration], [visual(text=text, time=6)]).matches
    assert not align_events("video-1", [narration], [visual(text=lid.description, time=5)]).matches


@pytest.mark.parametrize("kind,name,utterance", [
    ("ingredient", "Quinoa (किनोआ)", "अब किनोआ डालें"),
    ("ingredient", "சிறுதானியம்", "சிறுதானியம்"),
    ("ingredient", "Crème fraîche", "add crème fraîche"),
    ("ingredient", "Kohlrabi", "chop kohlrabi"),
    ("utensil", "Mandoline", "use the mandoline"),
    ("utensil", "Stone grinder", "use the stone grinder"),
])
def test_event_local_names_can_link_unlisted_objects_without_global_learning(kind, name, utterance):
    obj = VisionObservation(kind=kind, description=name, supporting_frame_ids=["frame-v1"],
                            confidence=.9, certainty="visible")
    s = speech(text=utterance)
    v = visual(text=name)
    r = align_events("video-1", [s], [v], observations=[obj])
    assert r.matches and not r.sufficiency[0].sufficient
    assert not align_events("video-1", [s], [v]).matches
    assert not align_events("video-1", [s], [v], observations=[obj.model_copy(
        update={"supporting_frame_ids": ["unrelated"]})]).matches
    assert not align_events("video-1", [s], [v], observations=[obj.model_copy(
        update={"certainty": "uncertain"})]).matches
    assert not align_events("video-1", [speech(text="do not " + utterance)], [v], observations=[obj]).matches


def test_local_name_does_not_match_substrings_or_connect_unrelated_steps():
    name = "Stone grinder"
    obj = VisionObservation(kind="utensil", description=name, supporting_frame_ids=["frame-v1"],
                            confidence=.9, certainty="visible")
    for text in ["grinder", "stone grinders", "stone"]:
        assert not align_events("video-1", [speech(text=text)], [visual(text=name)], observations=[obj]).matches


def test_uncertainty_is_local_to_observation_not_shared_frame():
    a = visual("v1", "Onion", time=1.5, confidence=.95)
    b = visual("v2", "Uncertain observation: obscured pan", time=1.5, confidence=.4)
    b.evidence = a.evidence
    observations = [
        VisionObservation(kind="ingredient", description="Onion", certainty="visible", confidence=.95,
                          supporting_frame_ids=["frame-v1"]),
        VisionObservation(kind="utensil", description="obscured pan", certainty="uncertain", confidence=.4,
                          supporting_frame_ids=["frame-v1"]),
    ]
    result = align_events("video-1", [], [a, b], observations=observations)
    assessment = {group.visual_event_ids[0]: item for group, item in zip(result.aligned_events, result.sufficiency)}
    assert assessment["v1"].sufficient
    assert not assessment["v2"].sufficient
