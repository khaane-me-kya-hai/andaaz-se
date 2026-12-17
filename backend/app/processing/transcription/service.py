"""Amazon Transcribe batch processing for locally extracted WAV audio."""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
import time
import wave
from pathlib import Path
from typing import Any, Callable, Literal

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from pydantic import Field

from app.core.config import Settings, settings
from app.schemas import (
    ContractId,
    ContractModel,
    EvidenceReference,
    EvidenceSourceKind,
    SpeechEvent,
)
from app.storage.keys import generate_transcription_audio_key
from app.storage.s3 import (
    S3ConfigurationError,
    S3Storage,
    S3StorageError,
    get_s3_storage,
)


class TranscriptionError(RuntimeError):
    """Base class for actionable transcription failures."""


class AudioInputError(TranscriptionError):
    """The extracted transcription audio is unavailable or invalid."""


class AudioDurationLimitError(AudioInputError):
    """Audio exceeded the configured maximum duration."""


class TranscriptionJobFailedError(TranscriptionError):
    """Amazon Transcribe reported a terminal job failure."""


class TranscriptionTimeoutError(TranscriptionError):
    """The batch job did not finish before the configured deadline."""


class TranscriptionResultError(TranscriptionError):
    """The stored AWS transcription result could not be interpreted."""


TranscriptionLanguage = Literal["auto", "auto-multi", "hi-IN", "en-IN"]
_CACHE_VERSION = 1
_LANGUAGE_OPTIONS = ("hi-IN", "en-IN")
_SEGMENT_MAX_GAP_SECONDS = 1.0
_TRANSIENT_CODES = {
    "Throttling",
    "ThrottlingException",
    "TooManyRequestsException",
    "RequestLimitExceeded",
    "InternalFailure",
    "ServiceUnavailable",
}


class TranscriptionResult(ContractModel):
    source_video_id: ContractId
    audio_sha256: str
    language: str | None
    job_name: str
    audio_s3_key: str
    result_s3_key: str
    cache_hit: bool
    word_events: list[SpeechEvent] = Field(default_factory=list)
    speech_events: list[SpeechEvent] = Field(default_factory=list)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as audio:
            for block in iter(lambda: audio.read(1024 * 1024), b""):
                digest.update(block)
    except OSError as exc:
        raise AudioInputError(f"Could not read extracted audio file: {path}") from exc
    return digest.hexdigest()


