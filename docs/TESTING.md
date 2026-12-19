# Testing guide

## Gemini provider checks

Provider tests mock Google GenAI and the Strands agent invocation. They verify consent/key gating, structured output, evidence grounding, provider/model cache separation, malformed responses, quota exhaustion and bounded retries. No Google or AWS inference call is made. Install the optional official Strands integration through `python -m pip install -e "./backend[gemini]"`.

The optional live smoke test is deliberately opt-in and uses only a generated synthetic image. Read [AI_PROVIDERS.md](AI_PROVIDERS.md) and Google's current free-tier/data-use terms first. A command preview is `python scripts/gemini_smoke.py --help`. To explicitly authorize one bounded external request, use `python scripts/gemini_smoke.py --allow-external-ai --confirm-free-tier`; the tool refuses to run without both flags, `AI_PROVIDER=gemini`, a configured key, and `GEMINI_SMOKE_FREE_TIER_CONFIRMED=1`. This smoke has not been executed. Do not substitute a private frame or family recording.

## TacitVerify tests

`backend/tests/test_verification.py` uses local evidence contracts and fake extraction output. Coverage includes unsupported exact quantities and numeric temperatures/durations, qualitative unknowns, cross-video and out-of-duration evidence, conservative contradictions, dependency cycles, CookSync observability/confirmation, deterministic IDs, JSON serialization, and non-mutating revalidation. The synthetic media integration extends through mocked perception, RecipeAlign, adaptive retrieval, Strands draft extraction, CookGraph, and TacitVerify. No live AWS call is used.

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

## Adaptive sampler checks

`backend/tests/test_sampling.py` covers histogram/hash scoring, deterministic hard-budget selection, temporal anchors, near-duplicate suppression, bounded candidate analysis, result cache hits, shared evidence references, targeted windows, and a synthetic variable-frame-rate video. The synthetic integration test generates and removes its video under pytest's temporary directory. It never opens TacitBench files or uses AWS.

CI installs FFmpeg/FFprobe with `sudo apt-get install --yes ffmpeg` on Ubuntu and runs:

```yaml
python -m pip install -e "./backend[test,gemini]"
python -m pytest backend/tests -q
python -m compileall -q backend/app backend/tests scripts
cd frontend; npm ci; npm run build
```

The workflow is `.github/workflows/ci.yml`, triggered by pushes to `vineet` and pull requests targeting `vineet` or `main`. Pull-request jobs check out GitHub's proposed merge commit. It does not receive AWS or Gemini credentials and tests do not contact external inference APIs. CI installs test-only `playwright-core`, Chromium, and runs both browser scenarios against a loopback FastAPI fixture with synthetic media and fake cloud/model clients. The scenarios cover authentication, private upload, processing progress, expert clarification/revalidation, private publication, original playback, Translator, manual CookSync, session reload recovery, and cross-owner restrictions. TypeScript checks and production builds run with the backend checks. The local WinGet install used for media verification is:

```powershell
winget install --id Gyan.FFmpeg.Shared --exact --source winget --silent --accept-package-agreements --accept-source-agreements
Get-Command ffmpeg
Get-Command ffprobe
ffmpeg -version
ffprobe -version
```

## Adaptive sampling statistics

On the current 4-second synthetic variable-frame-rate fixture, using a 0.4-second candidate interval and a 5-frame budget, the sampler analyzed 11 candidates and selected 5 frames. Its returned statistics showed a 3.9-second probed duration, 2 endpoint/baseline frames, 0 potential scene transitions, 0 near-duplicate suppressions, mean selected importance 0.177, and a cache miss on the first pass. Requested timestamps were 0.0, 1.2, 2.4, 2.8, and 3.9 seconds, with actual decoded timestamps 0.0, 1.2, 2.4, 2.8, and 3.8 seconds. A 1–2 second targeted window at 0.25-second density selected 3 frames at 1.25, 1.75, and 2.0 seconds while excluding the requested 1.0-second timestamp. These are observations from the encoded fixture, not expected counts or offsets for cooking videos.

For the verified execution in this repository, `python -m pytest backend/tests -q --basetemp .pytest-tmp` reported 89 passed with FFmpeg 9.1 and FFprobe 9.1 installed, including the 23 Bedrock vision tests and synthetic sampler-to-vision integration. `python -m compileall -q backend/app backend/tests scripts`, `git diff --check`, and ignored-file checks for `.env` and `.pytest-tmp` passed. A clean `npm ci --no-audit --no-fund` followed by `npm run build` completed successfully. Re-run after changes because fixture and test counts can evolve.

## FFmpeg installation and verification

On Windows with WinGet available, inspect and install the Gyan shared FFmpeg build from the WinGet community source:

