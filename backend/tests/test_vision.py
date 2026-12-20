from __future__ import annotations

import json
import shutil
import subprocess
from types import ModuleType, SimpleNamespace
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

from app.core.config import Settings
from app.processing.sampling import SampledFrame, SamplingConfig, SamplingResult, SamplingStatistics, sample_video
from app.processing.vision import (
    VisionAccessBlockedError,
    VisionError,
    VisionInputError,
    VisionRequestLimitError,
    VisionResponseError,
    VisionService,
)


def _sampling(frames: list[SampledFrame]) -> SamplingResult:
    return SamplingResult(
        source_video_id="video-1",
        frames=frames,
        statistics=SamplingStatistics(
            duration_seconds=12,
            requested_interval_seconds=2,
            effective_interval_seconds=2,
            candidate_count=len(frames),
            selected_count=len(frames),
            frame_budget=30,
            baseline_count=len(frames),
            scene_transition_count=0,
            near_duplicate_suppressed_count=0,
            mean_importance_score=0.5 if frames else 0,
            cache_hit=False,
            analysis_window_start_seconds=0,
            analysis_window_end_seconds=12,
        ),
    )


def _frames(tmp_path: Path, count: int = 1) -> list[SampledFrame]:
    output = []
    for index in range(count):
        path = tmp_path / f"frame-{index}.jpg"
        path.write_bytes(b"jpeg-test-image-" + bytes([index]))
        output.append(SampledFrame(
            source_video_id="video-1",
            requested_seconds=float(index + 1),
            actual_seconds=float(index + 1) + 0.125,
            frame_path=str(path),
            frame_id=f"frame-{index}",
            importance_score=0.7,
            selection_reason="importance",
        ))
    return output


def _response(observations: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "output": {"message": {"content": [{"text": json.dumps({"observations": observations})}]}},
        "usage": {"inputTokens": 120, "outputTokens": 42, "totalTokens": 162},
    }


class FakeBedrock:
    def __init__(self, responses: list[dict[str, Any]] | None = None) -> None:
        self.responses = list(responses or [_response([])])
        self.requests: list[dict[str, Any]] = []

    def converse(self, **request: Any) -> dict[str, Any]:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeGeminiModels:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    def generate_content(self, **request: Any) -> Any:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeGemini:
    def __init__(self, responses: list[Any]) -> None:
        self.models = FakeGeminiModels(responses)


def _gemini_response(observations: list[dict[str, Any]]) -> Any:
    return type("GeminiResponse", (), {
        "text": json.dumps({"observations": observations}),
        "usage_metadata": type("Usage", (), {"prompt_token_count": 80, "candidates_token_count": 30})(),
    })()


def _config(**kwargs: Any) -> Settings:
    # Mock provider selection and credentials must never come from the operator's shell.
    values = {
        "ai_provider": "bedrock",
        "gemini_api_key": None,
        "gemini_model": "gemini-3.5-flash-lite",
        "aws_region": "ap-southeast-2",
        "aws_profile": None,
        "aws_s3_bucket": None,
        "aws_bedrock_model_id": "amazon.nova-lite-v1:0",
    }
    values.update(kwargs)
    return Settings(_env_file=None, **values)


def test_mock_provider_settings_ignore_operator_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-operator-key")
    monkeypatch.setenv("GEMINI_MODEL", "operator-model")
    assert _config().ai_provider == "bedrock"
    gemini = _config(ai_provider="gemini")
    assert gemini.ai_provider == "gemini"
    assert gemini.gemini_api_key is None
    assert gemini.gemini_model == "gemini-3.5-flash-lite"


def _observation(frame_ids: list[str] | None = None, **updates: Any) -> dict[str, Any]:
    value = {
        "kind": "ingredient",
        "description": "A chopped green ingredient is visible.",
        "certainty": "visible",
        "confidence": 0.92,
        "supporting_frame_ids": frame_ids or ["frame-0"],
    }
    value.update(updates)
    return value


