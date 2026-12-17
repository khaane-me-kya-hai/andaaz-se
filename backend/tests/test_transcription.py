from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

from app.core.config import Settings
from app.processing.transcription import (
    AudioInputError,
    TranscriptionJobFailedError,
    TranscriptionService,
    TranscriptionTimeoutError,
    transcribe_video,
)


RESULT = {
    "results": {
        "language_code": "hi-IN",
        "transcripts": [{"transcript": "डालिये नमक"}],
        "items": [
            {
                "type": "pronunciation",
                "start_time": "0.10",
                "end_time": "0.45",
                "alternatives": [{"content": "डालिये", "confidence": "0.93"}],
            },
            {"type": "punctuation", "alternatives": [{"content": ","}]},
            {
                "type": "pronunciation",
                "start_time": "0.50",
                "end_time": "0.80",
                "alternatives": [{"content": "नमक", "confidence": "0.88"}],
            },
            {"type": "punctuation", "alternatives": [{"content": "।"}]},
        ],
    }
}


class MemoryStorage:
    bucket_name = "test-bucket"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.uploads: list[tuple[str, str]] = []

    def upload_file(self, path: str | Path, key: str, *, content_type: str | None = None) -> object:
        data = Path(path).read_bytes()
        self.uploads.append((key, content_type or ""))
        self.objects[key] = data
        return object()

    def object_exists(self, key: str) -> bool:
        return key in self.objects

    def download_file(self, key: str, path: str | Path) -> Path:
        if key not in self.objects:
            raise FileNotFoundError(key)
        destination = Path(path)
        destination.write_bytes(self.objects[key])
        return destination


def make_service(
    storage: MemoryStorage,
    client: Any,
    *,
    timeout: float = 1,
    poll: float = 0.01,
) -> TranscriptionService:
    return TranscriptionService(
        storage=storage,  # type: ignore[arg-type]
        transcribe_client=client,
        config=Settings(aws_region="ap-southeast-2", aws_profile="andaaz-se", aws_s3_bucket="test-bucket"),
        timeout_seconds=timeout,
        poll_interval_seconds=poll,
        sleep=lambda _: None,
    )


