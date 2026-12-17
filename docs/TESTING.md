# Testing guide

## Unit tests

From the repository root after activating the virtual environment:

```powershell
python -m pytest backend/tests -q
```

Expected output is a pytest summary with passing tests. The S3 and Transcribe tests use mocks/fakes; they do not contact AWS. If the synthetic media integration test is skipped, pytest reports that FFmpeg and FFprobe are unavailable.

Targeted Transcribe tests:

```powershell
python -m pytest backend/tests/test_transcription.py -q
```

The tests cover cache reuse, language modes, timestamps, evidence, upload, conflicts, throttling, terminal failure, timeout and missing audio.

Other local checks:

```powershell
python -m compileall -q backend/app backend/tests
git diff --check
git check-ignore .env
```

The final command should print `.env`.

## FFmpeg installation and verification

Install an FFmpeg Windows build through an approved source, add its `bin` directory to `PATH`, open a new PowerShell window, and run:

```powershell
ffmpeg -version
ffprobe -version
```

Both print version/build information. `backend/tests/test_media_preprocessing.py` creates a short synthetic video and tests metadata, audio, and selected frame preprocessing when both binaries are available. No user media is required for the test.

## Optional AWS smoke test

Do not run during ordinary automated tests. First verify profile identity and S3 access as described in [AWS setup](AWS_SETUP.md). For an AWS billing-controlled test, select an existing local video with at most 60 seconds of audio, then call `transcribe_video(video_path, source_video_id, output_dir, language="auto")` from a short local Python script with the repo-root `.env` loaded. Expected output is a `TranscriptionResult` with an S3 audio key, JSON result key, selected language if detected, and timestamped speech events. Repeat with the same file/settings to check `cache_hit=True` and no second job. This real AWS behavior is currently unverified. Never include keys, tokens, or signed URLs in logs or documentation.

## Skipped tests and limitations

The synthetic FFmpeg integration test is conditionally skipped when FFmpeg or FFprobe is absent. All Transcribe unit tests are mock-only. Live IAM permissions, regional job quotas, bucket policy, transcription quality, and charges have not been verified.
