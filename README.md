# Andaaz Se

Andaaz Se is a family cooking knowledge preservation and live guidance application. It turns family cooking recordings into evidence-backed living recipes, then supports cooking sessions and opt-in knowledge sharing. It preserves speech, gestures, visual evidence, procedural dependencies, and uncertainty so that recipes can be reviewed instead of inventing unsupported measurements. The locked five-view product journey is in [docs/PRODUCT_FLOW.md](docs/PRODUCT_FLOW.md); most user-facing features remain future work.

## Architecture overview

The finalized flow is Next.js → FastAPI → private S3 upload → processing orchestrator → FFmpeg preprocessing. Audio proceeds through Amazon Transcribe while sampled frames proceed through visual analysis. RecipeAlign aligns the evidence, adaptive retrieval allows at most two additional evidence retrieval **attempts**, Strands Agents extract a procedural graph, CookGraph represents action dependencies, TacitVerify checks support and contradictions, and people clarify unresolved details. The limit is on attempts, not on frames per attempt. Owner-scoped durable processing and recipe metadata now use the configured DynamoDB table, with large immutable contracts and local evidence artifacts in private S3. The architecture is preserved in [context.txt](context.txt) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Repository structure

- `frontend/` Next.js, TypeScript, Tailwind CSS landing page
- `backend/app/api/` FastAPI health and media URL endpoints
- `backend/app/core/` environment-backed configuration
- `backend/app/schemas/` shared Pydantic contracts
- `backend/app/storage/` lazy S3 and DynamoDB clients, owner-scoped artifact persistence, durable processing/revision repositories, private publication, and key helpers
- `backend/app/processing/media/` local FFmpeg/FFprobe preprocessing
- `backend/app/processing/transcription/` S3-backed Amazon Transcribe batch integration
- `backend/app/processing/sampling/` local OpenCV importance scoring and budgeted FFmpeg frame extraction
- `backend/app/processing/vision/` selected-frame Bedrock or explicitly configured Gemini analysis with local response validation and opt-in S3 evidence persistence
- `backend/app/processing/model_providers.py` shared explicit provider identity and bounded concurrency interface for vision and Strands extraction
- `backend/app/processing/{alignment,evidence,graph,orchestration,verification,clarification}/` deterministic alignment, bounded retrieval, end-to-end job orchestration, CookGraph, TacitVerify, and expert clarification services
- `backend/tests/` deterministic unit tests and optional local FFmpeg synthetic-media test
- `datasets/tacitbench-manifest.csv` empty metadata template for an operator-managed dataset
- `scripts/transcribe_smoke.py` dry-run-first, explicit-opt-in local/S3 smoke tool
- `.github/workflows/ci.yml` backend, media integration, compilation, and frontend build checks
- `.github/workflows/bedrock-vision-smoke.yml` separate manually approved OIDC inference smoke workflow, never part of normal CI
- `.github/workflows/aws-persistence-smoke.yml` manual OIDC storage-only smoke workflow, never part of normal CI and not run during this task
- `docs/` architecture, setup, API, cost, development and testing references

## Adaptive frame sampling

`app.processing.sampling.sample_video()` uses one sequential low-resolution OpenCV pass to score frame changes, grayscale-histogram differences, and optical-flow magnitude. It preserves beginning/end context and evenly spaced temporal anchors, then fills remaining slots with informative candidates while suppressing near-duplicates. FFmpeg extracts only the chosen timestamps and supplies each actual decoded presentation timestamp. The default hard budget is 30 images per video. `sample_timestamp_window()` exposes the same selection for targeted evidence retrieval. Low-level metrics indicate visual change only. They do not label ingredients, actions, or gestures. See [the API reference](docs/API_REFERENCE.md) and [architecture notes](docs/ARCHITECTURE.md) for configuration and output fields.

The sampler has no AWS or Bedrock client and makes no network calls. It caches selection metadata by source-content hash, window, exclusions, output location, and sampling configuration. Bedrock vision consumes only the selected frames, with a 30-frame default hard cap, four-frame batches, deterministic caching, and an opt-in five-frame live smoke limit. Actual savings depend on model pricing, image tokenization, resolution, prompt size, and future targeted retrieval. Sampling statistics include candidate/selected counts, visual-change statistics, budget, interval, and cache status.

GitHub Actions runs backend tests with FFmpeg/FFprobe installed, Python compilation, and a frontend production build on pushes to `vineet` and pull requests targeting it. Tests use no AWS credentials or live AWS calls.

## Prerequisites