def test_analyze_frame_uses_actual_timestamp_and_original_frame_evidence(tmp_path: Path) -> None:
    client = FakeBedrock([_response([_observation()])])
    frame = _frames(tmp_path)[0]
    result = VisionService(bedrock_client=client, config=_config(), cache_dir=tmp_path / "cache").analyze_frame(frame)

    assert result.frames_analyzed == 1
    assert result.request_count == 1
    assert result.input_tokens == 120
    assert result.output_tokens == 42
    event = result.visual_events[0]
    assert event.start_seconds == frame.actual_seconds
    assert event.end_seconds == frame.actual_seconds
    assert event.evidence[0].id == frame.frame_id
    assert event.evidence[0].source_id == frame.source_video_id
    assert event.evidence[0].uri == frame.frame_path
    assert event.gesture is None
    assert client.requests[0]["modelId"] == "amazon.nova-lite-v1:0"
    assert client.requests[0]["inferenceConfig"] == {"temperature": 0, "maxTokens": 1200}
    assert [part for part in client.requests[0]["messages"][0]["content"] if "image" in part]


def test_successful_result_is_cached_without_another_model_call(tmp_path: Path) -> None:
    client = FakeBedrock([_response([_observation()])])
    frames = _frames(tmp_path)
    cache_dir = tmp_path / "cache"
    first = VisionService(bedrock_client=client, config=_config(), cache_dir=cache_dir).analyze_sampling_result(_sampling(frames))
    second = VisionService(bedrock_client=client, config=_config(), cache_dir=cache_dir).analyze_sampling_result(_sampling(frames))

    assert len(client.requests) == 1
    assert first.cache_hit is False
    assert second.cache_hit is True
    assert second.request_count == 0
    assert second.visual_events[0].evidence[0].id == "frame-0"


def test_successful_batch_is_cached_before_a_later_batch_fails(tmp_path: Path) -> None:
    frames = _frames(tmp_path, 2)
    cache_dir = tmp_path / "cache"
    failure = ClientError({"Error": {"Code": "ValidationException", "Message": "bad second frame"}}, "Converse")
    first_client = FakeBedrock([_response([]), failure])
    first_service = VisionService(
        bedrock_client=first_client, config=_config(), cache_dir=cache_dir,
        batch_size=1, max_retries=0, max_requests=2,
    )
    with pytest.raises(VisionError):
        first_service.analyze_sampling_result(_sampling(frames))
    assert len(first_client.requests) == 2

    retry_client = FakeBedrock([_response([])])
    retry_result = VisionService(
        bedrock_client=retry_client, config=_config(), cache_dir=cache_dir,
        batch_size=1, max_retries=0, max_requests=2,
    ).analyze_sampling_result(_sampling(frames))
    assert len(retry_client.requests) == 1
    assert retry_result.request_count == 1
    assert retry_result.frames_analyzed == 2


@pytest.mark.parametrize("bad_observation", [
    {**_observation(), "timestamp": 99},
    _observation(["invented-frame-id"]),
    {**_observation(), "supporting_frame_ids": []},
    _observation(confidence=1.1),
])
def test_invalid_or_unproven_model_output_is_rejected(tmp_path: Path, bad_observation: dict[str, Any]) -> None:
    client = FakeBedrock([_response([bad_observation])])
    with pytest.raises(VisionResponseError):
        VisionService(bedrock_client=client, config=_config(), cache_dir=tmp_path / "cache").analyze_sampling_result(_sampling(_frames(tmp_path)))


def test_malformed_json_is_rejected(tmp_path: Path) -> None:
    response = {"output": {"message": {"content": [{"text": "not-json"}]}}}
    with pytest.raises(VisionResponseError):
        VisionService(bedrock_client=FakeBedrock([response]), config=_config(), cache_dir=tmp_path / "cache").analyze_sampling_result(_sampling(_frames(tmp_path)))


