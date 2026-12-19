"""Explicit, single-request Gemini vision smoke test with synthetic media only."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import struct
import tempfile
import zlib

from app.core.config import Settings
from app.processing.sampling import SampledFrame, SamplingResult, SamplingStatistics
from app.processing.vision import VisionResponseError, VisionService
from pydantic import ValidationError


def _safe_error_code(exc: Exception) -> str:
    """Return only a stable error category, never provider text or request data."""
    if isinstance(exc, VisionResponseError):
        cause = exc.__cause__
        if isinstance(cause, ValidationError):
            for error in cause.errors(include_input=False, include_context=False):
                loc = error["loc"]
                if len(loc) == 3 and loc[0] == "observations" and loc[2] == "kind":
                    return "invalid_observation_kind"
        return "invalid_vision_response"
    # VisionService wraps SDK failures. Inspect causes without emitting provider text.
    seen = set()
    while id(exc) not in seen:
        seen.add(id(exc))
        if getattr(exc, "code", None) == 400:
            if "too many states" in str(exc).lower():
                return "schema_too_complex"
            return "invalid_provider_request"
        if exc.__cause__ is None or isinstance(getattr(exc, "code", None), int):
            break
        exc = exc.__cause__
    name = type(exc).__name__
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if re.search(r"quota|resourceexhausted|ratelimit", name, re.IGNORECASE) or status == 429:
        return "quota_exhausted"
    if re.search(r"credential|unauthori[sz]ed|permission|authenticat|unauthenticated", name, re.IGNORECASE) or status in {401, 403}:
        return "authentication_or_permission_error"
    if re.search(r"timeout", name, re.IGNORECASE):
        return "timeout"
    return "provider_request_failed"


def _chunk(kind: bytes, data: bytes) -> bytes:
    payload = kind + data
    return struct.pack(">I", len(data)) + payload + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)


def _synthetic_png() -> bytes:
    width, height = 32, 24
    rows = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            row.extend((40, 150, 50) if 8 <= x < 24 and 6 <= y < 18 else (245, 245, 245))
        rows.append(b"\x00" + bytes(row))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(b"".join(rows)))
        + _chunk(b"IEND", b"")
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-external-ai", action="store_true", help="authorize one external Gemini request")
    parser.add_argument("--confirm-free-tier", action="store_true", help="confirm account free-tier quota was checked")
    args = parser.parse_args()
    if not (args.allow_external_ai and args.confirm_free_tier):
        parser.error("both --allow-external-ai and --confirm-free-tier are required")
    if os.getenv("AI_PROVIDER") != "gemini":
        parser.error("set AI_PROVIDER=gemini explicitly")
    if os.getenv("GEMINI_SMOKE_FREE_TIER_CONFIRMED") != "1":
        parser.error("set GEMINI_SMOKE_FREE_TIER_CONFIRMED=1 after checking account limits")
    if not os.getenv("GEMINI_API_KEY"):
        parser.error("GEMINI_API_KEY is required")

    try:
        with tempfile.TemporaryDirectory(prefix="andaaz-gemini-smoke-") as directory:
            image_path = Path(directory) / "synthetic.png"
            image_path.write_bytes(_synthetic_png())
            frame = SampledFrame(
                source_video_id="synthetic-smoke", requested_seconds=0.0, actual_seconds=0.0,
                frame_path=str(image_path), frame_id="synthetic-frame", importance_score=0.0,
                selection_reason="beginning",
            )
            sampling = SamplingResult(
                source_video_id="synthetic-smoke", frames=[frame],
                statistics=SamplingStatistics(
                    duration_seconds=1.0, requested_interval_seconds=1.0, effective_interval_seconds=1.0,
                    candidate_count=1, selected_count=1, frame_budget=1, baseline_count=1,
                    scene_transition_count=0, near_duplicate_suppressed_count=0, mean_importance_score=0,
                    cache_hit=False, analysis_window_start_seconds=0.0, analysis_window_end_seconds=1.0,
                ),
            )
            config = Settings(
                ai_provider="gemini", gemini_api_key=os.environ["GEMINI_API_KEY"],
                gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
                aws_bedrock_max_frames=1, aws_bedrock_batch_size=1, aws_bedrock_max_requests=1,
                aws_bedrock_max_retries=0, aws_bedrock_max_output_tokens=128,
            )
            service = VisionService(
                config=config, external_ai_consent=True, max_frames=1, batch_size=1,
                max_requests=1, max_retries=0, max_output_tokens=128,
                cache_dir=Path(directory) / "cache",
            )
            result = service.analyze_sampling_result(sampling)
            if result.request_count != 1 or result.frames_analyzed != 1:
                print("Gemini smoke failed: provider did not complete exactly one frame request.")
                return 1
            print(
                f"Gemini smoke succeeded. Provider={result.model_provider} model={result.model_id} "
                f"requests=1 frames=1 observations={len(result.observations)}"
            )
        return 0
    except Exception as exc:  # Never print SDK exception text, which may contain sensitive details.
        print(f"Gemini smoke failed. Error category={_safe_error_code(exc)}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
