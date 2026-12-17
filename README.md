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

## S3 media storage

S3 operations use the configured bucket in `ap-southeast-2`. The root `.env.example` contains the hackathon bucket name, a 900-second presigned URL expiry, and a 104857600-byte (100 MiB) upload limit. Copy it to `.env` for local configuration, then provide credentials through Boto3's standard provider chain, such as an AWS profile/SSO session or an attached workload role. Never put credentials in `.env`. Uploaded objects remain private. No AWS client is created until a storage operation runs.

Create the bucket separately in the configured region. Keep S3 Block Public Access enabled and Object Ownership set to bucket-owner-enforced. The application does not provision or change bucket settings.

The API provides `POST /api/videos/upload-url`, which returns a presigned form POST with a content-length range condition, and `POST /api/media/download-url`, which returns a temporary GET URL for `videos/` and `evidence/` objects. Browser uploads must submit every returned `fields` entry as a multipart form field and the file as `file`. Configure bucket CORS for the exact frontend origin(s), `POST` (and `GET` if the browser reads signed objects directly), and required headers. A minimal development CORS rule is:

```json
[
  {
    "AllowedOrigins": ["http://localhost:3000"],
    "AllowedMethods": ["POST", "GET"],
    "AllowedHeaders": ["*"],
    "ExposeHeaders": ["ETag"],
    "MaxAgeSeconds": 3000
  }
]
```

Grant the application role only the object access it needs. The following is a minimal policy for generated originals, evidence, and server-side artifacts handled by the storage helpers. Replace the bucket name and narrow prefixes further when deployment paths are fixed:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject"],
      "Resource": [
        "arn:aws:s3:::YOUR_BUCKET/videos/*",
        "arn:aws:s3:::YOUR_BUCKET/audio/*",
        "arn:aws:s3:::YOUR_BUCKET/evidence/*",
        "arn:aws:s3:::YOUR_BUCKET/intermediate/*",
        "arn:aws:s3:::YOUR_BUCKET/recipes/*"
      ]
    }
  ]
}
```

For an optional real upload test, run the API with bucket configuration and valid local AWS credentials, request a URL using `curl` with a small MP4 filename, MIME type `video/mp4`, and exact byte count, then submit the returned URL and all returned form fields with `curl -F 'field=value'` plus `-F 'file=@sample.mp4;type=video/mp4'`. The bucket CORS rule is needed for browser-origin requests, not command-line curl. This test is optional and is not run by the automated suite.

The `frontend/components/` folder records the planned interactive recipe player, original voice playback, visual progress comparison, evidence-grounded graph Q&A, and utensil calibration features. These remain unimplemented.