```powershell
winget show --id Gyan.FFmpeg.Shared --exact
winget install --id Gyan.FFmpeg.Shared --exact --source winget
```

Expected output ends with a successful install status. Close and reopen PowerShell so the updated PATH is loaded. Verify both binaries:

```powershell
Get-Command ffmpeg
Get-Command ffprobe
ffmpeg -version
ffprobe -version
```

`Get-Command` prints each executable path and both version commands print build information. The WinGet package is published as [`Gyan.FFmpeg.Shared`](https://github.com/microsoft/winget-pkgs/tree/master/manifests/g/Gyan/FFmpeg/Shared); check the package source and license before installing. If WinGet is unavailable, use the Windows build link from [ffmpeg.org/download](https://ffmpeg.org/download.html), extract the archive, add its `bin` folder to the user PATH, then open a fresh terminal. `backend/tests/test_media_preprocessing.py` creates a synthetic variable-frame-rate video with offset audio and tests metadata, timestamps, near-EOF fallback, audio, and requested frames when both binaries are available. No TacitBench media is used for that test.

## Browser regression tests

Install the test-only browser dependency with `npm ci`, then install Chromium with `npx playwright-core install chromium` from `frontend/`. Follow the existing fixture steps above; the scripts now resolve `playwright-core` from the frontend dependency tree by default. `browser.mjs` exercises upload through private publication and access controls. `browser-translator.mjs` exercises measurement translation, calibration ownership, manual CookSync, original voice playback, corrections, completion, and session reload recovery. Both use synthetic video and the test fixture's fake AWS/AI services. No browser workflow uploads screenshots or media artifacts. Routine CI and these browser scripts make no external requests to AWS or model providers.

## Optional AWS smoke tests

Dry-run a local TacitBench item first. It uses FFmpeg only, produces a JSON report, and makes no AWS calls:

```powershell
python scripts/transcribe_smoke.py --video-path "C:\data\TacitBench\dish.mp4" --video-id dish-001 --report ".cache\dish-001-report.json"
```

Expected report status is `dry_run_succeeded`, with actual probed video metadata and extracted WAV format/duration. Audio longer than 60 seconds fails before AWS. To explicitly permit S3 access and separately a paid Transcribe job, run:

```powershell
python scripts/transcribe_smoke.py --video-path "C:\data\TacitBench\dish.mp4" --video-id dish-001 --language auto --allow-aws --allow-paid-transcription --report ".cache\dish-001-report.json"
```

For an already uploaded original use its exact object key:

```powershell
python scripts/transcribe_smoke.py --s3-key "videos/dish-001/unique/original.mp4" --video-id dish-001 --language auto-multi --allow-aws --allow-paid-transcription --report ".cache\dish-001-report.json"
```

Both opt-ins are required for paid transcription; `--allow-aws` alone downloads/validates an S3 input and uploads its extracted audio but does not start a paid job. The script writes a local JSON result report. A successful paid report has status `transcription_succeeded`, S3 keys, cache status, word timestamps, segmented speech events, and source evidence. The hosted equivalent is `.github/workflows/transcribe-smoke.yml`. Configure `AWS_TRANSCRIBE_SMOKE_ROLE_ARN`, region, and bucket GitHub repository variables, then manually run only after confirming object owner consent and Transcribe costs. The hosted run accepts one existing private `videos/` key, validates that video and extracted audio are each at most 60 seconds, suppresses transcript text and raw errors from logs, and never uploads the report artifact. Deterministic keys/job names reuse an existing job for an identical audio hash/settings. The workflow has not been run; AWS smoke tests are not part of this repository suite. Never include keys, tokens, credentials, signed URLs, or transcript text in shared logs.

## Skipped tests and limitations

The synthetic media tests skip when FFmpeg or FFprobe is absent locally. CI installs both tools, so an unexpected skip there should be investigated. All Transcribe unit tests are mock-only. Live IAM permissions, regional job quotas, bucket policy, transcription quality, and charges have not been verified. Adaptive sampling tests are local and make no Bedrock calls. The manually triggered Gemini smoke uses synthetic pixels only, and has not been run. No free-tier quota is verified by CI. The complete production pipeline has no deployed endpoint configured in this repository. See [First authorized real-video validation](REAL_VIDEO_VALIDATION.md) for the bounded path and its prerequisites.

## Bedrock vision tests and optional live workflow

`backend/tests/test_vision.py` mocks every Bedrock call and S3 helper. It checks actual timestamp/evidence provenance, malformed and unsupported responses, uncertain and multi-frame context, single-frame gesture suppression, visible gesture thresholds, content-cache reuse, token accounting, frame/request caps, throttling retries, access denial, and opt-in evidence persistence. These tests do not verify AWS credentials, model access, IAM, region support, or pricing.

Run the focused suite with:

```powershell
python -m pytest backend/tests/test_vision.py -q
```

The separate `.github/workflows/bedrock-vision-smoke.yml` workflow is manual only, requires the paid-inference checkbox, runs only from `vineet`, uses GitHub OIDC and an existing S3 key under `videos/`, and caps analysis at five frames. It is intentionally never part of normal CI. Do not run it unless the owner explicitly approves a paid call. The expected artifact is `.cache/bedrock-vision-smoke-report.json`, including selected-frame statistics, events, token usage when returned, and status. Until a user-authorized workflow succeeds, the live integration remains unverified.
The synthetic sampler-to-vision test generated a one-second, 5-fps test pattern. The sampler examined 5 candidates, selected 3 within a three-frame budget, and returned actual timestamps 0.0, 0.4, and 0.8 seconds. Those three extracted images were passed to a mocked Converse client. The test made no AWS calls.
The Bedrock authentication tests mock Boto3 sessions and STS. They verify independent Bedrock region/profile selection, cross-account role assumption using temporary returned credentials, external ID/session-name handling, role-denial sanitization, and the reported `ValidationException: Operation not allowed`. No AWS call is made. This exception is an explicitly documented live access blocker and remains unresolved until the operator validates account/model access and role policy.

## DynamoDB/S3 persistence tests

Run the owner-scoped persistence and optional smoke-script unit tests with:

```powershell
python -m pytest backend/tests/test_aws_persistence.py -q
```

The tests inject fake S3 and DynamoDB SDK clients. They cover job creation/idempotency across repository instances, owner partition isolation, conditional checkpoint updates, strongly consistent reads, stage-history serialization outside bounded DynamoDB metadata, local WAV/frame path replacement and restoration into a new workspace, immutable artifact checksums, S3 and transaction failures, lost successful transaction responses, durable clarification answer/edit history, human evidence provenance, immutable revision history, stale workflow rejection, essential-gap publication blocking, exact revision owner approval, private publication, and bounded storage-smoke cleanup. They make no live AWS call.

`python -m pytest backend/tests -q` is the complete suite and should also run the synthetic FFmpeg/FFprobe tests. The optional `.github/workflows/aws-persistence-smoke.yml` is manual only and has not been executed. If explicitly approved by the owner, it requires the storage approval checkbox and authorized OIDC role. It tests existing S3/DynamoDB resources only and never runs Bedrock or Transcribe. See [Persistence](PERSISTENCE.md) for the exact setup and IAM policy. No manual AWS test is needed for routine development.
## RecipeAlign verification

`python -m pytest backend/tests/test_alignment.py -q` passed 8 synthetic tests. With FFmpeg and FFprobe 9.1 available, `python -m pytest backend/tests -q` passed 97 tests without skips. The fixture covers overlap, narration lead and lag, point frames, one-to-many and many-to-one groups, Hindi/Hinglish, contradiction, unmatched events, provenance, deterministic IDs, and retrieval-attempt bounds. It is synthetic and does not represent live Bedrock output. Python compilation and `git diff --check` passed. Live Bedrock remains blocked by `ValidationException: Operation not allowed`.

## Prompt 9 adaptive retrieval verification

Run `python -m pytest backend/tests/test_evidence_retrieval.py backend/tests/test_alignment.py -q` for focused synthetic and mocked tests. Run `python -m pytest backend/tests -q` for the full suite, `python -m compileall -q backend/app backend/tests scripts` for compilation, `git diff --check` for whitespace, and `npm run build` from `frontend/` for the production build. FFmpeg and FFprobe must be available on `PATH` to run the synthetic sampler-to-mocked-vision integration test. Prompt 9 passed 114 backend tests with FFmpeg/FFprobe 9.1 and no skips; Python compilation, diff check, and frontend production build passed. Tests cover first and second attempts, early stopping, strict attempt and cumulative budgets, duplicates, merged windows, provenance, lineage, missing speech, unsupported quantity, blocked access, and the real local sampler with a mocked Bedrock response. No AWS call or paid inference ran. Live Bedrock remains blocked by `ValidationException: Operation not allowed`.

## Prompt 10 Strands extraction verification

Run `python -m pytest backend/tests/test_extraction.py -q` for the focused suite. With FFmpeg/FFprobe on `PATH`, this includes a synthetic-media integration that runs targeted sampling, mocked vision, RecipeAlign, adaptive retrieval, and an actual Strands Agent backed by a fake Bedrock client. The focused suite passed 19 tests; the complete `python -m pytest backend/tests -q` suite passed 133 tests without skips. `python -m compileall -q backend/app backend/tests scripts`, `git diff --check`, and the frontend `npm run build` passed. Tests cover valid drafts, conditional and parallel actions, observable/unobservable checkpoints, Hindi/Hinglish qualitative quantities, supported and unsupported numeric amounts, missing/conflicting evidence IDs, malformed/empty output, cache reuse, input budget, cross-account identity configuration, and blocked Bedrock access. Fake clients never make AWS calls. SDK structured output was exercised through `strands-agents` 1.70.0; this does not verify live model access. The live blocker remains `ValidationException: Operation not allowed`.


## Prompt 11 CookGraph verification

`python -m pytest backend/tests/test_cookgraph.py -q` exercises stable graph construction from the existing extraction result, schema-compatible draft consumption, ingredient-state transitions and premature-state blocking, dependency cycles, condition handling, observable/unobservable checkpoint gating, parallel actions, evidence/provenance retention, bounded CookSync/GraphRAG query context, and deterministic JSON round-tripping with checkpoint metadata. The complete backend suite includes the existing synthetic FFmpeg media integrations. Run it with `python -m pytest backend/tests -q` after confirming both `ffmpeg -version` and `ffprobe -version` succeed. CookGraph tests use local models and synthetic/mocked evidence only. They make no AWS calls.

## Expert clarification verification

The clarification suite uses synthetic evidence and caller-supplied identity fixtures. It does not connect to an authentication provider or database. It verifies output serialization and the full recipe correction path locally. `ClarificationService` calls `build_cookgraph()` followed by `revalidate_draft()` using injectable functions. No model, AWS, or publication calls occur. Prompt 13 verification passed 16 focused tests and 173 backend tests with FFmpeg/FFprobe available and no skips. Python compilation, `git diff --check`, and the frontend production build passed. Hosted CI status is recorded in `DEVELOPMENT_LOG.md` after the branch push.

## Prompt 14 processing orchestration

`python -m pytest backend/tests/test_orchestration.py -q` uses a synthetic two-second H.264/AAC video through actual FFprobe/FFmpeg preprocessing and OpenCV/FFmpeg sampling. It runs the actual alignment, adaptive retrieval, Strands extraction service through a fake Bedrock Converse client, CookGraph, TacitVerify, and clarification services. S3 download, Transcribe and visual perception are injected mocks. Tests verify parallel transcription/sampling stage history, two bounded retrieval attempts and usage, serialization, job ownership/idempotency, approved correction/revalidation without repeating paid stages, an unresolved essential issue that remains pending, explicit bounded transcription retry and checkpoint preservation, corrupt media failure, and explicit Bedrock-blocked failure with partial results. No AWS calls are made. This does not verify live IAM or model access. The suite is part of full `python -m pytest backend/tests -q` and must run with FFmpeg/FFprobe on `PATH`.

`InMemoryProcessingRepository` tests validate the `ProcessingRepository` interface and JSON round-tripping. They do not verify durable storage, cross-process recovery, API authentication, authorization policy, or owner-level DynamoDB/S3 isolation. The full suite also checks Python compilation, `git diff --check`, and the frontend production build in CI. See the Prompt 14 development log for actual results and hosted run URL.
# CookSync procedural assessment

The CookSync tests mock camera inference and exercise deterministic assessment over the pinned synthetic CookGraph. Run `python -m pytest backend/tests/test_cooksync.py -q` for the focused suite and `python -m pytest backend/tests -q` for all backend tests. Assessment fixtures verify graph-linked visible checkpoint proposals, evidence timestamps, unsupported candidate rejection, low-certainty handling, premature action and ingredient-addition warnings, correction replay, and that camera assessment never changes tracker progress. No live AWS or external model requests are made. Synthetic assessment fixtures do not validate real food recognition. The local Playwright package exists, but its Chromium executable was unavailable on this host; CI installs Chromium and runs both browser journeys.

## Contextual GraphRAG quality coverage

backend/tests/test_graphrag_quality.py evaluates 120 offline question cases across five independent synthetic CookGraph fixtures. It checks localized supported answers, graph citations, abstention for unsupported details, compound-ingredient handling, scaling, follow-up claim binding, and read-only session behavior. Benchmark fixtures contain no real user recipes or video. The hosted CI workflow runs the backend suite and a dedicated GraphRAG browser journey through the existing fake AWS integration environment. No live AWS or inference provider is called.

Hosted CI run #50 passed for commit b187f5fa8554f60a43e2ebdd3e37a556f819b63d. It reported 469 backend tests passing, frontend tests passing, TypeScript checking and production build succeeding, and all three browser regression scenarios passing.