def client_error(code: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


def test_transcription_uploads_wav_starts_auto_job_and_maps_word_evidence(tmp_path: Path) -> None:
    wav = tmp_path / "speech.wav"
    wav.write_bytes(b"RIFF" + b"wav data")
    storage = MemoryStorage()
    client = Mock()
    client.start_transcription_job.return_value = {
        "TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}
    }

    def download_when_job_is_started(**request: Any) -> dict[str, Any]:
        storage.objects[request["OutputKey"]] = json.dumps(RESULT, ensure_ascii=False).encode()
        return {"TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}}

    client.start_transcription_job.side_effect = download_when_job_is_started
    result = make_service(storage, client).transcribe_audio(wav, "source-video")

    assert storage.uploads[0][1] == "audio/wav"
    assert client.start_transcription_job.call_count == 1
    request = client.start_transcription_job.call_args.kwargs
    assert request["MediaFormat"] == "wav"
    assert request["Media"]["MediaFileUri"].startswith("s3://test-bucket/audio/source-video/")
    assert request["IdentifyLanguage"] is True
    assert request["LanguageOptions"] == ["hi-IN", "en-IN"]
    assert request["OutputBucketName"] == "test-bucket"
    assert request["OutputKey"] == result.result_s3_key
    assert result.language == "hi-IN"
    assert result.cache_hit is False
    assert len(result.speech_events) == 2
    first, second = result.speech_events
    assert (first.original_text, first.start_seconds, first.end_seconds) == ("डालिये,", 0.1, 0.45)
    assert first.confidence == pytest.approx(0.93)
    assert first.language == "hi-IN"
    assert first.evidence[0].uri == f"s3://test-bucket/{result.audio_s3_key}"
    assert first.evidence[0].excerpt == "डालिये,"
    assert second.original_text == "नमक।"


@pytest.mark.parametrize(("language", "request_key", "request_value"), [
    ("hi-IN", "LanguageCode", "hi-IN"),
    ("en-IN", "LanguageCode", "en-IN"),
])
def test_explicit_language_codes_are_passed_to_transcribe(
    tmp_path: Path, language: str, request_key: str, request_value: str
) -> None:
    wav = tmp_path / "speech.wav"
    wav.write_bytes(b"RIFF audio")
    storage = MemoryStorage()
    client = Mock()

    def start(**request: Any) -> dict[str, Any]:
        result = json.loads(json.dumps(RESULT))
        result["results"]["language_code"] = language
        storage.objects[request["OutputKey"]] = json.dumps(result).encode()
        return {"TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}}

    client.start_transcription_job.side_effect = start
    result = make_service(storage, client).transcribe_audio(wav, "v1", language=language)  # type: ignore[arg-type]
    assert client.start_transcription_job.call_args.kwargs[request_key] == request_value
    assert "IdentifyLanguage" not in client.start_transcription_job.call_args.kwargs
    assert result.speech_events[0].language == language


def test_cached_json_prevents_duplicate_paid_job(tmp_path: Path) -> None:
    wav = tmp_path / "speech.wav"
    wav.write_bytes(b"RIFF same audio")
    storage = MemoryStorage()
    client = Mock()
    first_service = make_service(storage, client)

    def start(**request: Any) -> dict[str, Any]:
        storage.objects[request["OutputKey"]] = json.dumps(RESULT, ensure_ascii=False).encode()
        return {"TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}}

    client.start_transcription_job.side_effect = start
    first = first_service.transcribe_audio(wav, "v1", language="hi-IN")
    second = first_service.transcribe_audio(wav, "v1", language="hi-IN")

    assert first.cache_hit is False
    assert second.cache_hit is True
    assert client.start_transcription_job.call_count == 1
    assert second.speech_events[0].original_text == "डालिये,"


def test_existing_deterministic_job_is_reused_on_name_conflict(tmp_path: Path) -> None:
    wav = tmp_path / "speech.wav"
    wav.write_bytes(b"RIFF conflict")
    storage = MemoryStorage()
    client = Mock()
    client.start_transcription_job.side_effect = client_error("ConflictException", "StartTranscriptionJob")
    client.get_transcription_job.return_value = {
        "TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}
    }
    service = make_service(storage, client)
    # The deterministic job has completed previously and its S3 output is present.
    from app.processing.transcription.service import _cache_identity

    import hashlib

    digest = hashlib.sha256(wav.read_bytes()).hexdigest()
    key = f"transcriptions/{_cache_identity(digest, 'en-IN', 'ap-southeast-2')}.json"
    storage.objects[key] = json.dumps(RESULT, ensure_ascii=False).encode()
    # Cache hit avoids an unnecessary start. Remove the object to exercise ConflictException path.
    storage.objects.pop(key)

    def on_get(**_: Any) -> dict[str, Any]:
        storage.objects[key] = json.dumps(RESULT, ensure_ascii=False).encode()
        return {"TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}}

    client.get_transcription_job.side_effect = on_get
    result = service.transcribe_audio(wav, "v1", language="en-IN")
    assert client.get_transcription_job.call_count == 1
    assert result.speech_events


def test_polling_waits_for_completion_and_maps_failed_job(tmp_path: Path) -> None:
    wav = tmp_path / "speech.wav"
    wav.write_bytes(b"RIFF poll")
    storage = MemoryStorage()
    client = Mock()
    client.start_transcription_job.return_value = {"TranscriptionJob": {"TranscriptionJobStatus": "QUEUED"}}
    def on_poll(**request: Any) -> dict[str, Any]:
        if client.get_transcription_job.call_count == 1:
            return {"TranscriptionJob": {"TranscriptionJobStatus": "IN_PROGRESS"}}
        else:
            output_key = client.start_transcription_job.call_args.kwargs["OutputKey"]
            storage.objects[output_key] = json.dumps(RESULT, ensure_ascii=False).encode()
            return {"TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}}

    client.get_transcription_job.side_effect = on_poll
    make_service(storage, client).transcribe_audio(wav, "v1", language="hi-IN")
    assert client.get_transcription_job.call_count == 2

    client = Mock()
    client.start_transcription_job.return_value = {"TranscriptionJob": {"TranscriptionJobStatus": "FAILED", "FailureReason": "invalid input"}}
    client.get_transcription_job.return_value = {
        "TranscriptionJob": {"TranscriptionJobStatus": "FAILED", "FailureReason": "invalid input"}
    }
    failed_wav = tmp_path / "failed.wav"
    failed_wav.write_bytes(b"RIFF failed job")
    with pytest.raises(TranscriptionJobFailedError, match="invalid input"):
        make_service(storage, client).transcribe_audio(failed_wav, "v2", language="hi-IN")


def test_throttling_is_retried_and_poll_timeout_is_bounded(tmp_path: Path) -> None:
    wav = tmp_path / "speech.wav"
    wav.write_bytes(b"RIFF throttle")
    storage = MemoryStorage()
    client = Mock()
    client.get_transcription_job.return_value = {
        "TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}
    }
    from app.processing.transcription.service import TranscriptionService

    service = TranscriptionService(
        storage=storage,  # type: ignore[arg-type]
        transcribe_client=client,
        config=Settings(aws_region="ap-southeast-2", aws_s3_bucket="test-bucket"),
        timeout_seconds=1,
        poll_interval_seconds=0.1,
        sleep=lambda _: None,
    )

    def create_result(**request: Any) -> dict[str, Any]:
        storage.objects[request["OutputKey"]] = json.dumps(RESULT, ensure_ascii=False).encode()
        return {"TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}}

    calls = 0

    def throttle_once(**request: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise client_error("ThrottlingException", "StartTranscriptionJob")
        return create_result(**request)

    client.start_transcription_job.side_effect = throttle_once
    service.transcribe_audio(wav, "v1", language="hi-IN")
    assert client.start_transcription_job.call_count == 2

    queued = Mock()
    queued.start_transcription_job.return_value = {"TranscriptionJob": {"TranscriptionJobStatus": "QUEUED"}}
    queued.get_transcription_job.return_value = {"TranscriptionJob": {"TranscriptionJobStatus": "IN_PROGRESS"}}
    ticking = iter([0.0, 0.0, 0.2, 0.4, 0.6, 0.8, 1.0, 1.1, 1.2])
    timeout_service = TranscriptionService(
        storage=storage,  # type: ignore[arg-type]
        transcribe_client=queued,
        config=Settings(aws_s3_bucket="test-bucket"),
        timeout_seconds=1,
        poll_interval_seconds=0.1,
        sleep=lambda _: None,
        monotonic=lambda: next(ticking),
    )
    with pytest.raises(TranscriptionTimeoutError):
        timeout_service.transcribe_audio(wav, "timeout-video", language="en-IN")


def test_missing_or_invalid_audio_and_silent_video_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = MemoryStorage()
    client = Mock()
    service = make_service(storage, client)
    with pytest.raises(AudioInputError, match="missing or empty"):
        service.transcribe_audio(tmp_path / "missing.wav", "v1")
    mp3 = tmp_path / "not-wav.mp3"
    mp3.write_bytes(b"audio")
    with pytest.raises(AudioInputError, match="must be .* WAV"):
        service.transcribe_audio(mp3, "v1")
    client.start_transcription_job.assert_not_called()

    from app.processing import media

    monkeypatch.setattr(media, "extract_audio", lambda *_: None)
    with pytest.raises(AudioInputError, match="no audio stream"):
        transcribe_video(tmp_path / "silent.mp4", "silent-video", tmp_path)


def test_transcribe_video_reuses_ffmpeg_audio_extraction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wav = tmp_path / "extracted.wav"
    wav.write_bytes(b"RIFF extracted audio")
    from app.processing import media
    from app.processing.transcription import service as service_module

    extract = Mock(return_value=wav)
    monkeypatch.setattr(media, "extract_audio", extract)
    monkeypatch.setattr(service_module, "transcribe_audio", Mock(return_value="result"))
    result = transcribe_video(tmp_path / "source.mp4", "source-video", tmp_path / "artifacts")
    extract.assert_called_once_with(tmp_path / "source.mp4", tmp_path / "artifacts")
    assert result == "result"


def test_transcribe_client_uses_configured_profile_and_region(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.processing.transcription import service as service_module

    client = Mock()
    session = Mock()
    session.client.return_value = client
    session_factory = Mock(return_value=session)
    monkeypatch.setattr(service_module.boto3, "Session", session_factory)
    storage = MemoryStorage()
    service = TranscriptionService(
        storage=storage,  # type: ignore[arg-type]
        config=Settings(aws_region="ap-southeast-2", aws_profile="andaaz-se", aws_s3_bucket="test-bucket"),
    )
    service._client()
    session_factory.assert_called_once_with(profile_name="andaaz-se")
    assert session.client.call_args.args == ("transcribe",)
    assert session.client.call_args.kwargs["region_name"] == "ap-southeast-2"
    assert "aws_access_key_id" not in session.client.call_args.kwargs


def test_result_without_timestamps_is_rejected(tmp_path: Path) -> None:
    wav = tmp_path / "speech.wav"
    wav.write_bytes(b"RIFF output")
    storage = MemoryStorage()
    client = Mock()

    def start(**request: Any) -> dict[str, Any]:
        storage.objects[request["OutputKey"]] = json.dumps({"results": {"items": [{"type": "pronunciation", "alternatives": [{"content": "word"}]}]}}).encode()
        return {"TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}}

    client.start_transcription_job.side_effect = start
    from app.processing.transcription import TranscriptionResultError

    with pytest.raises(TranscriptionResultError, match="no valid timestamps"):
        make_service(storage, client).transcribe_audio(wav, "v1", language="en-IN")
