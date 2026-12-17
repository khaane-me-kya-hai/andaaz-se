# Andaaz Se

Andaaz Se converts traditional Indian cooking videos into evidence-backed, interactive recipes. It preserves speech, gestures, visual evidence, procedural dependencies, and uncertainty so that recipes can be reviewed instead of inventing unsupported measurements.

## Architecture overview

The finalized flow is Next.js → FastAPI → private S3 upload → processing orchestrator → FFmpeg preprocessing. Audio proceeds through Amazon Transcribe while sampled frames proceed through visual analysis. RecipeAlign aligns the evidence, adaptive retrieval can request at most two further frames, Strands Agents extract a procedural graph, CookGraph represents action dependencies, TacitVerify checks support and contradictions, and people clarify unresolved details. Validated recipe metadata is planned for DynamoDB while media and evidence remain in S3. The architecture is preserved in [context.txt](context.txt) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Repository structure

- `frontend/` Next.js, TypeScript, Tailwind CSS landing page
- `backend/app/api/` FastAPI health and media URL endpoints
- `backend/app/core/` environment-backed configuration
- `backend/app/schemas/` shared Pydantic contracts
- `backend/app/storage/` lazy S3 client, transfer and key helpers
- `backend/app/processing/media/` local FFmpeg/FFprobe preprocessing
- `backend/app/processing/transcription/` S3-backed Amazon Transcribe batch integration
- `backend/app/processing/{alignment,evidence,graph,orchestration,sampling,verification,vision,clarification}/` planned architecture modules
- `backend/tests/` deterministic unit tests and optional local FFmpeg synthetic-media test
- `docs/` architecture, setup, API, cost, development and testing references

## Prerequisites

- Node.js 20.9+ and npm
- Python 3.11+
- FFmpeg and FFprobe on `PATH` for video preprocessing
- AWS CLI v2 and an AWS IAM Identity Center (SSO) profile for optional AWS use

## Local installation and execution

From the repository root in PowerShell:

```powershell
Copy-Item .env.example .env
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

Root `.env.example` contains non-secret local settings, the configured region and bucket, the named AWS profile `andaaz-se`, S3 upload/URL settings, and Transcribe polling bounds. `.env` is git-ignored. Never put access keys or other credentials in either file. Configure the named profile with AWS IAM Identity Center and the AWS CLI. See [docs/AWS_SETUP.md](docs/AWS_SETUP.md) for console, IAM, CLI, and S3 verification steps.

Transcribe uses the profile and `AWS_REGION` from application configuration. Hindi (`hi-IN`), Indian English (`en-IN`), and automatic identification restricted to those languages are supported by this integration. AWS documents `hi-IN`/`en-IN` batch transcription and language identification, and lists `ap-southeast-2` for batch service use. Check current regional feature support before live use. [Supported languages](https://docs.aws.amazon.com/transcribe/latest/dg/supported-languages.html), [language identification](https://docs.aws.amazon.com/transcribe/latest/dg/lang-id-batch.html), [service regions](https://docs.aws.amazon.com/transcribe/latest/dg/).

## Current implementation status

Implemented and locally tested are the shared data contracts, FFmpeg metadata/audio/requested-frame preprocessing, private S3 helpers and URL endpoints, and Amazon Transcribe batch orchestration. Transcribe supports content/settings caching, bounded polling, deterministic job names, timestamped SpeechEvents, and evidence links to the S3 audio. AWS integration is tested with mocks. No paid live transcription was run, so live AWS configuration is not marked verified.

Adaptive sampling, Bedrock vision, RecipeAlign, extraction agents, CookGraph algorithms, TacitVerify algorithms, clarification workflows, DynamoDB integration, processing orchestration, and interactive recipe playback remain pending. See [docs/DEVELOPMENT_LOG.md](docs/DEVELOPMENT_LOG.md).

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [AWS setup](docs/AWS_SETUP.md)
- [API reference](docs/API_REFERENCE.md)
- [Cost management](docs/COST_MANAGEMENT.md)
- [Testing](docs/TESTING.md)
- [Development log](docs/DEVELOPMENT_LOG.md)
