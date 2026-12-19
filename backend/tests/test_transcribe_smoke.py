from __future__ import annotations

import json
import wave
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.processing.media.models import VideoMetadata
from scripts import transcribe_smoke


def write_wav(path: Path, duration: int) -> None:
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\0\0" * (16000 * duration))


def configure_local_media(monkeypatch: pytest.MonkeyPatch, audio_path: Path) -> None:
    source_metadata = VideoMetadata(
        duration_seconds=5,
        width=640,
        height=360,
        frame_rate=30,
        has_audio=True,
        video_codec="h264",
        audio_codec="aac",
    )
    monkeypatch.setattr(transcribe_smoke, "probe_video", Mock(return_value=source_metadata))
    monkeypatch.setattr(transcribe_smoke, "extract_audio", Mock(return_value=audio_path))


def test_default_smoke_is_dry_run_and_writes_local_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "dish.mp4"
    video.write_bytes(b"video placeholder")
    audio = tmp_path / "dish.wav"
    write_wav(audio, 5)
    configure_local_media(monkeypatch, audio)
    storage_factory = Mock(side_effect=AssertionError("AWS must not be touched in dry-run"))
    monkeypatch.setattr(transcribe_smoke, "get_s3_storage", storage_factory)
    transcribe = Mock(side_effect=AssertionError("paid job must not be called"))
    monkeypatch.setattr(transcribe_smoke, "transcribe_audio", transcribe)

    report_file = tmp_path / "report.json"
    report = transcribe_smoke.run_smoke(
        video_path=video,
        s3_key=None,
        output_dir=tmp_path / "artifacts",
        report_path=report_file,
    )

    assert report["status"] == "dry_run_succeeded"
    assert report["aws_calls_enabled"] is False
    assert report["audio"]["duration_seconds"] == 5
    assert json.loads(report_file.read_text(encoding="utf-8"))["status"] == "dry_run_succeeded"
    storage_factory.assert_not_called()
    transcribe.assert_not_called()


def test_s3_key_dry_run_does_not_access_aws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage_factory = Mock(side_effect=AssertionError("S3 must remain disabled"))
    monkeypatch.setattr(transcribe_smoke, "get_s3_storage", storage_factory)
    report = transcribe_smoke.run_smoke(
        video_path=None,
        s3_key="videos/source/file/original.mp4",
        output_dir=tmp_path / "artifacts",
        report_path=tmp_path / "report.json",
    )
    assert report["status"] == "dry_run_requires_aws_for_s3_source"
    storage_factory.assert_not_called()


def test_smoke_refuses_audio_longer_than_sixty_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video = tmp_path / "dish.mp4"
    video.write_bytes(b"video placeholder")
    audio = tmp_path / "dish.wav"
    write_wav(audio, 61)
    configure_local_media(monkeypatch, audio)
    report = transcribe_smoke.run_smoke(
        video_path=video,
        s3_key=None,
        output_dir=tmp_path / "artifacts",
        report_path=tmp_path / "report.json",
    )
    assert report["status"] == "failed"
    assert "60 seconds" in report["error"]


def test_smoke_refuses_video_longer_than_sixty_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video = tmp_path / "dish.mp4"
    video.write_bytes(b"video placeholder")
    audio = tmp_path / "dish.wav"
    write_wav(audio, 5)
    configure_local_media(monkeypatch, audio)
    monkeypatch.setattr(
        transcribe_smoke,
        "probe_video",
        Mock(return_value=VideoMetadata(
            duration_seconds=61, width=640, height=360, frame_rate=30, has_audio=True,
            video_codec="h264", audio_codec="aac",
        )),
    )
    report = transcribe_smoke.run_smoke(
        video_path=video,
        s3_key=None,
        output_dir=tmp_path / "artifacts",
        report_path=tmp_path / "report.json",
    )
    assert report["status"] == "failed"
    assert "video duration" in report["error"]


def test_paid_transcription_requires_two_opt_ins(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="requires both"):
        transcribe_smoke.run_smoke(
            video_path=tmp_path / "dish.mp4",
            s3_key=None,
            output_dir=tmp_path,
            report_path=tmp_path / "report.json",
            allow_paid_transcription=True,
            allow_aws=False,
        )


def test_paid_opt_in_passes_explicit_sixty_second_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video = tmp_path / "dish.mp4"
    video.write_bytes(b"video placeholder")
    audio = tmp_path / "dish.wav"
    write_wav(audio, 10)
    configure_local_media(monkeypatch, audio)
    storage = Mock()
    result = Mock()
    result.model_dump.return_value = {"speech_events": []}
    paid = Mock(return_value=result)
    monkeypatch.setattr(transcribe_smoke, "transcribe_audio", paid)

    report = transcribe_smoke.run_smoke(
        video_path=video,
        s3_key=None,
        output_dir=tmp_path / "artifacts",
        report_path=tmp_path / "report.json",
        allow_aws=True,
        allow_paid_transcription=True,
        storage=storage,
    )

    assert report["status"] == "transcription_succeeded"
    assert paid.call_args.kwargs["max_audio_duration_seconds"] == 60
    assert paid.call_args.kwargs["storage"] is storage
