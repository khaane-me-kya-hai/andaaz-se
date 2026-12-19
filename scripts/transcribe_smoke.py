"""Operator-run local/S3 Transcribe smoke test. AWS and paid calls are opt-in."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
BACKEND_PATH = REPOSITORY_ROOT / "backend"
if str(BACKEND_PATH) not in sys.path:
    sys.path.insert(0, str(BACKEND_PATH))

from app.core.config import settings
from app.processing.media import extract_audio, probe_video
from app.processing.transcription import transcribe_audio
from app.storage.keys import generate_transcription_audio_key
from app.storage.s3 import S3Storage, get_s3_storage

SMOKE_MAX_DURATION_SECONDS = 60.0


def _safe_video_id(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", value).strip("-_-")[:80]
    return safe or "tacitbench-smoke"


def _audio_details(path: Path) -> dict[str, Any]:
    try:
        with wave.open(str(path), "rb") as audio:
            details = {
                "channels": audio.getnchannels(),
                "sample_width_bytes": audio.getsampwidth(),
                "sample_rate_hz": audio.getframerate(),
                "duration_seconds": audio.getnframes() / audio.getframerate(),
                "compression": audio.getcomptype(),
            }
    except (OSError, wave.Error, EOFError) as exc:
        raise ValueError(f"Extracted audio is not a valid WAV file: {exc}") from exc
    if (
        details["channels"] != 1
        or details["sample_width_bytes"] != 2
        or details["sample_rate_hz"] != 16000
        or details["compression"] != "NONE"
    ):
        raise ValueError("Extracted WAV is not 16 kHz, mono, 16-bit PCM")
    if not 0.5 <= details["duration_seconds"] <= SMOKE_MAX_DURATION_SECONDS:
        raise ValueError(
            f"Smoke test requires audio duration between 0.5 and {SMOKE_MAX_DURATION_SECONDS:g} seconds"
        )
    return details


def run_smoke(
    *,
    video_path: str | Path | None,
    s3_key: str | None,
    output_dir: str | Path,
    report_path: str | Path,
    video_id: str | None = None,
    language: str = "auto",
    allow_aws: bool = False,
    allow_paid_transcription: bool = False,
    storage: S3Storage | None = None,
) -> dict[str, Any]:
    """Inspect local media by default, optionally staging S3 and transcribing up to 60s."""
    if (video_path is None) == (s3_key is None):
        raise ValueError("Provide exactly one of video_path or s3_key")
    if allow_paid_transcription and not allow_aws:
        raise ValueError("Paid transcription requires both allow_aws and allow_paid_transcription")
    if s3_key and not s3_key.startswith("videos/"):
        raise ValueError("S3 smoke-test input must be an original object key under videos/")

    report: dict[str, Any] = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "dry_run" if not allow_aws else "running",
        "aws_calls_enabled": allow_aws,
        "paid_transcription_enabled": allow_paid_transcription,
        "smoke_max_audio_duration_seconds": SMOKE_MAX_DURATION_SECONDS,
        "source": {"local_path": str(Path(video_path).resolve()) if video_path else None, "s3_key": s3_key},
        "aws_region": settings.aws_region,
        "language_mode": language,
        "video_metadata": None,
        "audio": None,
        "transcription": None,
        "error": None,
    }

    active_storage = storage
    try:
        with tempfile.TemporaryDirectory(prefix="andaaz-se-smoke-") as temporary_dir:
            if s3_key:
                if not allow_aws:
                    report["status"] = "dry_run_requires_aws_for_s3_source"
                    return _write_report(report, report_path)
                active_storage = active_storage or get_s3_storage()
                local_video = Path(temporary_dir) / Path(s3_key).name
                active_storage.download_file(s3_key, local_video)
            else:
                local_video = Path(video_path).expanduser().resolve()  # type: ignore[arg-type]

            metadata = probe_video(local_video)
            report["video_metadata"] = metadata.model_dump(mode="json")
            if metadata.duration_seconds > SMOKE_MAX_DURATION_SECONDS:
                raise ValueError(
                    f"Smoke test requires video duration no longer than {SMOKE_MAX_DURATION_SECONDS:g} seconds"
                )
            if not metadata.has_audio:
                raise ValueError("Video has no audio stream to transcribe")
            audio_path = extract_audio(local_video, output_dir)
            if audio_path is None:
                raise ValueError("FFmpeg did not return an audio artifact")
            audio_info = _audio_details(audio_path)
            report["audio"] = {
                **audio_info,
                "local_path": str(audio_path),
            }

            if allow_aws and not allow_paid_transcription:
                active_storage = active_storage or get_s3_storage()
                identifier = _safe_video_id(video_id or local_video.stem)
                audio_hash = hashlib.sha256(Path(audio_path).read_bytes()).hexdigest()
                audio_key = generate_transcription_audio_key(identifier, audio_hash)
                active_storage.upload_file(audio_path, audio_key, content_type="audio/wav")
                report["audio"]["s3_key"] = audio_key
                report["status"] = "s3_upload_smoke_succeeded"
            elif allow_paid_transcription:
                active_storage = active_storage or get_s3_storage()
                identifier = _safe_video_id(video_id or local_video.stem)
                result = transcribe_audio(
                    audio_path,
                    identifier,
                    language=language,  # type: ignore[arg-type]
                    storage=active_storage,
                    max_audio_duration_seconds=SMOKE_MAX_DURATION_SECONDS,
                )
                report["transcription"] = result.model_dump(mode="json")
                report["status"] = "transcription_succeeded"
            else:
                report["status"] = "dry_run_succeeded"
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = f"{type(exc).__name__}: {exc}"
    return _write_report(report, report_path)


def _write_report(report: dict[str, Any], report_path: str | Path) -> dict[str, Any]:
    destination = Path(report_path).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    report["report_path"] = str(destination)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(destination)
    return report


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--video-path", type=Path, help="local video path, anywhere on disk")
    source.add_argument("--s3-key", help="existing original object key under videos/")
    parser.add_argument("--video-id", help="manifest video_id, defaults to local filename/key stem")
    parser.add_argument(
        "--language", choices=("auto", "auto-multi", "hi-IN", "en-IN"), default="auto"
    )
    parser.add_argument("--output-dir", type=Path, default=REPOSITORY_ROOT / ".cache" / "smoke-media")
    parser.add_argument(
        "--report", type=Path, default=REPOSITORY_ROOT / ".cache" / "transcription-smoke-report.json"
    )
    parser.add_argument("--allow-aws", action="store_true", help="allow S3 API operations")
    parser.add_argument(
        "--allow-paid-transcription",
        action="store_true",
        help="separately allow an Amazon Transcribe batch job (requires --allow-aws)",
    )
    return parser


def main() -> int:
    args = _parser().parse_args()
    report = run_smoke(
        video_path=args.video_path,
        s3_key=args.s3_key,
        output_dir=args.output_dir,
        report_path=args.report,
        video_id=args.video_id,
        language=args.language,
        allow_aws=args.allow_aws,
        allow_paid_transcription=args.allow_paid_transcription,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
