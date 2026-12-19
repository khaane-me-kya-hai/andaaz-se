from __future__ import annotations

from scripts.gemini_smoke import _safe_error_code


def test_gemini_smoke_error_output_is_categorized_without_exception_text() -> None:
    error = RuntimeError("secret-key=do-not-print user media transcript")
    assert _safe_error_code(error) == "provider_request_failed"
    assert "secret-key" not in _safe_error_code(error)


def test_gemini_smoke_categorizes_quota_and_authentication_failures() -> None:
    assert _safe_error_code(type("ResourceExhaustedError", (Exception,), {})()) == "quota_exhausted"
    assert _safe_error_code(type("UnauthenticatedError", (Exception,), {})()) == "authentication_or_permission_error"