def _cache_identity(
    audio_sha256: str,
    language: TranscriptionLanguage,
    region_name: str,
) -> str:
    language_options = list(_LANGUAGE_OPTIONS) if language in {"auto", "auto-multi"} else []
    payload = json.dumps(
        {
            "schema": _CACHE_VERSION,
            "audio_sha256": audio_sha256,
            "language": language,
            "language_options": language_options,
            "region": region_name,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _job_name(cache_key: str) -> str:
    return f"andaaz-se-{cache_key[:48]}"


def _client_error_code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", "Unknown"))


def _as_transcription_error(operation: str, exc: Exception) -> TranscriptionError:
    if isinstance(exc, ClientError):
        code = _client_error_code(exc)
        if code in {"NoSuchBucket", "NotFound", "ResourceNotFoundException"}:
            return TranscriptionError(f"Transcribe {operation} could not find the requested resource")
        if code in {"AccessDenied", "AccessDeniedException", "UnauthorizedException"}:
            return TranscriptionError(f"Transcribe {operation} was denied. Check the IAM policy")
        if code in {"LimitExceededException", "ConflictException"}:
            return TranscriptionError(f"Transcribe {operation} was rejected with AWS error {code}")
        return TranscriptionError(f"Transcribe {operation} failed with AWS error {code}")
    if isinstance(exc, NoCredentialsError):
        return TranscriptionError("AWS credentials were not found in the configured profile/provider chain")
    return TranscriptionError(f"Transcribe {operation} failed: {type(exc).__name__}")


class TranscriptionService:
    """Upload WAV, reuse cached batch outputs, and map AWS results to SpeechEvents."""

    def __init__(
        self,
        *,
        storage: S3Storage | None = None,
        transcribe_client: Any | None = None,
        config: Settings | None = None,
        max_audio_duration_seconds: float | None = None,
        poll_interval_seconds: float | None = None,
        timeout_seconds: float | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or settings
        if storage is not None:
            self.storage = storage
        elif config is None:
            self.storage = get_s3_storage()
        else:
            self.storage = S3Storage(config=self.config)
        self._transcribe_client = transcribe_client
        self.poll_interval_seconds = (
            poll_interval_seconds
            if poll_interval_seconds is not None
            else self.config.aws_transcribe_poll_interval_seconds
        )
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else self.config.aws_transcribe_timeout_seconds
        )
        configured_limit = self.config.aws_transcribe_max_audio_duration_seconds
        requested_limit = (
            max_audio_duration_seconds
            if max_audio_duration_seconds is not None
            else configured_limit
        )
        self.max_audio_duration_seconds = min(requested_limit, configured_limit)
        if not math.isfinite(self.poll_interval_seconds) or self.poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be a positive finite number")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be a positive finite number")
        if not math.isfinite(self.max_audio_duration_seconds) or self.max_audio_duration_seconds <= 0:
            raise ValueError("max_audio_duration_seconds must be a positive finite number")
        self._sleep = sleep
        self._monotonic = monotonic

    def _client(self) -> Any:
        if self._transcribe_client is None:
            try:
                session = (
                    boto3.Session(profile_name=self.config.aws_profile)
                    if self.config.aws_profile
                    else boto3
                )
                self._transcribe_client = session.client(
                    "transcribe",
                    region_name=self.config.aws_region,
                    config=Config(retries={"max_attempts": 3, "mode": "standard"}),
                )
            except (BotoCoreError, NoCredentialsError) as exc:
                raise _as_transcription_error("client initialization", exc) from exc
        return self._transcribe_client

    def _download_result(self, key: str) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="andaaz-transcription-") as directory:
            local_json = Path(directory) / "transcription.json"
            try:
                self.storage.download_file(key, local_json)
                value = json.loads(local_json.read_text(encoding="utf-8"))
            except (S3StorageError, OSError, json.JSONDecodeError) as exc:
                raise TranscriptionResultError(
                    f"Could not read transcription result from S3 key {key}: {exc}"
                ) from exc
        if not isinstance(value, dict):
            raise TranscriptionResultError("Transcription JSON must contain an object")
        return value

    def _submit_or_reuse(self, request: dict[str, Any], job_name: str) -> dict[str, Any]:
        client = self._client()

        def get_existing_job() -> dict[str, Any]:
            try:
                return client.get_transcription_job(TranscriptionJobName=job_name)
            except (BotoCoreError, ClientError) as lookup_exc:
                raise _as_transcription_error("existing job lookup", lookup_exc) from lookup_exc

        try:
            return client.start_transcription_job(**request)
        except ClientError as exc:
            code = _client_error_code(exc)
            if code == "ConflictException":
                # A deterministic name means an earlier run already submitted this exact job.
                return get_existing_job()
            if code not in _TRANSIENT_CODES:
                raise _as_transcription_error("job submission", exc) from exc

            deadline = self._monotonic() + self.timeout_seconds
            delay = 0.5
            while True:
                remaining = deadline - self._monotonic()
                if remaining <= 0:
                    raise TranscriptionTimeoutError("Transcribe throttled job submission until timeout") from exc
                self._sleep(min(delay, remaining))
                try:
                    return client.start_transcription_job(**request)
                except ClientError as retry_exc:
                    retry_code = _client_error_code(retry_exc)
                    if retry_code == "ConflictException":
                        return get_existing_job()
                    if retry_code not in _TRANSIENT_CODES:
                        raise _as_transcription_error("job submission", retry_exc) from retry_exc
                    delay = min(delay * 2, 8.0)
                except BotoCoreError as retry_exc:
                    raise _as_transcription_error("job submission", retry_exc) from retry_exc

    def _poll_job(self, job_name: str) -> dict[str, Any]:
        deadline = self._monotonic() + self.timeout_seconds
        delay = self.poll_interval_seconds
        while True:
            if self._monotonic() >= deadline:
                raise TranscriptionTimeoutError(
                    f"Transcribe job {job_name} did not finish within {self.timeout_seconds:g} seconds"
                )
            try:
                response = self._client().get_transcription_job(TranscriptionJobName=job_name)
            except ClientError as exc:
                if _client_error_code(exc) not in _TRANSIENT_CODES:
                    raise _as_transcription_error("job polling", exc) from exc
                response = None
            except BotoCoreError as exc:
                raise _as_transcription_error("job polling", exc) from exc

            if response is not None:
                job = response.get("TranscriptionJob") or {}
                status = job.get("TranscriptionJobStatus")
                if status == "COMPLETED":
                    return response
                if status == "FAILED":
                    reason = job.get("FailureReason") or "No failure reason provided"
                    raise TranscriptionJobFailedError(f"Transcribe job {job_name} failed: {reason}")
                if status not in {"QUEUED", "IN_PROGRESS"}:
                    raise TranscriptionError(
                        f"Transcribe job {job_name} returned unexpected status {status!r}"
                    )
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                continue
            self._sleep(min(delay, remaining))
            delay = min(max(delay, 1.0) * 1.5, 15.0)

    @staticmethod
    def _speech_events(
        payload: dict[str, Any],
        *,
        source_video_id: ContractId,
        audio_sha256: str,
        language: str | None,
        audio_uri: str,
    ) -> list[SpeechEvent]:
        results = payload.get("results")
        items = results.get("items") if isinstance(results, dict) else None
        if not isinstance(items, list):
            raise TranscriptionResultError("Transcription JSON has no timestamped results.items")
        language_codes = results.get("language_codes")
        has_multiple_detected_languages = (
            language == "auto-multi"
            and isinstance(language_codes, list)
            and len(language_codes) > 1
        )
        resolved_language = None if has_multiple_detected_languages else results.get("language_code")
        if not isinstance(resolved_language, str):
            resolved_language = language
        words: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            alternatives = item.get("alternatives") or []
            if not alternatives or not isinstance(alternatives[0], dict):
                continue
            content = alternatives[0].get("content")
            if not isinstance(content, str) or not content:
                continue
            if item.get("type") == "punctuation":
                if words:
                    words[-1]["text"] += content
                    words[-1]["excerpt"] += content
                continue
            if item.get("type") != "pronunciation":
                continue
            try:
                start = float(item["start_time"])
                end = float(item["end_time"])
            except (KeyError, TypeError, ValueError) as exc:
                raise TranscriptionResultError("A recognized word has no valid timestamps") from exc
            if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end < start:
                raise TranscriptionResultError("A recognized word has invalid timestamps")
            confidence_value = alternatives[0].get("confidence")
            try:
                confidence = float(confidence_value) if confidence_value is not None else None
            except (TypeError, ValueError):
                confidence = None
            if confidence is not None and (not math.isfinite(confidence) or not 0 <= confidence <= 1):
                confidence = None
            item_language = item.get("language_code")
            words.append(
                {
                    "text": content,
                    "excerpt": content,
                    "start": start,
                    "end": end,
                    "confidence": confidence,
                    "language": item_language if isinstance(item_language, str) else resolved_language,
                }
            )

        events: list[SpeechEvent] = []
        for index, word in enumerate(words):
            event_id = f"{source_video_id}:transcribe:{audio_sha256[:12]}:{index}"
            evidence = EvidenceReference(
                id=f"{event_id}:audio",
                source_kind=EvidenceSourceKind.SPEECH,
                source_id=source_video_id,
                start_seconds=word["start"],
                end_seconds=word["end"],
                uri=audio_uri,
                excerpt=word["excerpt"],
            )
            events.append(
                SpeechEvent(
                    id=event_id,
                    start_seconds=word["start"],
                    end_seconds=word["end"],
                    original_text=word["text"],
                    language=word["language"],
                    confidence=word["confidence"],
                    evidence=[evidence],
                )
            )
        return events

    @staticmethod
    def _speech_segments(
        words: list[SpeechEvent], *, source_video_id: ContractId, audio_sha256: str
    ) -> list[SpeechEvent]:
        """Group raw words by sentence punctuation or a pause over one second."""
        groups: list[list[SpeechEvent]] = []
        current: list[SpeechEvent] = []
        for word in words:
            if current and word.start_seconds - current[-1].end_seconds > _SEGMENT_MAX_GAP_SECONDS:
                groups.append(current)
                current = []
            current.append(word)
            if word.original_text.rstrip().endswith((".", "?", "!", "।", "॥")):
                groups.append(current)
                current = []
        if current:
            groups.append(current)

        segments: list[SpeechEvent] = []
        for index, group in enumerate(groups):
            segment_id = f"{source_video_id}:transcribe:{audio_sha256[:12]}:segment:{index}"
            languages = {word.language for word in group}
            segment_language = next(iter(languages)) if len(languages) == 1 else None
            evidence = [
                reference.model_copy(update={"id": f"{segment_id}:evidence:{position}"})
                for position, word in enumerate(group)
                for reference in word.evidence
            ]
            segments.append(
                SpeechEvent(
                    id=segment_id,
                    start_seconds=group[0].start_seconds,
                    end_seconds=group[-1].end_seconds,
                    original_text=" ".join(word.original_text for word in group),
                    language=segment_language,
                    confidence=None,
                    evidence=evidence,
                )
            )
        return segments

    def _validate_wav(self, path: Path, max_duration_seconds: float | None = None) -> float:
        try:
            with wave.open(str(path), "rb") as audio:
                channels = audio.getnchannels()
                sample_width = audio.getsampwidth()
                sample_rate = audio.getframerate()
                frame_count = audio.getnframes()
                compression = audio.getcomptype()
        except (OSError, wave.Error, EOFError) as exc:
            raise AudioInputError(f"Audio is not a readable PCM WAV file: {path}") from exc
        if channels != 1 or sample_width != 2 or sample_rate != 16000 or compression != "NONE":
            raise AudioInputError("WAV must be uncompressed 16-bit PCM, 16 kHz, mono audio")
        if frame_count <= 0:
            raise AudioInputError("WAV contains no audio samples")
        duration = frame_count / sample_rate
        if duration < 0.5:
            raise AudioInputError("WAV audio must be at least 0.5 seconds long")
        duration_limit = min(
            self.max_audio_duration_seconds,
            max_duration_seconds if max_duration_seconds is not None else self.max_audio_duration_seconds,
        )
        if not math.isfinite(duration_limit) or duration_limit <= 0:
            raise ValueError("max_audio_duration_seconds must be positive and finite")
        if duration > duration_limit:
            raise AudioDurationLimitError(
                f"Audio duration {duration:.2f}s exceeds the configured limit "
                f"of {duration_limit:.2f}s"
            )
        return duration

    def _make_result(
        self,
        payload: dict[str, Any],
        *,
        source_video_id: ContractId,
        audio_sha256: str,
        language: TranscriptionLanguage,
        audio_key: str,
        result_key: str,
        bucket: str,
        cache_hit: bool,
    ) -> TranscriptionResult:
        results = payload.get("results") or {}
        language_codes = results.get("language_codes")
        has_multiple_detected_languages = (
            language == "auto-multi"
            and isinstance(language_codes, list)
            and len(language_codes) > 1
        )
        detected_language = None if has_multiple_detected_languages else results.get("language_code")
        if not isinstance(detected_language, str):
            language_codes = results.get("language_codes")
            if isinstance(language_codes, list) and len(language_codes) == 1:
                language_record = language_codes[0]
                if isinstance(language_record, dict):
                    detected_language = language_record.get("language_code")
        if not isinstance(detected_language, str):
            detected_language = language if language in {"hi-IN", "en-IN"} else None
        words = self._speech_events(
            payload,
            source_video_id=source_video_id,
            audio_sha256=audio_sha256,
            language=detected_language,
            audio_uri=f"s3://{bucket}/{audio_key}",
        )
        cache_key = _cache_identity(audio_sha256, language, self.config.aws_region)
        return TranscriptionResult(
            source_video_id=source_video_id,
            audio_sha256=audio_sha256,
            language=detected_language,
            job_name=_job_name(cache_key),
            audio_s3_key=audio_key,
            result_s3_key=result_key,
            cache_hit=cache_hit,
            word_events=words,
            speech_events=self._speech_segments(
                words, source_video_id=source_video_id, audio_sha256=audio_sha256
            ),
        )

    def transcribe_audio(
        self,
        audio_path: str | Path,
        source_video_id: ContractId,
        *,
        language: TranscriptionLanguage = "auto",
        max_audio_duration_seconds: float | None = None,
    ) -> TranscriptionResult:
        """Upload a 16 kHz WAV and return cached or newly transcribed word events."""
        path = Path(audio_path).expanduser()
        if not path.is_file() or path.stat().st_size == 0:
            raise AudioInputError(f"Extracted WAV audio is missing or empty: {path}")
        if path.suffix.lower() != ".wav":
            raise AudioInputError("Amazon Transcribe input must be the FFmpeg-extracted WAV file")
        if language not in {"auto", "auto-multi", "hi-IN", "en-IN"}:
            raise ValueError("language must be 'auto', 'auto-multi', 'hi-IN', 'en-IN'")
        self._validate_wav(path, max_audio_duration_seconds)

        audio_hash = _file_sha256(path)
        cache_key = _cache_identity(audio_hash, language, self.config.aws_region)
        job_name = _job_name(cache_key)
        audio_key = generate_transcription_audio_key(source_video_id, audio_hash)
        result_key = f"transcriptions/{cache_key}.json"
        bucket = self.storage.bucket_name
        if not bucket:
            raise S3ConfigurationError("AWS_S3_BUCKET must be configured before transcription")

        try:
            has_cached_result = self.storage.object_exists(result_key)
            has_audio = self.storage.object_exists(audio_key) if has_cached_result else False
            if has_cached_result and has_audio:
                payload = self._download_result(result_key)
                return self._make_result(
                    payload,
                    source_video_id=source_video_id,
                    audio_sha256=audio_hash,
                    language=language,
                    audio_key=audio_key,
                    result_key=result_key,
                    bucket=bucket,
                    cache_hit=True,
                )
            if not has_audio:
                self.storage.upload_file(path, audio_key, content_type="audio/wav")
        except S3StorageError as exc:
            raise TranscriptionError(f"Could not stage or load transcription artifacts: {exc}") from exc

        request: dict[str, Any] = {
            "TranscriptionJobName": job_name,
            "Media": {"MediaFileUri": f"s3://{bucket}/{audio_key}"},
            "MediaFormat": "wav",
            "OutputBucketName": bucket,
            "OutputKey": result_key,
        }
        if language == "auto":
            request["IdentifyLanguage"] = True
            request["LanguageOptions"] = list(_LANGUAGE_OPTIONS)
        elif language == "auto-multi":
            request["IdentifyMultipleLanguages"] = True
            request["LanguageOptions"] = list(_LANGUAGE_OPTIONS)
        else:
            request["LanguageCode"] = language
        try:
            submitted = self._submit_or_reuse(request, job_name)
            job = submitted.get("TranscriptionJob") or {}
            status = job.get("TranscriptionJobStatus")
            if status == "FAILED":
                reason = job.get("FailureReason") or "No failure reason provided"
                raise TranscriptionJobFailedError(f"Transcribe job {job_name} failed: {reason}")
            if status != "COMPLETED":
                self._poll_job(job_name)
            payload = self._download_result(result_key)
        except (TranscriptionError, S3StorageError):
            raise
        except (BotoCoreError, ClientError) as exc:
            raise _as_transcription_error("job execution", exc) from exc

        return self._make_result(
            payload,
            source_video_id=source_video_id,
            audio_sha256=audio_hash,
            language=language,
            audio_key=audio_key,
            result_key=result_key,
            bucket=bucket,
            cache_hit=False,
        )


