"""Strands SDK execution with a fake Bedrock client; no AWS calls."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from strands.models import BedrockModel

from app.core.config import Settings
from app.processing.alignment import align_results
from app.processing.alignment import align_events
from app.processing.evidence import ClarificationCandidate, EvidenceRetrievalConfig, EvidenceRetrievalOutcome, run_adaptive_retrieval
from app.processing.extraction import (
    ExtractionAccessBlockedError, ExtractionBudgetError, ExtractionConfig,
    ExtractionResponseError, StrandsExtractionService,
)
from app.processing.transcription.service import TranscriptionResult
from app.processing.vision.models import VisionAnalysisResult
from app.processing.vision import VisionService
from app.processing.sampling import SamplingResult, SamplingStatistics
from app.schemas import EvidenceReference, GestureKind, SpeechEvent, VisualEvent


def _inputs():
    narration = "Add thoda sa onion. Stir onion then add milk when brown. Meanwhile stir onion and add milk. Taste is right. Use 2 cups milk. Add andaaz se oil."
    speech = SpeechEvent(id="speech-1", start_seconds=1, end_seconds=4, original_text=narration,
                         language="hi-IN", evidence=[EvidenceReference(id="audio-1", source_kind="speech",
                         source_id="video-1", start_seconds=1, end_seconds=4, excerpt=narration)])
    word = SpeechEvent(id="word-1", start_seconds=1, end_seconds=1.5, original_text="thoda sa",
                       language="hi-IN", evidence=[EvidenceReference(id="word-ref", source_kind="speech",
                       source_id="video-1", start_seconds=1, end_seconds=1.5, excerpt="thoda sa")])
    visual = VisualEvent(id="visual-1", start_seconds=3, end_seconds=3,
                         description="Stir onion until brown", evidence=[EvidenceReference(
                             id="frame-1", source_kind="visual", source_id="video-1",
                             start_seconds=3, end_seconds=3, uri="frame.jpg")])
    transcription = TranscriptionResult(source_video_id="video-1", audio_sha256="mock", language="hi-IN",
                                        job_name="mock", audio_s3_key="audio/mock", result_s3_key="result/mock",
                                        cache_hit=True, speech_events=[speech], word_events=[word])
    vision = VisionAnalysisResult(source_video_id="video-1", visual_events=[visual], frames_analyzed=1,
                                  request_count=0, cache_key="mock")
    return transcription, vision, align_results(transcription, vision)


def _payload():
    return {
        "name": "Onion dish", "name_evidence_ids": ["audio-1"], "name_source_quote": "onion",
        "ingredients": [{"id": "onion", "name": "onion", "quantity": {"qualifier": "unknown",
                         "source_text": "thoda sa"}, "evidence_ids": ["audio-1"],
                         "source_quote": "thoda sa onion", "provenance": "narrated"},
                        {"id": "milk", "name": "milk", "quantity": {"qualifier": "unknown"},
                         "evidence_ids": ["audio-1"], "source_quote": "milk", "provenance": "narrated"}],
        "states": [{"id": "brown-onion", "ingredient_id": "onion", "label": "brown",
                    "evidence_ids": ["frame-1"], "source_quote": "brown",
                    "provenance": "observed", "observable": True}],
        "actions": [{"id": "stir", "instruction": "Stir onion", "ingredient_ids": ["onion"],
                     "output_state_ids": ["brown-onion"], "confidence": 0.8,
                     "evidence_ids": ["audio-1", "frame-1"], "source_quote": "Stir onion",
                     "provenance": "narrated"},
                    {"id": "add-milk", "instruction": "Add milk", "ingredient_ids": ["milk"],
                     "input_state_ids": ["brown-onion"], "depends_on_action_ids": ["stir"],
                     "condition": "when brown", "confidence": 0.8,
                     "evidence_ids": ["audio-1"], "source_quote": "then add milk when brown",
                     "provenance": "narrated"}],
        "checkpoints": [{"action_id": "stir", "description": "Onion is brown",
                         "expected_result_state_id": "brown-onion", "permitted_next_action_ids": ["add-milk"],
                         "observable": True, "requires_user_confirmation": False, "confidence": 0.7,
                         "evidence_ids": ["audio-1", "frame-1"],
                         "source_quote": "then add milk when brown", "provenance": "narrated"}],
        "unresolved_gaps": ["Exact onion quantity is unknown"],
    }


class FakeBedrockClient:
    class Meta:
        region_name = "ap-southeast-2"

    meta = Meta()

    def __init__(self, payload=None, error=None):
        self.payload = payload if payload is not None else _payload()
        self.error = error
        self.calls = []

    def converse(self, **request):
        self.calls.append(request)
        if self.error:
            raise self.error
        name = request["toolConfig"]["tools"][0]["toolSpec"]["name"]
        return {"output": {"message": {"role": "assistant", "content": [
            {"toolUse": {"toolUseId": "tool-1", "name": name, "input": self.payload}}]}},
            "stopReason": "tool_use", "usage": {"inputTokens": 250, "outputTokens": 200,
                                                 "totalTokens": 450}, "metrics": {"latencyMs": 1}}


class FakeSession:
    region_name = "ap-southeast-2"

    def __init__(self, client):
        self.bedrock = client

    def client(self, service_name, **kwargs):
        assert service_name == "bedrock-runtime"
        return self.bedrock


def _service(tmp_path: Path, payload=None, error=None, limits=None):
    client = FakeBedrockClient(payload, error)
    model = BedrockModel(boto_session=FakeSession(client), model_id="amazon.nova-lite-v1:0",
                         streaming=False, max_tokens=1200, temperature=0)
    service = StrandsExtractionService(config=Settings(aws_bedrock_model_id="amazon.nova-lite-v1:0",
                                                       aws_bedrock_profile=None), model=model,
                                       limits=limits, cache_dir=tmp_path / "cache")
    return service, client


def test_strands_sdk_structured_draft_and_cache(tmp_path):
    service, client = _service(tmp_path)
    trans, vision, alignment = _inputs()
    first = service.extract(trans, vision, alignment)
    second = service.extract(trans, vision, alignment)
    assert first.model_invocations == 1
    assert (first.input_tokens, first.output_tokens) == (250, 200)
    assert first.draft.ingredients[0].quantity.qualifier == "unknown"
    assert first.draft.ingredients[0].quantity.source_text == "thoda sa"
    assert first.draft.actions[1].depends_on_action_ids == ["stir"]
    assert first.draft.checkpoints[0].permitted_next_action_ids == ["add-milk"]
    assert first.draft.actions[0].start_seconds == 1
    assert first.draft.actions[0].end_seconds == 4
    assert {ref.id for ref in first.draft.evidence} >= {"audio-1", "word-ref", "frame-1"}
    assert first.draft.original_speech_events[0].language == "hi-IN"
    assert len(client.calls) == 1
    assert second.cache_hit and second.model_invocations == 0
    assert second.draft == first.draft
    assert first.model_validate_json(first.model_dump_json()) == first


@pytest.mark.parametrize("change", [
    lambda p: p["ingredients"][0].update(evidence_ids=["invented-id"]),
    lambda p: p["ingredients"][0].update(source_quote="a fictional ingredient"),
    lambda p: p["actions"][1].update(ingredient_ids=["missing"]),
    lambda p: p["actions"][1].update(condition="when sizzling"),
    lambda p: p["checkpoints"][0].update(permitted_next_action_ids=["missing"]),
])
def test_invalid_evidence_and_references_rejected(tmp_path, change):
    payload = _payload()
    change(payload)
    service, _ = _service(tmp_path, payload)
    with pytest.raises(ExtractionResponseError):
        service.extract(*_inputs())


def test_unsupported_measurement_and_visual_only_quantity_rejected(tmp_path):
    payload = _payload()
    payload["ingredients"][0]["quantity"] = {"qualifier": "exact", "amount": 2, "unit": "cups"}
    service, _ = _service(tmp_path, payload)
    with pytest.raises(ExtractionResponseError, match="Quantity"):
        service.extract(*_inputs())
    payload = _payload()
    payload["ingredients"][0].update(evidence_ids=["frame-1"], source_quote="onion",
                                     provenance="observed", quantity={"qualifier": "exact", "amount": 2})
    service, _ = _service(tmp_path / "other", payload)
    with pytest.raises(ExtractionResponseError, match="require narrated"):
        service.extract(*_inputs())


def test_empty_or_malformed_output_fails(tmp_path):
    payload = _payload()
    payload["actions"] = []
    service, _ = _service(tmp_path, payload)
    with pytest.raises(ExtractionResponseError, match="at least one"):
        service.extract(*_inputs())
    payload = _payload()
    payload["ingredients"][0]["quantity"] = {"qualifier": "exact"}
    service, _ = _service(tmp_path / "invalid", payload,
                           limits=ExtractionConfig(max_invocations=1))
    with pytest.raises((ExtractionBudgetError, ExtractionResponseError)):
        service.extract(*_inputs())


def test_input_budget_prevents_model_invocation(tmp_path):
    service, client = _service(tmp_path, limits=ExtractionConfig(max_input_chars=1000))
    with pytest.raises(ExtractionBudgetError):
        service.extract(*_inputs())
    assert client.calls == []


def test_bedrock_access_blocker_is_explicit(tmp_path):
    error = ClientError({"Error": {"Code": "ValidationException", "Message": "Operation not allowed"}}, "Converse")
    service, _ = _service(tmp_path, error=error)
    with pytest.raises(ExtractionAccessBlockedError, match="Operation not allowed"):
        service.extract(*_inputs())


def test_supported_numeric_hinglish_parallel_and_unobservable_checkpoint(tmp_path):
    payload = _payload()
    payload["ingredients"][1].update(quantity={"qualifier": "exact", "amount": 2, "unit": "cups",
                                              "source_text": "2 cups milk"}, source_quote="2 cups milk")
    payload["actions"][0].update(parallel_group_id="parallel-1", source_quote="Meanwhile stir onion")
    payload["actions"][1].update(parallel_group_id="parallel-1", depends_on_action_ids=[],
                                 condition=None, source_quote="Meanwhile stir onion and add milk")
    payload["checkpoints"].append({"action_id": "stir", "description": "Taste is right",
                                   "observable": False, "requires_user_confirmation": True,
                                   "confidence": 0.5, "evidence_ids": ["audio-1"],
                                   "source_quote": "Taste is right", "provenance": "narrated"})
    service, _ = _service(tmp_path, payload)
    result = service.extract(*_inputs())
    assert result.draft.ingredients[1].quantity.amount == 2
    assert all(action.parallel_group_id == "parallel-1" for action in result.draft.actions)
    assert not result.draft.checkpoints[1].observable
    assert result.draft.checkpoints[1].requires_user_confirmation


def test_qualitative_approximate_quantity_keeps_source_words(tmp_path):
    payload = _payload()
    payload["ingredients"].append({"id": "oil", "name": "oil",
                                   "quantity": {"qualifier": "approximate", "source_text": "andaaz se"},
                                   "evidence_ids": ["audio-1"], "source_quote": "andaaz se oil",
                                   "provenance": "narrated"})
    service, _ = _service(tmp_path, payload)
    ingredient = service.extract(*_inputs()).draft.ingredients[-1]
    assert ingredient.quantity.amount is None
    assert ingredient.quantity.source_text == "andaaz se"


def test_bedrock_auth_uses_independent_profile_and_temporary_role(monkeypatch, tmp_path):
    from app.processing.extraction import service as extraction_service

    calls = []

    class Sts:
        def assume_role(self, **request):
            calls.append(("assume_role", request))
            return {"Credentials": {"AccessKeyId": "fake-temporary-id",
                                    "SecretAccessKey": "fake-temporary-secret",
                                    "SessionToken": "fake-temporary-token"}}

    class Session:
        region_name = "ap-southeast-2"

        def __init__(self, **kwargs):
            calls.append(("session", kwargs))

        def client(self, service_name, **kwargs):
            calls.append(("client", service_name, kwargs))
            return Sts() if service_name == "sts" else FakeBedrockClient()

    monkeypatch.setattr(extraction_service.boto3, "Session", Session)
    service = StrandsExtractionService(config=Settings(
        aws_profile="s3-only", aws_bedrock_profile="bedrock-only",
        aws_bedrock_region="ap-southeast-2",
        aws_bedrock_role_arn="arn:aws:iam::123456789012:role/ApprovedExtractionRole",
        aws_bedrock_role_external_id="approved-external-id",
        aws_bedrock_model_id="amazon.nova-lite-v1:0"), cache_dir=tmp_path)
    model = service._bedrock_model()
    assert isinstance(model, BedrockModel)
    assert model.get_config()["model_id"] == "amazon.nova-lite-v1:0"
    assert calls[0] == ("session", {"profile_name": "bedrock-only", "region_name": "ap-southeast-2"})
    assert calls[2][1]["RoleArn"].endswith("ApprovedExtractionRole")
    assert calls[3][1]["aws_session_token"] == "fake-temporary-token"


def test_uncertain_checkpoint_requires_confirmation(tmp_path):
    payload = _payload()
    payload["checkpoints"][0].update(provenance="uncertain", requires_user_confirmation=False)
    service, _ = _service(tmp_path, payload)
    with pytest.raises(ExtractionResponseError, match="requires confirmation"):
        service.extract(*_inputs())


def test_invented_temperature_and_visual_taste_are_rejected(tmp_path):
    payload = _payload()
    payload["actions"][0]["instruction"] = "Stir onion at 100 C for 10 minutes"
    service, _ = _service(tmp_path, payload)
    with pytest.raises(ExtractionResponseError, match="instruction is absent"):
        service.extract(*_inputs())
    payload = _payload()
    payload["checkpoints"][0]["description"] = "Taste is right"
    service, _ = _service(tmp_path / "taste", payload)
    with pytest.raises(ExtractionResponseError, match="cannot be visually observed"):
        service.extract(*_inputs())


def test_technique_and_gesture_require_source_support(tmp_path):
    trans, vision, alignment = _inputs()
    payload = _payload()
    payload["actions"][0]["technique"] = "Stir"
    payload["actions"][0]["gesture"] = "stir"
    service, _ = _service(tmp_path, payload)
    with pytest.raises(ExtractionResponseError, match="Gesture is absent"):
        service.extract(trans, vision, alignment)
    supported = vision.visual_events[0].model_copy(update={"gesture": GestureKind.STIR})
    vision = vision.model_copy(update={"visual_events": [supported]})
    result = service.extract(trans, vision, alignment)
    assert result.draft.action_details[0].technique == "Stir"
    assert result.draft.action_details[0].gesture == "stir"


def test_conflicting_evidence_id_is_rejected_before_model_call(tmp_path):
    trans, vision, alignment = _inputs()
    conflicting = vision.visual_events[0].model_copy(update={"evidence": [EvidenceReference(
        id="audio-1", source_kind="visual", source_id="video-1", start_seconds=3)]})
    bad_vision = vision.model_copy(update={"visual_events": [conflicting]})
    service, client = _service(tmp_path)
    with pytest.raises(ExtractionResponseError, match="Conflicting evidence ID"):
        service.extract(trans, bad_vision, alignment)
    assert client.calls == []


def test_retrieval_clarification_and_attempt_history_preserved(tmp_path):
    trans, vision, alignment = _inputs()
    candidate = ClarificationCandidate(aligned_event_id=alignment.aligned_events[0].id,
                                       reason="Taste cannot be read from frames", evidence=[])
    retrieval = EvidenceRetrievalOutcome(source_video_id="video-1", alignment=alignment, vision=vision,
                                         frames_used=1, inference_requests_used=0,
                                         status="no_visual_recommendation", clarification_candidates=[candidate])
    service, _ = _service(tmp_path)
    result = service.extract(trans, vision, alignment, retrieval=retrieval)
    assert result.draft.clarification_candidates == [candidate]
    assert "Taste cannot be read from frames" in result.draft.unresolved_gaps


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                    reason="FFmpeg and FFprobe are needed for synthetic extraction integration")
def test_synthetic_media_through_retrieval_to_strands_draft(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    source = tmp_path / "synthetic-extraction.mp4"
    subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc=size=96x64:rate=5:duration=2", "-pix_fmt", "yuv420p", "-y", str(source)],
                   check=True, capture_output=True, timeout=30)
    trans, _, _ = _inputs()
    initial = SamplingResult(source_video_id="video-1", frames=[], statistics=SamplingStatistics(
        duration_seconds=2, requested_interval_seconds=0.5, effective_interval_seconds=0.5,
        candidate_count=0, selected_count=0, frame_budget=2, baseline_count=0,
        scene_transition_count=0, near_duplicate_suppressed_count=0, mean_importance_score=0,
        cache_hit=False, analysis_window_start_seconds=0, analysis_window_end_seconds=2))
    vision = VisionAnalysisResult(source_video_id="video-1", frames_analyzed=0,
                                  request_count=0, cache_key="initial")

    class MockPerception:
        def converse(self, **request):
            ids = [part["text"].split(";")[0].removeprefix("Frame ID: ")
                   for part in request["messages"][0]["content"]
                   if part.get("text", "").startswith("Frame ID:")]
            observation = {"kind": "action", "description": "Stir onion until brown",
                           "certainty": "visible", "confidence": 0.9,
                           "supporting_frame_ids": ids}
            return {"output": {"message": {"content": [{"text": json.dumps({"observations": [observation]})}]}},
                    "usage": {"inputTokens": 12, "outputTokens": 10}}

    perception = VisionService(bedrock_client=MockPerception(),
                               config=Settings(aws_bedrock_profile=None, aws_s3_bucket=None),
                               cache_dir=tmp_path / "vision-cache", max_frames=4,
                               batch_size=2, max_requests=3, max_retries=0)
    retrieval = run_adaptive_retrieval(source, tmp_path / "frames", 2, trans, initial, vision, perception,
                                       config=EvidenceRetrievalConfig(frames_per_attempt=2,
                                                                      total_frame_budget=4,
                                                                      total_inference_request_budget=2))
    assert retrieval.vision.visual_events
    payload = _payload()
    frame_id = retrieval.vision.visual_events[0].evidence[0].id
    for state in payload["states"]:
        state["evidence_ids"] = [frame_id]
    for action in payload["actions"]:
        action["evidence_ids"] = ["audio-1", frame_id] if action["id"] == "stir" else ["audio-1"]
    payload["checkpoints"][0]["evidence_ids"] = ["audio-1", frame_id]
    service, _ = _service(tmp_path, payload)
    result = service.extract(trans, vision, align_events("video-1", trans.speech_events, []), retrieval=retrieval)
    assert result.draft.actions[0].evidence[1].id == frame_id
    assert result.draft.retrieval_attempts == retrieval.attempts
    assert result.draft.aligned_event_lineage == retrieval.lineage
    from app.processing.graph import build_cookgraph
    from app.processing.verification import verify_draft
    graph = build_cookgraph(result.draft)
    verified = verify_draft(result.draft, graph, video_duration_seconds=2)
    assert verified.draft_recipe_id == result.draft.id
    assert verified.graph_id == graph.graph.id
    assert verified.source_video_id == "video-1"
    assert verified.issues
    assert json.loads(verified.model_dump_json())["claim_verifications"]