def test_uncertainty_and_multi_frame_context_are_preserved(tmp_path: Path) -> None:
    frames = _frames(tmp_path, 2)
    observation = _observation(
        ["frame-0", "frame-1"],
        kind="gesture",
        description="A hand may be moving a utensil through the mixture.",
        certainty="uncertain",
        gesture="stir",
    )
    client = FakeBedrock([_response([observation])])
    result = VisionService(bedrock_client=client, config=_config(), cache_dir=tmp_path / "cache", batch_size=2).analyze_sampling_result(_sampling(frames))

    request_content = client.requests[0]["messages"][0]["content"]
    assert len([part for part in request_content if "image" in part]) == 2
    event = result.visual_events[0]
    assert event.start_seconds == frames[0].actual_seconds
    assert event.end_seconds == frames[1].actual_seconds
    assert event.gesture is None
    assert event.description.startswith("Uncertain observation:")
    assert [reference.id for reference in event.evidence] == ["frame-0", "frame-1"]


def test_visible_gesture_requires_multiple_distinct_timestamps(tmp_path: Path) -> None:
    frames = _frames(tmp_path, 2)
    observation = _observation(
        ["frame-0", "frame-1"],
        kind="gesture",
        description="The hand stirs the mixture with a spoon.",
        certainty="visible",
        confidence=0.9,
        gesture="stir",
    )
    result = VisionService(
        bedrock_client=FakeBedrock([_response([observation])]),
        config=_config(), cache_dir=tmp_path / "cache", batch_size=2,
    ).analyze_sampling_result(_sampling(frames))
    assert result.visual_events[0].gesture.value == "stir"


def test_single_frame_cannot_become_a_confident_gesture(tmp_path: Path) -> None:
    client = FakeBedrock([_response([_observation(kind="gesture", gesture="stir")])])
    result = VisionService(bedrock_client=client, config=_config(), cache_dir=tmp_path / "cache").analyze_sampling_result(_sampling(_frames(tmp_path)))
    assert result.visual_events[0].gesture is None
    assert result.observations[0].certainty == "uncertain"
    assert result.observations[0].confidence <= 0.49
    assert result.observations[0].gesture is None


def test_single_frame_cooking_action_is_downgraded_to_uncertain(tmp_path: Path) -> None:
    observation = _observation(kind="action", description="A person is pouring into the pan.")
    result = VisionService(
        bedrock_client=FakeBedrock([_response([observation])]), config=_config(),
        cache_dir=tmp_path / "cache",
    ).analyze_sampling_result(_sampling(_frames(tmp_path)))
    assert result.observations[0].certainty == "uncertain"
    assert result.observations[0].gesture is None
    assert result.visual_events[0].description.startswith("Uncertain observation:")


def test_frame_and_request_budgets_are_enforced(tmp_path: Path) -> None:
    with pytest.raises(VisionInputError):
        VisionService(bedrock_client=FakeBedrock(), config=_config(), max_frames=1, cache_dir=tmp_path / "one").analyze_sampling_result(_sampling(_frames(tmp_path, 2)))
    client = FakeBedrock([_response([]), _response([])])
    service = VisionService(bedrock_client=client, config=_config(), batch_size=1, max_requests=1, max_retries=0, cache_dir=tmp_path / "limited")
    with pytest.raises(VisionRequestLimitError):
        service.analyze_sampling_result(_sampling(_frames(tmp_path, 2)))
    assert len(client.requests) == 1


def test_frame_cap_is_shared_across_single_frame_calls_for_a_video(tmp_path: Path) -> None:
    frames = _frames(tmp_path, 2)
    service = VisionService(
        bedrock_client=FakeBedrock([_response([])]), config=_config(),
        cache_dir=tmp_path / "cache", max_frames=1,
    )
    service.analyze_frame(frames[0])
    with pytest.raises(VisionInputError, match="frame limit"):
        service.analyze_frame(frames[1])


