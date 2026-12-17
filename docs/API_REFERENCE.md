# API and module reference

## HTTP endpoints

### `GET /api/health`

No request body. Returns `200` with:

```json
{"status":"ok"}
```

### `POST /api/videos/upload-url`

Request:

```json
{
  "filename": "cooking.mp4",
  "content_type": "video/mp4",
  "file_size_bytes": 123456,
  "sha256": "optional 64-character hexadecimal digest"
}
```

`sha256` is optional. The response contains a `source_video_id`, unique private `object_key`, `url`, required multipart `fields`, and `expires_in_seconds`. Submit every returned field and a form file field named `file` to the returned URL. The S3 POST policy enforces the configured maximum.

### `POST /api/media/download-url`

Request:

```json
{"object_key":"videos/source-id/unique/original.mp4","filename":"cooking.mp4"}
```

`filename` is optional. Only `videos/` originals and `evidence/` frames are allowed. Returns the object key, signed GET `url`, and expiry.

Common responses are `413` for an upload over the configured size, `422` for invalid media/key/prefix input, `404` for missing objects, `503` when bucket configuration is absent or a non-development environment disables media URLs, `403` for non-loopback clients, `429` for more than 30 media URL requests per minute per loopback address/process, and `502` for storage/AWS errors. The media routes do not yet implement user authentication or object ownership. They fail closed outside local development and must not be exposed publicly until that work is done. Transcribe validates actual WAV format/duration and `transcribe_video()` runs FFprobe before any AWS upload/job.

## Python public interfaces

### `app.processing.transcription`

```python
transcribe_audio(
    audio_path: str | Path,
    source_video_id: ContractId,
    *,
    language: Literal["auto", "auto-multi", "hi-IN", "en-IN"] = "auto",
    storage: S3Storage | None = None,
    transcribe_client: Any | None = None,
    config: Settings | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    max_audio_duration_seconds: float | None = None,
) -> TranscriptionResult

transcribe_video(
    video_path: str | Path,
    source_video_id: ContractId,
    output_dir: str | Path,
    *,
    language: Literal["auto", "auto-multi", "hi-IN", "en-IN"] = "auto",
    storage: S3Storage | None = None,
    transcribe_client: Any | None = None,
    config: Settings | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    max_audio_duration_seconds: float | None = None,
) -> TranscriptionResult
```

`transcribe_audio` accepts an FFmpeg-extracted 16 kHz mono 16-bit PCM WAV between 0.5 seconds and the configured maximum. `transcribe_video` calls the existing `app.processing.media.extract_audio()` helper first, which probes and decodes the actual local media. Both enforce `AWS_TRANSCRIBE_MAX_AUDIO_DURATION_SECONDS` (default 300 seconds) before S3 or Transcribe calls. An explicit `max_audio_duration_seconds` may lower that cap, never raise it. Both derive cache/job keys from audio hash, language mode/options and region, check cached result/audio before upload, and reuse deterministic jobs after name conflicts.

The result contains `word_events` with the original word-level timestamps/confidence/language and `speech_events` segmented at sentence-ending punctuation or pauses greater than one second. Segments retain the original word evidence references and keep confidence unset because segment-level confidence is not an AWS output. Fixed `hi-IN` and `en-IN`, `auto` single-language identification and optional `auto-multi` multilingual identification are supported. AWS-provided language labels are preserved when available. Unknown language remains `null`, and no event is created for missing words.

`TranscriptionService` exposes the same `.transcribe_audio(...)` operation and permits injected storage, Transcribe client, settings, timeout, polling interval, sleep function, and monotonic clock for deterministic tests.

Errors include `AudioInputError`, `AudioDurationLimitError`, `TranscriptionJobFailedError`, `TranscriptionTimeoutError`, `TranscriptionResultError`, and base `TranscriptionError`. Invalid PCM format, sample rate, channels, missing audio, excessive duration, AWS failures, and existing failed jobs fail before new job submission where applicable. AWS service errors are wrapped with operation and AWS error code. Persistent throttling is surfaced rather than retried indefinitely.

### Operator smoke utility

`python scripts/transcribe_smoke.py --video-path <absolute-path>` or `--s3-key <videos/...>` runs the helper. Default behavior is local dry-run and writes `.cache/transcription-smoke-report.json`. `--allow-aws` opts into S3 calls. Paid jobs require both `--allow-aws --allow-paid-transcription` and are capped at 60 seconds. See [TESTING.md](TESTING.md) for exact PowerShell examples and report statuses.

### Existing storage interfaces

`S3Storage.generate_presigned_video_post(...)`, `.generate_presigned_download_url(...)`, `.upload_file(...)`, `.download_file(...)`, `.head_object(...)`, and `.object_exists(...)` are documented with examples under the S3 media storage section in `README.md`. Transcription uses `.upload_file`, `.object_exists`, and `.download_file`.

All times in the shared event contracts are seconds. These functions do not infer ingredient quantities or other recipe content.
