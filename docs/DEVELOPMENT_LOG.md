# Development log

This log records repository history available in the current `vineet` checkout. Short hashes refer to commits present in the branch history. Historical test counts are recorded from their implementation reports; the full suite is rerun for the current Transcribe work before this entry is finalized.

## Milestones

| Milestone | Commit | Files and implementation | Tests recorded |
|---|---|---|---|
| Foundation | `bab37b9` | `frontend/`, `backend/app/` module skeletons, `backend/pyproject.toml`, `.gitignore`, `.env.example`, `README.md` | Added `backend/tests/test_health.py`; historical test result not available in current session. |
| Shared contracts | `b1dc95e` | `backend/app/schemas/{base,events,evidence,recipe,retrieval,validation,clarification,jobs}.py` and exports | Added `backend/tests/test_schemas.py`; historical pass count not available in current session. |
| Local media preprocessing | `c147ce9` | `backend/app/processing/media/{ffmpeg,models}.py` and exports | Added `backend/tests/test_media_preprocessing.py`, including synthetic FFmpeg/FFprobe integration test; conditional skip when binaries are unavailable. |
| S3 integration | `7ed157b` | `backend/app/storage/{keys,s3}.py`, `backend/app/api/routes/media.py`, config/router wiring, `.env.example`, `README.md` | Added `backend/tests/test_s3_storage.py` with mock AWS calls; historical pass count not available in current session. |
| S3 environment defaults | `ac7856e` | `.env.example`, `README.md`; local `.env` remained ignored | `git check-ignore .env` verified during that change; no AWS calls. |
| Amazon Transcribe | `1f42c51` | `backend/app/processing/transcription/service.py`, exports, config/profile handling, S3 profile support, `backend/tests/test_transcription.py`, S3 profile test, `.env.example`, `README.md`, `INSTRUCTIONS.md`, and `docs/` | `python -m pytest backend/tests -q`: 41 passed, 1 skipped because FFmpeg/FFprobe are not installed in this environment. `compileall`, `git diff --check`, `.env` ignore verified. No AWS call. |
| Foundation verification and safety fixes | `093da16` | FFmpeg end-of-file frame handling and VFR/offset coverage; bounded audio validation, cache-first/reuse behavior, language provenance, opt-in smoke CLI and TacitBench manifest; local-only/rate-limited media URLs; expanded setup and operational docs | `python -m pytest backend/tests -q --basetemp .pytest-tmp`: 55 passed, 1 skipped because FFmpeg/FFprobe are unavailable. `python -m compileall -q backend scripts`, `git diff --check`, and `git check-ignore .env` passed. No AWS call. |

## Transcribe implementation decisions

- Reuse existing FFmpeg `extract_audio()` to produce transcription-compatible WAV. `transcribe_audio()` accepts that WAV directly for orchestrators that have already preprocessed it.
- Upload source audio to private S3 with the content hash in its key. Output JSON uses a content-and-language settings key. A completed output is reused before starting a paid job.
- A deterministic Transcribe job name allows a conflict to be resolved by retrieving the existing job. Polls and transient submission retries have finite timeouts.
- Represent individual recognized words as existing `SpeechEvent` contracts. Original script/language, timestamps, AWS confidence when valid, source video ID and S3 audio provenance are retained.
- S3 and Transcribe clients use `AWS_REGION` and optional `AWS_PROFILE` loaded through application settings. No access keys are accepted as application settings.
- No route or orchestrator was added because processing orchestration remains a separately planned architecture component.
- Transcription WAV input is validated as mono, 16 kHz, 16-bit PCM and bounded by `AWS_TRANSCRIBE_MAX_AUDIO_DURATION_SECONDS` (300 seconds by default). Smoke runs independently enforce a 60-second cap and require separate explicit AWS and paid-job flags.
- Cache identity includes audio hash, language mode/options, region, and schema. Existing completed results are checked before audio upload. Word-level events remain available separately from deterministic sentence/pause segments. Unknown language is retained as unknown.
- A conflicting existing failed Transcribe job returns its failure without a duplicate paid submission. Automatic language mode uses the fixed Hindi/Indian English options, and `auto-multi` requests multi-language identification with those options.
- Without an authentication service, presigned media URL routes are development-only, loopback-only, and bounded to 30 requests per minute per client IP. This is a per-process development safeguard, not production authentication.
- Near-end frame requests can fall back to the final decoded frame. Its actual PTS is stored and returned. Interior requests continue to report failure when no qualifying decoded frame is available.
- TacitBench is handled through a CSV manifest and arbitrary explicit file paths. Smoke tests are dry-run-first, and raw media directories/formats are git-ignored. No media files are moved or uploaded in bulk.

## Verification

- Automated Transcribe tests use mock clients/fake storage only.
- Local FFmpeg integration test is not an AWS test.
- No paid live AWS call has been made. AWS account access, IAM policies, bucket policy, regional feature availability in the account, and real transcription quality remain unverified.
- `1f42c51` full-suite result: 41 passed, 1 skipped. The current verification run has 55 passed, 1 skipped. Python compile, diff whitespace, and ignored `.env` checks passed. The skip is the synthetic-media integration test because this environment has neither FFmpeg nor FFprobe.

## Pending work and limitations

- Connect `transcribe_video()` or `transcribe_audio()` from the future processing orchestrator.
- Complete adaptive frame sampling, Bedrock vision, RecipeAlign, evidence retrieval, Strands extraction, CookGraph algorithms, TacitVerify, human clarification, and DynamoDB integration.
- Add an operator-authored Transcribe data access role only if account policy or deferred execution requirements call for one. Deferred jobs are currently not enabled.
- Provide controlled live validation for a maximum of 60 seconds of audio after credentials and IAM are ready. Record the actual result without claiming success before it is observed.
- Configure retention/lifecycle for private audio and transcription artifacts according to project privacy requirements.