def test_camera_perception_is_contextual_ephemeral_and_cache_isolated(tmp_path: Path) -> None:
    frame_id = "camera-abc"
    payload = _observation([frame_id], candidate_checkpoint_ids=["checkpoint-1"])
    bedrock = FakeBedrock([_response([payload])])
    service = VisionService(bedrock_client=bedrock, config=_config(), cache_dir=tmp_path / "camera",
                            max_frames=1, batch_size=1, max_requests=1, max_retries=0)
    first = service.analyze_camera_image(b"jpeg", session_id="session", frame_id=frame_id,
        context={"step": "Stir slowly"}, checkpoint_ids=["checkpoint-1"])
    second = service.analyze_camera_image(b"jpeg", session_id="session", frame_id=frame_id,
        context={"step": "Stir slowly"}, checkpoint_ids=["checkpoint-1"])
    assert first.observations[0].candidate_checkpoint_ids == ["checkpoint-1"]
    assert first.observations[0].certainty == "uncertain"
    assert first.visual_events == [] and first.request_count == 1
    assert second.cache_hit and second.request_count == 0
    assert "Stir slowly" in bedrock.requests[0]["messages"][0]["content"][0]["text"]
    with pytest.raises(VisionResponseError, match="checkpoint"):
        VisionService(bedrock_client=FakeBedrock([_response([_observation([frame_id], candidate_checkpoint_ids=["foreign"])])]),
                      config=_config(), cache_dir=tmp_path / "invalid", max_retries=0).analyze_camera_image(
            b"jpeg", session_id="session", frame_id=frame_id, context={"step": "Stir slowly"},
            checkpoint_ids=["checkpoint-1"])


def test_camera_perception_uses_explicit_gemini_provider_and_uncertain_frame_identity(tmp_path: Path) -> None:
    frame_id = "camera-gemini"
    payload = _observation([frame_id], kind="ingredient_state", candidate_checkpoint_ids=["checkpoint-1"])
    client = FakeGemini([_gemini_response([payload])])
    service = VisionService(gemini_client=client, external_ai_consent=True,
        config=_config(ai_provider="gemini", gemini_api_key="test-key"), cache_dir=tmp_path / "gemini-camera",
        max_frames=1, batch_size=1, max_requests=1, max_retries=0)
    result = service.analyze_camera_image(b"jpeg", session_id="session", frame_id=frame_id,
        context={"step": "Cook"}, checkpoint_ids=["checkpoint-1"])
    assert result.model_provider == "gemini" and result.request_count == 1
    assert result.observations[0].certainty == "uncertain" and result.visual_events == []
    assert client.models.requests[0]["model"] == "gemini-3.5-flash-lite"


def test_transient_throttling_is_retried_with_bound(tmp_path: Path) -> None:
    throttled = ClientError({"Error": {"Code": "ThrottlingException", "Message": "busy"}}, "Converse")
    client = FakeBedrock([throttled, _response([])])
    sleeps: list[float] = []
    result = VisionService(bedrock_client=client, config=_config(), cache_dir=tmp_path / "cache", sleep=sleeps.append).analyze_sampling_result(_sampling(_frames(tmp_path)))
    assert result.request_count == 2
    assert len(client.requests) == 2
    assert sleeps == [1]


def test_access_denied_is_reported_without_retry(tmp_path: Path) -> None:
    denied = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "Converse")
    client = FakeBedrock([denied])
    with pytest.raises(VisionError, match="denied"):
        VisionService(bedrock_client=client, config=_config(), cache_dir=tmp_path / "cache").analyze_sampling_result(_sampling(_frames(tmp_path)))
    assert len(client.requests) == 1


def test_operation_not_allowed_is_actionable_and_never_switches_models(tmp_path: Path) -> None:
    blocked = ClientError(
        {"Error": {"Code": "ValidationException", "Message": "Operation not allowed"}},
        "Converse",
    )
    client = FakeBedrock([blocked])
    with pytest.raises(VisionAccessBlockedError, match="Operation not allowed"):
        VisionService(
            bedrock_client=client,
            config=_config(aws_bedrock_model_id="amazon.nova-lite-v1:0", aws_bedrock_max_retries=3),
            cache_dir=tmp_path / "cache",
        ).analyze_sampling_result(_sampling(_frames(tmp_path)))
    assert len(client.requests) == 1
    assert client.requests[0]["modelId"] == "amazon.nova-lite-v1:0"