- Node.js 20.9+ and npm
- Python 3.11+
- FFmpeg and FFprobe on `PATH` for video preprocessing
- AWS CLI v2 and an AWS IAM Identity Center (SSO) profile for optional AWS use

## Local installation and execution

From the repository root in PowerShell:

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".\backend[test]"
uvicorn app.main:app --app-dir backend --reload
```

The health endpoint is `http://127.0.0.1:8000/api/health`; API docs are at `http://127.0.0.1:8000/docs`. In another terminal:

```powershell
Set-Location frontend
npm install
npm run dev
```

Open `http://localhost:3000`. Backend tests run from the root with `python -m pytest backend/tests -q`.

## Environment configuration

Root `.env.example` contains non-secret local settings, S3/Transcribe and independent Bedrock configuration, `AI_PROVIDER=bedrock`, `GEMINI_MODEL=gemini-3.5-flash-lite`, bounded inference settings, and an empty `GEMINI_API_KEY`. Bedrock remains the backward-compatible default. Select Gemini explicitly with `AI_PROVIDER=gemini`, configure a key through a secret manager or local `.env`, and do not expose it to the frontend. Google AI Studio currently lists this model and a Free tier, but account eligibility, active limits, and availability require operator verification. No provider falls back automatically. Before sending family recordings externally, obtain consent for each processing job. Google's unpaid-service policy says submitted content may be used to improve products and may be reviewed by people, and advises against sensitive, confidential, or personal data. Read [provider setup and privacy](docs/AI_PROVIDERS.md) before enabling Gemini. `.env` is git-ignored. Never put credentials in source or docs.

