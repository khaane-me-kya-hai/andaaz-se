# Andaaz Se — preserve the way your family cooks

**A family cooking video becomes an evidence-backed living recipe, not just a transcript.**  
Built for AWS × WeMakeDevs Winter Hacks 2026 (17–20 December).

A family member may say "a little ghee", show a texture, or silently change the heat. Conventional recipes lose those details. Andaaz Se keeps the original narration and timestamped visual evidence, asks for clarification instead of inventing measurements, and guides the next cook through the family's own method.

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

**The differentiator is the evidence-to-action loop:** record → align → validate → cook → improve. The product does not claim that a model can infer an exact amount from an image, understand taste, or automatically verify successful cooking.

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

The demonstrated application runs locally with real AWS services in `ap-southeast-2` and explicitly configured Google Gemini (`gemini-3.5-flash-lite`) for vision and Strands extraction. An EC2 hosting attempt reached dependency installation but did not complete authenticated AWS runtime connectivity; no public application URL is claimed. A separate deployment is not needed to reproduce the demonstrated local/cloud flow. No new infrastructure is required for this submission.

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

In your **local, git-ignored** `.env`, use your own bucket, table and AWS profile or standard credential chain. Do not use another team's infrastructure. For Gemini, set `AI_PROVIDER=gemini` and `GEMINI_MODEL=gemini-3.5-flash-lite`, then provide `GEMINI_API_KEY` securely in the backend's environment. Bedrock remains the default unless explicitly selected. Adjust the transcription duration limit only for authorized recordings; the default is 300 seconds. The real 406.73-second demo required a higher limit. Set `COOKSYNC_CAMERA_ENABLED=true` only if you intend to use opt-in camera guidance. The manual path works without it.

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

## Demonstration journey

1. Preserve a family recipe: upload the source and start the consented job.
2. Inspect the recorded pipeline stages and the evidence-linked draft. Resolve any required clarification; do not fabricate missing details.
3. Review and publish the exact validated revision privately.
4. Open Recipe Overview, check timestamped citations, ask a grounded question, and select a confirmed utensil or quantity multiplier.
5. Start CookSync, preview the original audio/video reference, use optional camera observations if enabled and confirm actions manually. Finish to inspect the reproduction summary and, if invited, propose a correction via Recipe Relay.

[Real-video verification and recovery notes](docs/REAL_VIDEO_VALIDATION.md)

## Verification and limitations

The integration release [f7ff6c0](https://github.com/khaane-me-kya-hai/andaaz-se/commit/f7ff6c0b690103464ce6a21b664b949e1d6afd32) passed [GitHub Actions CI run #63](https://github.com/khaane-me-kya-hai/andaaz-se/actions/runs/50533604534): complete backend suite, FFmpeg integration, Python compilation, frontend tests, TypeScript, production build and three browser regression scenarios (recipe privacy/publication, Translator/CookSync, GraphRAG). These automated tests use synthetic media and mocked cloud/model calls.

The operator also reported a real Gajar Halwa end-to-end run and working CookSync. Earlier real-video stages produced saved transcript, frame observations and aligned evidence, exposed extraction grounding failures, and were recovered using validated existing evidence rather than repeating the whole pipeline. This is a hackathon prototype, not a production certification. Broad recipe coverage, multilingual factual accuracy, live camera recognition quality, and public hosting remain unverified. Camera findings are advisory; no automatic camera-driven advancement or cooking-safety guarantee is provided. Model quotas and costs are account-specific.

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

Built collaboratively in the khaane-me-kya-hai repository. The final `main` code incorporates the PKS and Vineet histories; the selected connected application and one authoritative CookGraph/Strands/TacitVerify path are retained. See the commit history for attribution.

AI-assisted development used ChatGPT/Codex for implementation, debugging, documentation and regression work, with team-run live verification. Third-party libraries and cloud services retain their respective licenses and terms. Public source access does not grant permission to reuse private recordings, transcripts, API credentials or AWS resources. Use your own or explicitly authorized media; credits/permissions for demonstration footage must be handled by the submitting team.