def test_gemini_visual_inference_preserves_provider_and_timestamp_evidence(tmp_path: Path) -> None:
    client = FakeGemini([_gemini_response([_observation()])])
    service = VisionService(
        gemini_client=client, external_ai_consent=True,
        config=_config(ai_provider="gemini", gemini_api_key="test-key"),
        cache_dir=tmp_path / "gemini",
    )
    result = service.analyze_sampling_result(_sampling(_frames(tmp_path)))

    assert result.model_provider == "gemini"
    assert result.model_id == "gemini-3.5-flash-lite"
    assert result.visual_events[0].start_seconds == 1.125
    assert result.visual_events[0].evidence[0].id == "frame-0"
    assert len(client.models.requests) == 1
    assert client.models.requests[0]["model"] == "gemini-3.5-flash-lite"


def test_gemini_sdk_client_disables_internal_retries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    captured: dict[str, Any] = {}
    sentinel = object()
    google = ModuleType("google")
    google.genai = SimpleNamespace(Client=lambda **kwargs: captured.update(kwargs) or sentinel)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "google", google)
    service = VisionService(
        external_ai_consent=True,
        config=_config(ai_provider="gemini", gemini_api_key="test-key"),
        cache_dir=tmp_path / "sdk-retries",
        max_retries=0,
    )
    assert service._gemini_client() is sentinel
    assert captured["http_options"]["retry_options"] == {"attempts": 1}


def test_gemini_requires_consent_and_credentials_before_any_request(tmp_path: Path) -> None:
    frames = _sampling(_frames(tmp_path))
    client = FakeGemini([_gemini_response([])])
    service = VisionService(
        gemini_client=client, config=_config(ai_provider="gemini", gemini_api_key="test-key"),
        cache_dir=tmp_path / "cache",
    )
    with pytest.raises(VisionError, match="consent"):
        service.analyze_sampling_result(frames)
    assert not client.models.requests

    service = VisionService(
        gemini_client=client, external_ai_consent=True,
        config=_config(ai_provider="gemini"), cache_dir=tmp_path / "cache2",
    )
    service._gemini_client_instance = None
    with pytest.raises(VisionError, match="API key"):
        service.analyze_sampling_result(frames)
    assert not client.models.requests


def test_gemini_rejects_invalid_evidence_ids_and_json(tmp_path: Path) -> None:
    invalid_ids = _observation(frame_ids=["not-requested"])
    for response in [
        _gemini_response([invalid_ids]),
        type("GeminiResponse", (), {"text": "not-json", "usage_metadata": None})(),
    ]:
        service = VisionService(
            gemini_client=FakeGemini([response]), external_ai_consent=True,
            config=_config(ai_provider="gemini", gemini_api_key="test-key"),
            cache_dir=tmp_path / str(id(response)), max_retries=0,
        )
        with pytest.raises(VisionError):
            service.analyze_sampling_result(_sampling(_frames(tmp_path)))


def test_gemini_quota_is_terminal_and_transient_retries_are_bounded(tmp_path: Path) -> None:
    class ProviderError(RuntimeError):
        def __init__(self, code):
            self.code = code

    quota_client = FakeGemini([ProviderError(429)])
    service = VisionService(
        gemini_client=quota_client, external_ai_consent=True,
        config=_config(ai_provider="gemini", gemini_api_key="test-key"),
        cache_dir=tmp_path / "quota", max_retries=3,
    )
    from app.processing.vision.service import VisionQuotaExhaustedError
    with pytest.raises(VisionQuotaExhaustedError):
        service.analyze_sampling_result(_sampling(_frames(tmp_path)))
    assert len(quota_client.models.requests) == 1

    transient = FakeGemini([ProviderError(503), _gemini_response([])])
    result = VisionService(
        gemini_client=transient, external_ai_consent=True,
        config=_config(ai_provider="gemini", gemini_api_key="test-key"),
        cache_dir=tmp_path / "retry", max_retries=1,
    ).analyze_sampling_result(_sampling(_frames(tmp_path)))
    assert result.request_count == 2
    assert len(transient.models.requests) == 2


