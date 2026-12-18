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
| Adaptive frame sampling and CI | `49cfa7c` | `backend/app/processing/sampling/{models,scoring,sampler}.py`, exports, `backend/tests/test_sampling.py`, FFmpeg actual-PTS fix and UTF-8 diagnostic handling, `.github/workflows/ci.yml`, mandatory CI instructions, and updated architecture/API/testing/cost docs | `python -m pytest backend/tests -q --basetemp .pytest-tmp`: 66 passed, no skips, with FFmpeg/FFprobe 9.1 installed. Python compilation, `git diff --check`, `.env`/test-temp ignore checks, clean `npm ci`, and frontend production build passed. No AWS call. |
| CI test environment fix | `51db5a4` | Made the mocked S3 lazy-client test inject `AWS_PROFILE` explicitly instead of inheriting the developer's ignored `.env` | Initial Actions run [50047835424](https://github.com/khaane-me-kya-hai/andaaz-se/actions/runs/50047835424) failed one pre-existing profile assertion because CI has no `.env`. The isolated test fix was verified locally. Corrected Actions run [50048432529](https://github.com/khaane-me-kya-hai/andaaz-se/actions/runs/50048432529) passed all steps, including 66 backend tests, Python compilation, and frontend build. The runner emitted a non-blocking Node 20 action-runtime deprecation warning. No AWS calls. |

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

## Adaptive sampling implementation decisions

- The sampler makes one sequential OpenCV decode pass, resizing in-memory analysis frames to 160×90 by default. Only bounded candidate descriptors are retained, with a default maximum of 1,800 candidates.
- Candidate importance combines normalized grayscale frame difference, histogram difference, and optical-flow magnitude at 35% / 35% / 30%. A short history comparison supplements adjacent differences for gradual changes. These scores are low-level change indicators, never semantic ingredient/action/gesture labels.
- The default selected-frame hard cap is 30. Beginning/ending context and evenly distributed temporal anchors are reserved before remaining slots are assigned by score. Perceptual hash and timestamp separation suppress redundant scored candidates. Context anchors are allowed to remain visually similar when needed for temporal coverage.
- Only selected timestamps are extracted through the shared FFmpeg helper. Each frame stores requested and actual PTS, a stable content/timestamp ID, score/reason, local path, and a helper to create the shared visual `EvidenceReference`.
- A targeted timestamp-window API applies the same deterministic scoring, smaller budget/density, and prior-frame ID/timestamp exclusions. It does not choose whether to retrieve more evidence. The existing two-additional-attempt architecture limit is unchanged.
- Cache keys include source hash, algorithm schema/configuration, window, exclusions, and output location. No Bedrock client, AWS call, RecipeAlign logic, or generated media is committed.
- GitHub Actions is set to run backend tests with FFmpeg/FFprobe, Python compilation, and frontend production build for pushes to `vineet` and pull requests targeting the branch. It has no AWS credentials or AWS test calls.
- The sampler's 30-frame cap could reduce 10-minute 30-fps one-image-per-call input from 18,000 images to at most 30 (about 99.83% fewer image inputs), before any targeted retrieval. This is a theoretical comparison, not a measured Bedrock bill reduction.

## Verification

- Automated Transcribe tests use mock clients/fake storage only.
- Local FFmpeg integration test is not an AWS test.
- No paid live AWS call has been made. AWS account access, IAM policies, bucket policy, regional feature availability in the account, and real transcription quality remain unverified.
- `1f42c51` historical full-suite result: 41 passed, 1 skipped. The `093da16` verification result was 55 passed, 1 skipped when FFmpeg/FFprobe were absent.
- Current sampling verification: 66 passed, no skips, with real FFmpeg/FFprobe synthetic media integration tests. Python compile, diff whitespace, ignored `.env`/test-temp checks, clean frontend dependency installation, and production build passed. Synthetic statistics use only generated VFR media. Live AWS and Bedrock behavior remain untested and were not invoked.

## Pending work and limitations

- Connect `transcribe_video()` or `transcribe_audio()` from the future processing orchestrator.
- Integrate sampled frames with the future Bedrock vision module/orchestrator, then complete RecipeAlign/evidence retrieval, Strands extraction, CookGraph algorithms, TacitVerify, human clarification, and DynamoDB integration.
- Add an operator-authored Transcribe data access role only if account policy or deferred execution requirements call for one. Deferred jobs are currently not enabled.
- Provide controlled live validation for a maximum of 60 seconds of audio after credentials and IAM are ready. Record the actual result without claiming success before it is observed.
- Configure retention/lifecycle for private audio and transcription artifacts according to project privacy requirements.

## Prompt 7 — Amazon Bedrock Vision

Implemented on `vineet` from the verified `b044d90` base. The vision module consumes only selected sampler frames and routes JSON-formatted Converse requests to the configured model. It locally validates responses, derives all event times and evidence references from sampler output, caches successful batches, enforces frame/request/token/retry limits, and optionally persists frames and analysis results privately using existing S3 storage and key generators. Added a separate manual GitHub OIDC smoke workflow scoped to the `vineet` ref and a maximum of five frames. No live AWS call or resource provisioning was performed. Verification in this execution passed `python -m pytest backend/tests -q` with 84 tests, including synthetic FFmpeg media and sampler-to-vision integration; `python -m compileall -q backend/app backend/tests scripts`; `git diff --check`; `git check-ignore .env`; `npm ci --no-audit --no-fund`; and `npm run build`. FFmpeg and FFprobe 9.1 were installed in the execution environment. All AWS calls were mocked. No live Bedrock or Transcribe call ran. The verified base was `b044d90`. The implementation commit and triggered CI run URL are included in the final report.