def transcribe_audio(
    audio_path: str | Path,
    source_video_id: ContractId,
    *,
    language: TranscriptionLanguage = "auto",
    storage: S3Storage | None = None,
    transcribe_client: Any | None = None,
    config: Settings | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    max_audio_duration_seconds: float | None = None,
) -> TranscriptionResult:
    """Transcribe an already extracted WAV using S3 and Amazon Transcribe batch jobs."""
    return TranscriptionService(
        storage=storage,
        transcribe_client=transcribe_client,
        config=config,
        timeout_seconds=timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
        max_audio_duration_seconds=max_audio_duration_seconds,
    ).transcribe_audio(audio_path, source_video_id, language=language)


def transcribe_video(
    video_path: str | Path,
    source_video_id: ContractId,
    output_dir: str | Path,
    *,
    language: TranscriptionLanguage = "auto",
    storage: S3Storage | None = None,
    transcribe_client: Any | None = None,
    config: Settings | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    max_audio_duration_seconds: float | None = None,
) -> TranscriptionResult:
    """Extract synchronized WAV with the existing FFmpeg module, then transcribe it."""
    from app.processing.media import MediaProcessingError, extract_audio

    try:
        audio_path = extract_audio(video_path, output_dir)
    except MediaProcessingError as exc:
        raise AudioInputError(f"Could not extract transcription audio: {exc}") from exc
    if audio_path is None:
        raise AudioInputError("The source video has no audio stream to transcribe")
    return transcribe_audio(
        audio_path,
        source_video_id,
        language=language,
        storage=storage,
        transcribe_client=transcribe_client,
        config=config,
        timeout_seconds=timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
        max_audio_duration_seconds=max_audio_duration_seconds,
    )