def test_vision_cache_isolated_by_provider_and_model(tmp_path: Path) -> None:
    frames = _sampling(_frames(tmp_path))
    shared = tmp_path / "shared-cache"
    bedrock = FakeBedrock([_response([])])
    gemini = FakeGemini([_gemini_response([])])
    VisionService(bedrock_client=bedrock, config=_config(), cache_dir=shared).analyze_sampling_result(frames)
    result = VisionService(
        gemini_client=gemini, external_ai_consent=True,
        config=_config(ai_provider="gemini", gemini_api_key="test-key"), cache_dir=shared,
    ).analyze_sampling_result(frames)
    assert len(bedrock.requests) == 1
    assert len(gemini.models.requests) == 1
    assert result.model_provider == "gemini"


class FakeSts:
    def __init__(self, credentials: dict[str, str] | None = None, error: Exception | None = None) -> None:
        self.credentials = credentials or {
            "AccessKeyId": "temporary-access-id",
            "SecretAccessKey": "temporary-secret",
            "SessionToken": "temporary-session-token",
        }
        self.error = error
        self.requests: list[dict[str, Any]] = []

    def assume_role(self, **request: Any) -> dict[str, Any]:
        self.requests.append(request)
        if self.error:
            raise self.error
        return {"Credentials": self.credentials}


class FakeSession:
    def __init__(self, *, sts: FakeSts | None = None, bedrock: FakeBedrock | None = None) -> None:
        self.sts = sts or FakeSts()
        self.bedrock = bedrock or FakeBedrock()
        self.client_calls: list[tuple[str, dict[str, Any]]] = []

    def client(self, service_name: str, **kwargs: Any) -> Any:
        self.client_calls.append((service_name, kwargs))
        return self.sts if service_name == "sts" else self.bedrock


def test_bedrock_uses_independent_region_and_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    base_session = FakeSession()
    constructed: list[dict[str, Any]] = []

    def fake_session(**kwargs: Any) -> FakeSession:
        constructed.append(kwargs)
        return base_session

    monkeypatch.setattr("app.processing.vision.service.boto3.Session", fake_session)
    service = VisionService(
        config=_config(
            aws_region="ap-southeast-2",
            aws_profile="s3-profile",
            aws_bedrock_region="ap-south-1",
            aws_bedrock_profile="vision-profile",
            aws_bedrock_model_id="test-bedrock-model-id",
        ),
        cache_dir=tmp_path / "cache",
    )

    assert service._client() is base_session.bedrock
    assert constructed == [{"profile_name": "vision-profile"}]
    assert base_session.client_calls[0][0] == "bedrock-runtime"
    assert base_session.client_calls[0][1]["region_name"] == "ap-south-1"
    assert service.model_id == "test-bedrock-model-id"


def test_bedrock_uses_default_provider_chain_independently_of_aws_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    default_session = FakeSession()
    constructed: list[dict[str, Any]] = []

    def fake_session(**kwargs: Any) -> FakeSession:
        constructed.append(kwargs)
        return default_session

    monkeypatch.setattr("app.processing.vision.service.boto3.Session", fake_session)
    service = VisionService(
        config=_config(
            aws_profile="s3-only-profile",
            aws_bedrock_profile=None,
            aws_bedrock_region="eu-west-1",
        ),
        cache_dir=tmp_path / "cache",
    )

    assert service._client() is default_session.bedrock
    assert constructed == [{}]
    assert default_session.client_calls[0][1]["region_name"] == "eu-west-1"


