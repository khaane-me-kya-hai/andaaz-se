from __future__ import annotations

from scripts.gemini_smoke import _safe_error_code


def test_gemini_smoke_error_output_is_categorized_without_exception_text() -> None:
    error = RuntimeError("secret-key=do-not-print user media transcript")
    assert _safe_error_code(error) == "provider_request_failed"
    assert "secret-key" not in _safe_error_code(error)


def test_gemini_smoke_categorizes_quota_and_authentication_failures() -> None:
    assert _safe_error_code(type("ResourceExhaustedError", (Exception,), {})()) == "quota_exhausted"
    assert _safe_error_code(type("UnauthenticatedError", (Exception,), {})()) == "authentication_or_permission_error"


def test_gemini_smoke_structured_generation_and_safe_validation(monkeypatch, capsys) -> None:
    import json
    import sys
    from typing import get_args

    import httpx

    from app.processing.vision.models import ObservationKind, VisionObservation
    from scripts import gemini_smoke

    monkeypatch.setenv("GEMINI_API_KEY", "mock-key")
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_SMOKE_FREE_TIER_CONFIRMED", "1")
    monkeypatch.setattr(sys, "argv", ["smoke", "--allow-external-ai", "--confirm-free-tier"])
    requests = []
    observations = []

    def send(self, request, **kwargs):
        requests.append(json.loads(request.content)["generationConfig"])
        part = {"text": json.dumps({"observations": observations})}
        return httpx.Response(200, request=request, json={
            "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [part]}}]
        })

    monkeypatch.setattr(httpx.Client, "send", send)
    assert gemini_smoke.main() == 0
    assert len(requests) == 1
    schema = requests[0]["responseJsonSchema"]
    assert schema["required"] == ["observations"]
    item = schema["properties"]["observations"]["items"]

    assert set(item["properties"]) == set(VisionObservation.model_fields) - {"camera_hint"}
    assert set(item["required"]) == {"kind", "description", "certainty", "confidence", "supporting_frame_ids"}
    for keyword in ("$defs", "$ref", "anyOf", "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum"):
        assert keyword not in json.dumps(schema)
    kind = item["properties"]["kind"]
    assert kind["enum"] == list(get_args(ObservationKind))
    assert "observations=0" in capsys.readouterr().out

    observations.append({
        "kind": "private-unknown-kind", "description": "private-description",
        "certainty": "visible", "confidence": 0.9, "supporting_frame_ids": ["synthetic-frame"],
    })
    assert gemini_smoke.main() == 1
    assert len(requests) == 2
    output = capsys.readouterr()
    assert "invalid_observation_kind" in output.out
    assert "private-" not in output.out + output.err
    assert "mock-key" not in output.out + output.err

    # Bounds removed from the provider grammar are still enforced locally.
    observations[0].update(kind="other", confidence=1.5)
    assert gemini_smoke.main() == 1
    assert len(requests) == 3
    assert "invalid_vision_response" in capsys.readouterr().out


def test_gemini_smoke_reports_schema_rejection_without_retry_or_leak(monkeypatch, capsys) -> None:
    import sys
    import httpx
    from scripts import gemini_smoke

    monkeypatch.setenv("GEMINI_API_KEY", "mock-key")
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_SMOKE_FREE_TIER_CONFIRMED", "1")
    monkeypatch.setattr(sys, "argv", ["smoke", "--allow-external-ai", "--confirm-free-tier"])
    calls = 0

    def reject(self, request, **kwargs):
        nonlocal calls
        calls += 1
        return httpx.Response(400, request=request, json={"error": {
            "code": 400, "status": "INVALID_ARGUMENT",
            "message": "The specified schema produces too many states. private-details",
        }})

    monkeypatch.setattr(httpx.Client, "send", reject)
    assert gemini_smoke.main() == 1
    assert calls == 1
    output = capsys.readouterr()
    assert "schema_too_complex" in output.out
    assert "private-details" not in output.out + output.err
    assert "mock-key" not in output.out + output.err