Transcribe uses the profile and `AWS_REGION` from application configuration. Hindi (`hi-IN`), Indian English (`en-IN`), and automatic identification restricted to those languages are supported by this integration. AWS documents `hi-IN`/`en-IN` batch transcription and language identification, and lists `ap-southeast-2` for batch service use. Check current regional feature support before live use. [Supported languages](https://docs.aws.amazon.com/transcribe/latest/dg/supported-languages.html), [language identification](https://docs.aws.amazon.com/transcribe/latest/dg/lang-id-batch.html), [service regions](https://docs.aws.amazon.com/transcribe/latest/dg/).

## Current implementation status

The vineet branch includes the connected PKS application: authenticated private upload and processing APIs, owner-scoped recipe and clarification flows, exact-revision private publication, Home, Recipe Studio, Recipe Overview, Andaaz Translator, personal utensil calibration, CookSync, reference playback, and persisted sessions. CookSync offers optional sparse camera perception and read-only graph-grounded checkpoint assessments with cautious prerequisite warnings. The API retains uncertainty, assessments are proposals, and they never advance the manual tracker. Original timestamped evidence can seek the existing video player. Original/current image comparison remains pending. The production intelligence path is the selected PKS Strands, CookGraph, TacitVerify, clarification, orchestration and persistence stack. No duplicate Vineet processing pipeline is active.

FFmpeg and FFprobe preprocessing, adaptive sparse sampling, Transcribe, Bedrock/Gemini vision selection, RecipeAlign, bounded evidence retrieval, Bedrock/Gemini Strands extraction, validation, private S3/DynamoDB persistence, and local/mock-backed integration tests are in place. Live Bedrock access remains blocked by ValidationException: Operation not allowed. Gemini has not been tested against the user's account. No live AWS calls or external model inference were used for this provider implementation.

Automatic CookSync checkpoint/deviation updates, adaptive playback and scaling, contextual GraphRAG, reproduction summaries, and Recipe Relay remain unfinished. Camera inference is disabled by default, tested with mocks and synthetic browser fixtures, and has not been verified with a live provider or real cooking recognition. See docs/PRODUCT_FLOW.md and docs/IMPLEMENTATION_STATUS.md for the five-view flow and reuse-first roadmap.
## TacitBench dataset workflow

Keep the original TacitBench directory and videos where they are. Pass any absolute local folder/file path to the smoke script. Fill `datasets/tacitbench-manifest.csv` with one row per video and only use media you have permission to process. Raw videos and generated artifacts are Git-ignored. The script never walks or uploads a whole dataset.

Dry-run one local file (FFmpeg only, no AWS):

```powershell
python scripts/transcribe_smoke.py --video-path "C:\data\TacitBench\dish.mp4" --video-id dish-001
```

The script writes an actual local JSON report under `.cache/transcription-smoke-report.json` by default. To explicitly allow S3 and separately a paid Transcribe job, add both `--allow-aws --allow-paid-transcription`. The paid smoke test refuses audio longer than 60 seconds. Exact commands and S3-key mode are in [docs/TESTING.md](docs/TESTING.md).

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [AWS setup](docs/AWS_SETUP.md)
- [API reference](docs/API_REFERENCE.md)
- [AI provider setup](docs/AI_PROVIDERS.md)
- [Cost management](docs/COST_MANAGEMENT.md)
- [Testing](docs/TESTING.md)
- [Persistence](docs/PERSISTENCE.md)
- [First authorized real-video validation](docs/REAL_VIDEO_VALIDATION.md)
- [Development log](docs/DEVELOPMENT_LOG.md)

The reported live Bedrock response `ValidationException: Operation not allowed` remains an AWS access blocker. Gemini account quota and AWS service readiness have not been live-tested. Neither provider selection nor quota errors trigger model switching. CI uses mocked external providers and synthetic media. See [AI provider setup](docs/AI_PROVIDERS.md) for account-specific free-tier checks, consent, data handling, and the manually triggered, one-request hosted Gemini check. See [AWS setup](docs/AWS_SETUP.md) for private S3/DynamoDB/Transcribe configuration and the separately gated, at-most-60-second hosted Transcribe check. Hosted browser regression uses synthetic media and mock cloud/AI clients.
## RecipeAlign

`app.processing.alignment` deterministically joins segmented speech with selected visual events. It keeps raw word evidence, original narration, actual frame timestamps, unmatched events, uncertainty and rejected semantic pairings. Hindi, common Hinglish and English terms are recognized through a small local vocabulary. The output includes evidence sufficiency decisions and suggested time windows. Different actions stay separate unless their semantics support a match.

## Adaptive evidence retrieval

`app.processing.evidence.run_adaptive_retrieval()` consumes RecipeAlign's visual gap recommendations, merges overlapping windows, clamps them to video duration, samples additional frames, calls the existing VisionService, and reassesses alignment. It stops when evidence is sufficient or after at most two attempts. The default cumulative limits are 30 frames including the initial sample, 10 inference requests including successful retries, and eight frames per attempt. Failed vision calls reserve their worst-case retry allowance. Results preserve attempt history, actual frame timestamps, evidence references, aligned-event lineage, and clarification candidates. Missing speech alone never causes image retrieval. This module makes no AWS call by itself; a configured VisionService may call Bedrock when a future orchestrator invokes it. Live Bedrock access remains blocked by `ValidationException: Operation not allowed`. The full backend suite passed 114 tests with FFmpeg available and all AWS responses mocked.

## Strands draft extraction

`app.agents.extraction.ExtractionService.extract()` uses one bounded Strands Agent with the explicitly configured Bedrock or Gemini model to turn existing transcription, vision, alignment, and optional retrieval results into a **draft** recipe. Local checks resolve every claim's evidence ID and exact source quote, derive action timestamps from evidence, reject unsupported numeric quantities, and retain Hindi/Hinglish qualitative measurements such as “thoda sa” or “andaaz se.” The draft preserves ingredient states, action dependencies, conditions, parallel groups, CookSync checkpoints, original speech and reference evidence, retrieval history, and clarification candidates. It is not a validated recipe. Model initialization is lazy, uses the independent Bedrock region/profile or approved temporary cross-account role when Bedrock is selected, and never switches models automatically. Gemini requires configured credentials and explicit per-job external-processing consent. Default limits are two model turns, one failed structured-output attempt, 1,200 output tokens per call, and 6,000 total tokens, with cache reuse by evidence/model/prompt/schema identity. The SDK's token limit is soft at a model-turn boundary; the service also rejects outputs over the configured total. Tests mock external provider calls through the existing Strands integration. No live or paid inference call was made; live Bedrock remains blocked by `ValidationException: Operation not allowed`, and Gemini account access is unverified.


## 16R integration and roadmap

The `vineet` branch preserves integration commit `0b33748` and its prior history. The production application reuses the connected PKS contracts for authentication, private upload sealing, processing APIs, recipes, clarification, private publication, Translator, personal utensils, manual CookSync and persisted sessions. Compatible Vineet behavior remains in the selected modules and regression suite. There is one production pipeline, and the selected CookGraph implementation is the package in `app.processing.graph`.

The five main views and 12-stage user journey remain locked in docs/PRODUCT_FLOW.md. Camera-driven CookSync, automatic checkpoint/deviation handling, adaptive playback/scaling, GraphRAG, session summary and Recipe Relay remain roadmap work. Browser verification is optional when Playwright and a local Chromium runtime are available. Bedrock access remains blocked by ValidationException: Operation not allowed; no live AWS requests or paid inference were made in this integration.