## Prompt 7 continuation — independent Bedrock access and blocker

Continued from commit `dbbad46` using mocked AWS responses only. Added a Bedrock-specific region and profile, optional cross-account STS role ARN/external ID/session name, temporary credential handling, and an actionable `VisionAccessBlockedError` for `ValidationException: Operation not allowed`. Added tests for independent Bedrock settings, role assumption and denial, exact model retention, and the reported validation failure. Updated the smoke workflow and AWS console guide to describe same-account and cross-account identities. No live Bedrock, STS, S3, or other AWS call was made. The live `Operation not allowed` response remains an unresolved account/provider access blocker.
Continuation verification: `python -m pytest backend/tests -q` passed with 89 tests and no skips using FFmpeg/FFprobe 9.1. The focused vision suite passed 23 tests. Cross-account STS and the exact `Operation not allowed` response used fake clients. No live AWS calls were made. Hosted CI for this continuation is triggered by the push and will be recorded in the completion report.
## Prompt 8 — RecipeAlign

Implemented deterministic temporal and vocabulary-based alignment from `9a70c84`. Added `backend/app/processing/alignment/recipe_align.py`, exports, and synthetic tests. Segmented speech is primary, raw words add evidence provenance, and uncertain vision remains labeled. No AWS or language model call was made. The focused suite passed 8 tests and the full backend suite passed 97 tests with synthetic FFmpeg media enabled. Python compilation and `git diff --check` passed. The Bedrock live access blocker remains `ValidationException: Operation not allowed`. Future work includes adaptive retrieval decisions, extraction, CookGraph and TacitVerify.

## Product architecture lock

The product scope now includes the private family cookbook, validated living recipes, Andaaz Translator, camera-based CookSync, evidence-grounded GraphRAG, session summaries, and opt-in Recipe Relay. `docs/PRODUCT_FLOW.md` defines the five views, journey, privacy and approval boundaries, and future CookGraph requirements. `INSTRUCTIONS.md`, `README.md`, and `docs/ARCHITECTURE.md` point to this lock. No product feature, backend algorithm, AWS integration, or paid call was added in this documentation update. Prompt 9 was implemented subsequently, as recorded below. Bedrock live access remains blocked by `ValidationException: Operation not allowed`.

## Prompt 9 — Adaptive Evidence Retrieval

Starting from verified team base `094bacd`, implemented `backend/app/processing/evidence/retrieval.py` and exports, plus `backend/tests/test_evidence_retrieval.py`. The loop consumes RecipeAlign recommendations, merges and clamps visual windows, calls the existing targeted sampler and VisionService, deduplicates frames and events, reassesses with original speech/word evidence, and records attempt history and aligned-event lineage. It stops after at most two attempts and enforces cumulative frame and retry-aware inference budgets. Blocked Bedrock access returns partial evidence and clarification candidates without substituting mock output. RecipeAlign now treats unrelated actions as unknown rather than contradictory and leaves separate actions unmerged; targeted tests cover these cases and unsupported quantities. The complete backend suite passed 114 tests with synthetic FFmpeg media enabled and no skips. Python compilation, frontend production build and `git diff --check` passed. [Hosted CI for `a9a89f6`](https://github.com/khaane-me-kya-hai/andaaz-se/actions/runs/50118440563) also passed. All AWS responses in tests were mocked; no live AWS call or paid inference ran. The live blocker remains `ValidationException: Operation not allowed`. Pending work includes the processing orchestrator, Strands extraction, CookGraph algorithms and live tracking, TacitVerify, expert clarification, and the five product views.

## Andaaz Translator on `pks`

Built from `c2e1c27`. Personal utensil records use owner-scoped DynamoDB items and version checks. Publication approval saves confirmed source calibration snapshots. Recipe Overview adapts confirmed measurements using deterministic arithmetic and retains the original wording and evidence.

All 272 backend tests and 10 frontend tests passed, along with TypeScript, the production build, Python compilation, and both browser journeys. The frontend has no lint command. Browser verification used synthetic footage and AWS fakes. The hosted workflow filters to `vineet`. Live Bedrock remains blocked by `ValidationException: Operation not allowed`. [Implementation and verification](IMPLEMENTATION_STATUS.md#andaaz-translator)

## Prompt 20 — CookSync manual cooking on `pks`

Built from `dc253b4`. Sessions pin the published CookGraph and utensil calibration. The tracker replays manual confirmations and corrections against dependencies, branches, checkpoints, and observed ingredient states. Existing DynamoDB and S3 repositories support private recovery and timestamped evidence. The camera observation contract is typed for future use.

All 278 backend tests, 11 frontend tests, TypeScript, production build, Python compilation, and the Chrome manual cooking journey passed. There is no frontend lint script. The browser used synthetic footage and AWS fakes. [Implementation status](IMPLEMENTATION_STATUS.md#cooksync-manual-cooking)
