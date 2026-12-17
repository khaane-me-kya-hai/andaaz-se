# Andaaz Se

Andaaz Se turns traditional Indian cooking videos into evidence-backed, interactive recipes. This repository contains the initial web and API foundation. Recipe extraction and processing algorithms are not implemented yet.

## Prerequisites

- Node.js 20.9 or newer and npm
- Python 3.11 or newer
- FFmpeg installed and available on `PATH` for future media processing

The backend dependencies include FastAPI, Pydantic, OpenCV, NetworkX, Boto3, and Strands Agents. AWS settings are optional for local development. The health endpoint does not make AWS calls.

## Local setup

In one terminal, install and start the API from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".\backend[test]"
uvicorn app.main:app --app-dir backend --reload
```

The API health endpoint is `http://127.0.0.1:8000/api/health` and the interactive API docs are at `http://127.0.0.1:8000/docs`.

Run the backend test from the repository root with `python -m pytest backend/tests`.

In another terminal, start the frontend:

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000`. Copy `.env.example` to `.env` only when needed. Never commit credentials. No AWS resources are provisioned by local setup.

## Project layout

- `frontend/` Next.js, TypeScript, and Tailwind user interface
- `backend/app/api/` FastAPI routes
- `backend/app/core/` application configuration
- `backend/app/schemas/` Pydantic contracts
- `backend/app/processing/` media preprocessing, alignment, evidence retrieval, orchestration, and graph modules
- `backend/app/agents/` Strands Agents integration point
- `backend/app/storage/` S3 and DynamoDB integration points
- `backend/tests/` local API tests

Core algorithms and AWS integrations remain future work.

The `frontend/components/` folder records the planned interactive recipe player, original voice playback, visual progress comparison, evidence-grounded graph Q&A, and utensil calibration features. These remain unimplemented.