def test_bedrock_can_assume_a_cross_account_role(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sts = FakeSts()
    source_session = FakeSession(sts=sts)
    target_session = FakeSession()
    constructed: list[dict[str, Any]] = []

    def fake_session(**kwargs: Any) -> FakeSession:
        constructed.append(kwargs)
        return target_session if "aws_access_key_id" in kwargs else source_session

    monkeypatch.setattr("app.processing.vision.service.boto3.Session", fake_session)
    service = VisionService(
        config=_config(
            aws_bedrock_region="us-east-1",
            aws_bedrock_profile="source-profile",
            aws_bedrock_role_arn="arn:aws:iam::123456789012:role/BedrockVisionRole",
            aws_bedrock_role_external_id="approved-external-id",
            aws_bedrock_role_session_name="VisionTestSession",
        ),
        cache_dir=tmp_path / "cache",
    )

    assert service._client() is target_session.bedrock
    assert constructed[0] == {"profile_name": "source-profile"}
    assert constructed[1]["aws_access_key_id"] == "temporary-access-id"
    assert constructed[1]["aws_session_token"] == "temporary-session-token"
    assert constructed[1]["region_name"] == "us-east-1"
    assert sts.requests == [{
        "RoleArn": "arn:aws:iam::123456789012:role/BedrockVisionRole",
        "RoleSessionName": "VisionTestSession",
        "ExternalId": "approved-external-id",
    }]
    assert target_session.client_calls[0][1]["region_name"] == "us-east-1"


def test_cross_account_role_denial_has_no_credential_details(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    denied = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "not trusted"}}, "AssumeRole"
    )
    source_session = FakeSession(sts=FakeSts(error=denied))
    monkeypatch.setattr("app.processing.vision.service.boto3.Session", lambda **kwargs: source_session)
    service = VisionService(
        config=_config(aws_bedrock_role_arn="arn:aws:iam::123456789012:role/BedrockVisionRole"),
        cache_dir=tmp_path / "cache",
    )

    with pytest.raises(VisionError, match="role assumption failed") as error:
        service._client()
    assert "temporary-secret" not in str(error.value)


class FakeStorage:
    bucket_name = "private-bucket"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.uploads: list[str] = []

    def object_exists(self, key: str) -> bool:
        return key in self.objects

    def upload_file(self, path: str | Path, key: str, *, content_type: str | None = None) -> object:
        content = Path(path).read_bytes()
        if self.objects.get(key) != content:
            self.objects[key] = content
            self.uploads.append(key)
        return object()

    def download_file(self, key: str, destination_path: str | Path) -> Path:
        destination = Path(destination_path)
        destination.write_bytes(self.objects[key])
        return destination


def test_optional_evidence_persistence_is_cached_and_uses_s3_references(tmp_path: Path) -> None:
    client = FakeBedrock([_response([_observation()])])
    storage = FakeStorage()
    cache_dir = tmp_path / "cache"
    frames = _frames(tmp_path)
    first = VisionService(bedrock_client=client, storage=storage, config=_config(aws_s3_bucket="private-bucket"), cache_dir=cache_dir).analyze_sampling_result(_sampling(frames), persist_evidence=True)
    upload_count = len(storage.uploads)
    second = VisionService(bedrock_client=client, storage=storage, config=_config(aws_s3_bucket="private-bucket"), cache_dir=cache_dir).analyze_sampling_result(_sampling(frames), persist_evidence=True)
    uploads_after_first = len(storage.uploads)
    cross_host_client = FakeBedrock([])
    cross_host = VisionService(
        bedrock_client=cross_host_client, storage=storage,
        config=_config(aws_s3_bucket="private-bucket"), cache_dir=tmp_path / "other-cache",
    ).analyze_sampling_result(_sampling(frames), persist_evidence=True)

    assert len(client.requests) == 1
    assert first.evidence_uploaded_count == 1
    assert upload_count == 3  # one frame, evidence-key manifest and JSON result
    assert len(storage.uploads) == upload_count
    assert second.evidence_uploaded_count == 0
    assert second.visual_events[0].evidence[0].uri.startswith("evidence/video-1/")
    assert cross_host.cache_hit is True
    assert cross_host.request_count == 0
    assert cross_host_client.requests == []
    assert len(storage.uploads) == uploads_after_first


