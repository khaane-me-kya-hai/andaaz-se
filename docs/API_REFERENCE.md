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

Common responses are `413` for an upload over the configured size, `422` for invalid media/key/prefix input, `404` for missing objects, `503` when bucket configuration is absent, and `502` for storage/AWS errors.

## Python public interfaces

### `app.processing.transcription`

```python
transcribe_audio(
    audio_path: str | Path,
    source_video_id: ContractId,
    *,
    language: Literal["auto", "hi-IN", "en-IN"] = "auto",
    storage: S3Storage | None = None,
    transcribe_client: Any | None = None,
    config: Settings | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
) -> TranscriptionResult

transcribe_video(
    video_path: str | Path,
    source_video_id: ContractId,
    output_dir: str | Path,
    *,
    language: Literal["auto", "hi-IN", "en-IN"] = "auto",
    storage: S3Storage | None = None,
    transcribe_client: Any | None = None,
    config: Settings | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
) -> TranscriptionResult
```

`transcribe_audio` accepts the FFmpeg-extracted WAV. `transcribe_video` calls the existing `app.processing.media.extract_audio()` helper first. Both upload WAV to the S3 `audio/` prefix, derive cache/job keys from the content hash and language mode, reuse completed S3 JSON, and return word-level `SpeechEvent` objects with timestamped `EvidenceReference`s. AWS confidence is included only when valid and returned. Source text and language are retained. The response model includes audio and result keys and `cache_hit`.

`TranscriptionService` exposes the same `.transcribe_audio(...)` operation and permits injected storage, Transcribe client, settings, timeout, polling interval, sleep function, and monotonic clock for deterministic tests.

Errors include `AudioInputError`, `TranscriptionJobFailedError`, `TranscriptionTimeoutError`, `TranscriptionResultError`, and base `TranscriptionError`. AWS service errors are wrapped with the operation and AWS error code. Persistent throttling is surfaced rather than retried indefinitely.

### Existing storage interfaces

`S3Storage.generate_presigned_video_post(...)`, `.generate_presigned_download_url(...)`, `.upload_file(...)`, `.download_file(...)`, `.head_object(...)`, and `.object_exists(...)` are documented with examples under the S3 media storage section in `README.md`. Transcription uses `.upload_file`, `.object_exists`, and `.download_file`.

All times in the shared event contracts are seconds. These functions do not infer ingredient quantities or other recipe content.
