# Andaaz Se — preserve the way your family cooks

**AWS × WeMakeDevs Winter Hacks 2026 · 17–20 December**

When someone says “a little ghee” and tilts the pan toward the camera, the words tell only part of the story. Andaaz Se turns a family cooking video into a private recipe you can cook from. Each supported step links back to the recording so you can see the texture and hear the original instructions. If a quantity is unclear, the recipe keeps the family's wording and asks for clarification where needed.

[Walk through the demo](#gajar-halwa-demo) · [Explore the architecture](#architecture) · [Run locally](#run-locally) · [Check CI](https://github.com/khaane-me-kya-hai/andaaz-se/actions/workflows/ci.yml)

## Gajar Halwa demo

The team ran the prototype locally with a private Gajar Halwa recording. The recording and credentials stay private. To follow along, use your own authorized video and the [local setup](#run-locally).

1. **Preserve the method.** In Recipe Studio, upload the recording and consent to processing. Open the draft and compare a step with the speech and frames that support it.
2. **Review the evidence.** Resolve required clarifications, complete review and privately publish the validated revision. In Recipe Overview, jump to a timestamp to hear the cook explain the step.
3. **Ask a question.** Try “How much ghee?” Check the cited evidence. When the recording gives only a qualitative amount, the Translator keeps it in the cook's words.
4. **Cook along.** Start CookSync and replay the original clip. Choose **Read step aloud** for browser narration. The ten-step Gajar Halwa demo includes Hindi coaching that can suggest grating whole carrots or flag a mismatch with the current step. Hindi and English playback depend on the voices installed on your device.
5. **Compare a checkpoint.** With camera analysis enabled and consent granted, select **Check Progress**. You have nine seconds to frame the carrots or cancel. Compare the tentative feedback with the original clip and confirm or correct progress yourself. You can complete the session manually with the camera off.
6. **Pass on a correction.** Review the session summary. With separate consent, use Recipe Relay to propose a change for expert review. The published recipe stays intact until a new revision is validated and published.

## What you can do

| Experience | What the prototype does |
| --- | --- |
| **Recipe Studio** | Upload an authorized cooking recording to private S3; extract speech, selected visual evidence and structured recipe claims; review uncertain details. |
| **RecipeAlign** | Align timestamped speech and visual observations, preserve unmatched evidence, and selectively retrieve additional frames where evidence is missing. |
| **CookGraph + TacitVerify** | Build a procedural knowledge graph of actions, ingredients, quantities, states, dependencies and evidence; check grounding and consistency; route unresolved details to human clarification. |
| **Family cookbook** | Approve and privately publish an exact validated recipe revision. Revisit the original recording at evidence timestamps with its original audio. |
| **Andaaz Translator** | Adapt confirmed numeric measurements and owner-confirmed utensil capacities; keep qualitative or unresolved amounts unchanged. |
| **CookSync** | Follow the current recipe action, preview or replay source references, optionally compare tentative camera observations against checkpoints, confirm progress manually, and correct the session. |
| **GraphRAG** | Ask supported recipe and session questions in English, Hindi or Hinglish; receive graph-grounded answers with citations, or an explicit uncertainty/abstention. |
| **Recipe Relay** | See a private reproduction summary and, with explicit consent, propose improvements for expert review and revalidation before a new private publication. |

## Architecture

```mermaid
flowchart TD
    U["Family recording · Next.js"] --> A["Authenticated FastAPI"]
    A --> S["Amazon S3 · private upload"]
    S --> P["Workflow + FFmpeg"]
    P --> T["Amazon Transcribe · timed speech"]
    P --> F["OpenCV / FFmpeg · sparse frames"]
    F --> V["Selected vision provider · Gemini or Bedrock"]
    T --> R["RecipeAlign"]
    V --> R
    R --> G{"Evidence gaps?"}
    G -->|"Targeted retrieval · max 2 attempts"| F
    G -->|"Sufficient or budget exhausted"| E["AWS Strands Agents · grounded extraction"]
    E --> C["CookGraph · NetworkX"]
    C --> Q["TacitVerify"]
    Q -->|"Clarification required"| H["Human clarification / review"]
    H --> C
    Q -->|"Passed + owner approval"| K["Private immutable recipe"]
    K --> O["Recipe overview · evidence / Translator / GraphRAG"]
    K --> L["CookSync · manual-confirmed progress"]
    L --> J["Session summary / Recipe Relay"]
    J -->|"Consented proposal + expert approval"| H
    A -.-> D["Amazon DynamoDB · metadata / revision pointers"]
    P -.-> S
    K -.-> D
    K -.-> S
    L -.-> D
```

See [the final architecture](docs/ARCHITECTURE.md) for trust boundaries, module contracts, recovery behavior, and the actual demo configuration. [Original architecture diagram](architecture.png) documents the initial design (before the explicit Gemini adapter and later user-facing features).

### AWS integration

| AWS service / technology | Role in Andaaz Se | Hackathon demo status |
| --- | --- | --- |
| Amazon S3 | Private source recordings, audio/transcription results, immutable evidence and revision artifacts; presigned upload and playback | Live storage round trips and real source-video use reported by the operator |
| Amazon Transcribe | Timestamped original narration and word evidence | Live Hindi transcription used in the real-video pipeline |
| Amazon DynamoDB | Owner-scoped job, draft, publication, calibration and session metadata | Live read/write smoke checks and application use reported by the operator |
| AWS Strands Agents SDK | Bounded structured recipe extraction over already-collected evidence | Real extraction executed with the configured Gemini model |
| Amazon Bedrock | Alternative supported vision/extraction provider; default configuration | Implemented and mock-tested; live model access remained blocked |

The demo used a local frontend and backend with AWS resources in `ap-southeast-2` and explicitly selected Gemini (`gemini-3.5-flash-lite`) for vision and Strands extraction. There is no public hosted demo. See the [real-video validation notes](docs/REAL_VIDEO_VALIDATION.md) for the evidence collected and how the team recovered from extraction failures.

## Run locally

### Requirements

- Python 3.11+ (CI uses 3.12)
- Node.js 22 and npm
- FFmpeg and FFprobe on PATH
- Your own private AWS S3 bucket, DynamoDB table with string `PK` / `SK` keys, and permission for Amazon Transcribe; see [AWS setup](docs/AWS_SETUP.md).
- For the demonstrated Gemini configuration: a key from your own account, confirmed quota, and informed permission to process the recording. See [AI provider setup and privacy](docs/AI_PROVIDERS.md).

Clone the repository:

```powershell
git clone https://github.com/khaane-me-kya-hai/andaaz-se.git
cd andaaz-se
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e "./backend[test,gemini]"
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

In your **local, git-ignored** `.env`, use your own bucket, table and AWS profile or standard credential chain. Do not use another team's infrastructure. For Gemini, set `AI_PROVIDER=gemini` and `GEMINI_MODEL=gemini-3.5-flash-lite`, then provide `GEMINI_API_KEY` securely in the backend's environment. Bedrock remains the default unless explicitly selected. The 406.73-second demo exceeded the default 300-second transcription limit. For longer authorized videos, review costs and adjust `AWS_TRANSCRIBE_MAX_AUDIO_DURATION_SECONDS` before processing. Set `COOKSYNC_CAMERA_ENABLED=true` only if you intend to use opt-in camera guidance. The manual path works without it.

Generate a private access key for your local demo. The server stores only its SHA-256 digest. The following PowerShell commands configure a new owner in the current backend terminal and copy the original key to your clipboard; paste it only into the local sign-in form.

```powershell
$ownerKey = python -c "import secrets; print(secrets.token_urlsafe(32))"
$sha = [System.Security.Cryptography.SHA256]::Create()
try {
    $digest = [BitConverter]::ToString(
        $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($ownerKey))
    ).Replace("-", "").ToLowerInvariant()
} finally { $sha.Dispose() }
$env:API_TOKEN_HASHES = @{ demoOwner = $digest } | ConvertTo-Json -Compress
$ownerKey | Set-Clipboard
Remove-Variable ownerKey
```

Keep the credential and owner identity stable if you need to revisit the same private cookbook. An empty token-hash registry denies private API access. Never commit the generated key, the real registry, or the populated environment file. See [authentication and API](docs/API.md).

Start the backend from the repository root:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open a **second terminal** in the same checkout:

```powershell
cd frontend
$env:ANDAAZ_API_ORIGIN = "http://127.0.0.1:8000"
npm ci
npm run dev -- --hostname 127.0.0.1 --port 3000
```

- App: http://127.0.0.1:3000
- Backend health: http://127.0.0.1:8000/api/health
- API explorer: http://127.0.0.1:8000/docs

Use the family access key to sign in, then clear the clipboard. Upload only a recording you are authorized to process. Confirm the external-provider consent and review cost/quota before starting. The original remains private in S3. Do not share a family recording publicly simply because this source repository is public.

## Verification and limitations

[GitHub Actions](https://github.com/khaane-me-kya-hai/andaaz-se/actions/workflows/ci.yml) runs the backend and frontend suites, FFmpeg integration, Python compilation, TypeScript checks, a production build and browser regressions for private publication, Translator, CookSync and GraphRAG. These checks use synthetic media and mocked cloud and model calls.

The team's [Gajar Halwa run](docs/REAL_VIDEO_VALIDATION.md) covers one family recipe. Accuracy across dishes, languages and camera conditions remains unverified. Camera observations are advisory and never advance a step automatically. They cannot establish taste, exact quantities or cooking safety.

Run the offline checks:

```powershell
python -m pytest backend/tests -q
python -m compileall -q backend/app backend/tests scripts
cd frontend
npm ci
npm test
npm run typecheck
npm run build
```

Normal tests do not make live AWS/AI calls. Live smoke tools and workflows require separate authorization and cost/consent checks; see [testing](docs/TESTING.md).

## Source layout and documentation

| Location | Purpose |
| --- | --- |
| `frontend/` | Next.js, React, TypeScript, Tailwind; private application views |
| `backend/app/api/` | Authenticated routes, workflow orchestration and private projections |
| `backend/app/processing/` | Media, Transcribe, sampling, vision, alignment, retrieval, graph, validation, clarification, Translator, CookSync and GraphRAG |
| `backend/app/agents/` | Strands extraction, evidence grounding and procedural recovery |
| `backend/app/storage/` | Private S3/DynamoDB repositories, immutable revision artifacts and publication |
| `backend/tests/`, `frontend/tests/` | Backend/frontend/browser regression coverage |
| `scripts/`, `.github/workflows/` | Offline replay tools, gated smoke tests and CI |
| `datasets/tacitbench-manifest.csv` | Header-only metadata template; no distributed recording dataset |

- [Architecture](docs/ARCHITECTURE.md) · [Product flow](docs/PRODUCT_FLOW.md)
- [AWS setup](docs/AWS_SETUP.md) · [AI providers and consent](docs/AI_PROVIDERS.md) · [Cost management](docs/COST_MANAGEMENT.md)
- [Private API](docs/API.md) · [Detailed API reference](docs/API_REFERENCE.md) · [Persistence](docs/PERSISTENCE.md)
- [Testing](docs/TESTING.md) · [Real-video validation](docs/REAL_VIDEO_VALIDATION.md) · [Development history](docs/DEVELOPMENT_LOG.md)
- [Public-release secret audit](docs/SECURITY_AUDIT.md)

## Team, credits and privacy

Built by [khaane-me-kya-hai](https://github.com/khaane-me-kya-hai/andaaz-se/graphs/contributors) for AWS × WeMakeDevs Winter Hacks 2026.

AI-assisted development used ChatGPT/Codex for implementation, debugging, documentation and regression work, with team-run live verification. Third-party libraries and cloud services retain their respective licenses and terms. Public source access does not grant permission to reuse private recordings, transcripts, API credentials or AWS resources. Use your own or explicitly authorized media; credits/permissions for demonstration footage must be handled by the submitting team.