def test_synthetic_sampler_output_flows_into_mocked_vision(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None or shutil.which("ffprobe") is None:
        pytest.skip("FFmpeg and FFprobe are required for sampler-to-vision integration")
    source = tmp_path / "synthetic-vision.mp4"
    subprocess.run(
        [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", "testsrc=size=96x64:rate=5:duration=1", "-pix_fmt", "yuv420p", "-y", str(source)],
        check=True,
        capture_output=True,
        timeout=30,
    )
    sampled = sample_video(
        source,
        "synthetic-vision-video",
        tmp_path / "selected",
        config=SamplingConfig(interval_seconds=0.25, frame_budget=3),
        cache_dir=tmp_path / "sampling-cache",
    )
    client = FakeBedrock([_response([])])
    result = VisionService(
        bedrock_client=client,
        config=_config(),
        cache_dir=tmp_path / "vision-cache",
        max_frames=3,
        batch_size=3,
    ).analyze_sampling_result(sampled)

    assert 1 <= result.frames_analyzed <= 3
    assert result.source_video_id == sampled.source_video_id
    assert len([part for part in client.requests[0]["messages"][0]["content"] if "image" in part]) == result.frames_analyzed


@pytest.mark.parametrize("description,kind,certainty", [
    ("Stirring the contents", "action", "visible"), ("Safe to eat", "cooking_condition", "visible"),
    ("Tastes sweet", "colour_texture", "visible"), ("Added two cups", "ingredient_state", "visible"),
    ("Internal temperature is 75 degrees", "cooking_condition", "visible"),
    ("Obstructed pan", "colour_texture", "uncertain"), ("Unrelated chair", "other", "visible"),
    ("Milk was added", "ingredient_state", "visible"), ("स्वाद अच्छा है", "colour_texture", "visible"),
])
def test_camera_unsupported_claims_cannot_support_positive_comparisons(tmp_path, description, kind, certainty):
    payload = _observation(["camera-test"], description=description, kind=kind, certainty=certainty,
        camera_comparison={"checkpoint_id": "cp", "status": "checkpoint_met", "confidence": 0.99, "reason": "test"})
    result = VisionService(bedrock_client=FakeBedrock([_response([payload])]), config=_config(), cache_dir=tmp_path).analyze_camera_image(
        b"synthetic", session_id="session", frame_id="camera-test", context={}, checkpoint_ids=["cp"])
    assert result.observations[0].camera_comparison.status == "uncertain"
    assert result.observations[0].confidence <= 0.49


@pytest.mark.parametrize("kind,confidence,expected", [
    ("ingredient_state", .93, "grate"), ("ingredient", .4, "unclear"), ("utensil", .95, "unclear"),
])
def test_camera_coach_is_tentative_even_without_checkpoints(tmp_path, kind, confidence, expected):
    frame = "camera-coach"
    payload = _observation([frame], kind=kind, confidence=confidence, camera_hint="grate",
                           description="Whole produce is visible.")
    client = FakeGemini([_gemini_response([payload])])
    service = VisionService(gemini_client=client, external_ai_consent=True,
        config=_config(ai_provider="gemini", gemini_api_key="test-key"), cache_dir=tmp_path,
        max_frames=1, batch_size=1, max_requests=1, max_retries=0)
    result = service.analyze_camera_image(b"jpeg", session_id="session", frame_id=frame,
        context={"camera_focus": "Add vegetables"}, checkpoint_ids=[])
    assert result.observations[0].camera_hint == expected
    assert result.observations[0].certainty == "uncertain"
    assert result.visual_events == [] and result.request_count == 1
    assert "camera_hint" in client.models.requests[0]["config"].system_instruction
    schema = client.models.requests[0]["config"].response_json_schema
    assert "grate" in schema["properties"]["observations"]["items"]["properties"]["camera_hint"]["enum"]

def test_halwa_camera_accepts_unrelated_subject_without_recipe_inference(tmp_path):
    payload = _observation(["camera"], kind="other", camera_hint="unrelated", description="फ़ोन दिख रहा है।")
    client = FakeGemini([_gemini_response([payload])])
    service = VisionService(gemini_client=client, external_ai_consent=True,
        config=_config(ai_provider="gemini", gemini_api_key="test-key"), cache_dir=tmp_path,
        max_frames=1, batch_size=1, max_requests=1, max_retries=0)
    result = service.analyze_camera_image(b"jpeg", session_id="session", frame_id="camera",
        context={"camera_coach": "halwa-hi-v1", "camera_focus": "घी डालें"}, checkpoint_ids=[])
    prompt = client.models.requests[0]["config"].system_instruction
    assert "साबुत गाजर" in prompt and "return an empty observations array" not in prompt
    assert result.observations[0].camera_hint == "unrelated"
    assert not result.visual_events
