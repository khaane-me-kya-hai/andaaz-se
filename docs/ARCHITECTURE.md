# Andaaz Se — final hackathon architecture

**Release baseline:** [f7ff6c0](https://github.com/khaane-me-kya-hai/andaaz-se/commit/f7ff6c0b690103464ce6a21b664b949e1d6afd32), integrated from the PKS and Vineet branches into `main`. This document describes the connected application, not a new implementation. The original design is retained in [architecture.png](../architecture.png) and [context.txt](../context.txt). The [product flow](PRODUCT_FLOW.md) also records the design requirements and milestone history.

## 1. System and deployment boundary

```mermaid
flowchart LR
    subgraph Client["User device"]
        B["Browser · Next.js views"]
        CAM["Optional local camera preview"]
    end
    subgraph App["Local demo runtime"]
        N["Next.js API proxy"]
        API["FastAPI · bearer auth + owner grants"]
        W["Workflow · bounded background worker"]
        M["FFmpeg / OpenCV / RecipeAlign"]
        X["Strands extraction"]
        G["CookGraph · TacitVerify"]
        CS["CookSync · Translator · GraphRAG · Relay"]
    end
    subgraph AWS["AWS · ap-southeast-2"]
        S3["S3 · private recordings and immutable artifacts"]
        DB["DynamoDB · owner-scoped PK / SK metadata"]
        T["Amazon Transcribe · timestamped speech"]
        BR["Bedrock · supported alternate inference provider"]
    end
    subgraph External["Explicitly consented external provider"]
        GM["Google Gemini · demonstrated model"]
    end
    B --> N --> API
    B -->|"Presigned POST / GET"| S3
    CAM -->|"Only selected frames after consent"| B
    API --> W --> M --> X --> G
    M -->|"Audio batch job"| T
    T --> S3
    M -->|"Selected frames"| GM
    X -->|"Grounded structured request"| GM
    M -.-> BR
    X -.-> BR
    W <--> S3
    W <--> DB
    API <--> CS
    G --> CS
    CS <--> DB
    CS <--> S3
    CS -.->|"Optional advisory perception"| GM
    CS -.-> BR
```

Solid model arrows represent the chosen Gemini demo path; dotted Bedrock arrows represent the supported alternative, not a second simultaneous model pipeline. `AI_PROVIDER` explicitly selects Bedrock (default) or Gemini for vision/extraction; no automatic fallback is allowed. CookSync's optional perception uses the same selected provider. Strands Agents is the AWS open-source agent SDK running in the API process, not a managed hosting service.

The real demonstration uses local Next.js and FastAPI with AWS S3, DynamoDB and Transcribe, and Gemini inference. A public EC2 deployment was attempted but runtime IAM connectivity was not completed. The application is not asserted to be Internet-hosted or production hardened. No new cloud resources or managed orchestration services were introduced for the release.

## 2. Capture-to-recipe pipeline

```mermaid
flowchart TD
    Start["Authenticated upload + confirmation"] --> Seal["Seal original · register private owner/source"]
    Seal --> Prep["Workflow / FFmpeg · media metadata + PCM audio"]
    Prep --> Speech["Amazon Transcribe · words + speech events"]
    Prep --> Sample["Adaptive frame sampler · actual timestamps"]
    Sample --> Vision["VisionService · selected provider"]
    Speech --> Align["RecipeAlign · align and assess sufficiency"]
    Vision --> Align
    Align --> Check{"Visual evidence gaps and budget?"}
    Check -->|"Yes · up to 2 additional attempts"| Target["Targeted time-window sampling"]
    Target --> Vision
    Check -->|"No or budget exhausted"| Extract["Strands · grounded draft extraction"]
    Extract --> Graph["CookGraph builder · typed nodes/edges"]
    Graph --> Verify["TacitVerify · deterministic checks"]
    Verify -->|"Unresolved clarifications"| Review["Human answers + typed correction approval"]
    Review --> Graph
    Verify -->|"Blocking failure"| Block["Preserve draft/evidence · recover when eligible"]
    Block -->|"Explicit bounded extraction-only retry"| Extract
    Verify -->|"Passed"| Approve["Exact-revision owner approval"]
    Approve --> Pub["Separate private publication"]
```

### Component contracts

| Stage | Canonical implementation | Responsibility |
| --- | --- | --- |
| Authentication | `app.api.auth.get_actor`, `app.api.routes` | Opaque bearer tokens verified against server-configured hashes; derive owner and specific reviewer grants before resource access. |
| Workflow | `app.api.workflow.Workflow` | Seal uploads, claim bounded jobs, checkpoint durable stages, handle consent, retries, extraction, clarification and validation. |
| Orchestration | `app.processing.orchestration.ProcessingOrchestrator` | Download registered source, preprocess, collect speech/visual data, align and retrieve additional evidence. |
| Media and sampling | `app.processing.media`, `app.processing.sampling` | FFmpeg / FFprobe validate media and extract audio/frames; OpenCV selects sparse temporal anchors and informative changes. |
| Speech | `app.processing.transcription` | Amazon Transcribe batch transcription, raw word timestamps, original speech and deterministic segments; cache by input/configuration. |
| Vision | `app.processing.vision.VisionService` | Analyze selected frames in bounded batches, ground observations in frame IDs and actual times, validate provider responses locally. |
| Alignment | `app.processing.alignment` | Temporal and semantic alignment, unmatched events, evidence sufficiency and targeted retrieval recommendations. |
| Retrieval | `app.processing.evidence.run_adaptive_retrieval` | Reuse current evidence, merge targeted windows, add bounded frames, reassess and preserve attempt/lineage records. |
| Extraction | `app.agents.extraction.ExtractionService` | One bounded Strands Agent using the configured provider; validate source selectors, evidence IDs, quotes, quantities and claim relationships. |
| Graph | `app.processing.graph.build_cookgraph` | Versioned procedural graph over accepted claims/evidence with deterministic NetworkX construction and queries. |
| Verification | `app.processing.verification.validate_cookgraph` | Structural, numeric, evidence and conservative contradiction/knowledge-gap checks; return issues and clarification requests. |
| Clarification | `app.processing.clarification.ClarificationService` | Preserve original expert response, independently reviewed typed correction, immutable revision, graph rebuild and revalidation. |
| Persistence / publication | `app.storage`, `RecipePublicationService` | Owner-scoped metadata and immutable artifacts; publish only the approved exact revision with passing validation. |

There is one production intelligence path. The connected PKS integration (`0b33748`) and authoritative CookGraph package (`59491a5`) are preserved. Vineet's compatible improvements are integrated into those same contracts. The superseded graph implementation from `328a7b2` is historical only, not an alternative runtime path.

## 3. Evidence, retrieval and recovery

- **Speech evidence:** preserve original words and segments with source-video identity, timestamps and language information. Supported language modes include Hindi and Indian English. Language or transcription uncertainty is retained.
- **Visual evidence:** use actual decoded timestamps and stable frame identities. Local image-change scores rank candidates, not semantic actions. Sparse frames may miss actions; model observations are not ground truth.
- **RecipeAlign:** match compatible temporal and semantic evidence, preserving unmatched speech/visual events and rejected pairings. The multilingual vocabulary supports common English, Hindi and Hinglish cooking terms without recipe-specific conditions. It is not comprehensive.
- **Adaptive retrieval:** at most two additional attempts, with cumulative initial-plus-additional frame and request budgets. Default total frame/request caps are 30/10, respectively; retry allowances are counted conservatively. Speech-only gaps do not automatically cause image retrieval. Reuse observed frame identities and actual timestamps, preserve the retrieval history and unresolved gaps.
- **Provider boundary:** explicitly configured Bedrock or Gemini, shared concurrency bounds and provider-specific cache identity. Gemini processing requires consent. A blocked provider, quota limit, failed response or validation error is surfaced; it is not replaced with fabricated or mock evidence.
- **Structured extraction:** the agent consumes collected evidence rather than controlling arbitrary external tools. Local checks validate claim basis, source quotes, references and supported measurements. Unsupported groups are excluded and reported, not silently treated as verified. Partial/draft output remains distinct from publication.
- **Recovery:** eligible failed jobs with complete saved processing evidence and an eligible unapproved draft can use explicit, bounded extraction-only retry. The workflow reuses prior evidence, can retain compatible grounded procedural claims, rebuilds the graph and validates a new revision. Repeated blocking issues preserve the old draft. Incomplete or missing saved evidence stops this recovery; no blanket bypass or automatic publication.

For detailed endpoint and storage fields see [API reference](API_REFERENCE.md), [private API](API.md), [persistence](PERSISTENCE.md), and [development history](DEVELOPMENT_LOG.md).

## 4. The procedural graph and verification boundary

`build_cookgraph(extraction: ExtractionOutcome) -> ProceduralCookGraph` constructs `CookGraphDocument` using the existing `builder.py`, `contracts.py` and `queries.py` package. The document retains typed claim and evidence nodes, relation edges, source and job identity, aligned events, unresolved candidates and structural diagnostics.

The graph supports ingredient/state/action relationships, declared transitions and preconditions, conditional and parallel actions, evidence references and candidate next-action queries based on explicitly supplied state. An unknown condition is not automatically satisfied. Action ordering and constraints come from grounded claims, not a guessed recipe.

TacitVerify consumes the same graph, checks evidence identity/source/timestamps, supported numeric literals, graph consistency and conservative knowledge gaps, and returns a structured validation report. Passing means the current rules passed; it is not proof of semantic accuracy, food safety or cooking success. Necessary clarification blocks publication until resolved. A typed correction must be authorized and approved, added as human evidence distinct from the original recording, and rebuilt into a new immutable revision. Owner approval and private publication are separate operations.

## 5. CookSync, contextual questions and the improvement loop

```mermaid
flowchart TD
    P["Published revision + passed validation"] --> Pin["Pin session · publication / revision / graph / utensil"]
    Pin --> Track["Deterministic manual tracker"]
    Track --> Step["Current / next candidate action"]
    Step --> Playback["Original timestamped reference + audio"]
    Camera["Local preview · opt-in sparse frames"] --> Observe["Bounded VisionService"]
    Observe --> Assess["Tentative graph-grounded checkpoint proposal"]
    Assess --> Screen["Show uncertainty and cautious warnings"]
    Screen --> Confirm["User confirms / corrects"]
    Step --> Confirm
    Confirm --> Track
    Pin --> Ask["GraphRAG · authorized claim-level citations"]
    Pin --> Scale["Translator · confirmed numeric measurements"]
    Track --> Summary["Private reproduction summary"]
    Summary -->|"Invitation + explicit consent"| Relay["Recipe Relay proposal"]
    Relay --> Human["Expert review · typed correction"]
    Human --> Reval["New draft graph + TacitVerify"]
    Reval -->|"Separate owner approval + publication"| P
```

- **CookSync:** session access is owner-scoped and pinned to the publication/revision/graph and confirmed target utensil. The tracker replays manual confirmation/correction history. Camera events are tentative, append-only findings; they do not automatically satisfy prerequisites, complete checkpoints or advance the tracker. Camera preview is optional and manual mode remains available. The original recording can be previewed at relevant evidence timestamps.
- **Translator:** a confirmed numeric quantity may be converted using compatible, owner-confirmed utensil capacity and scaled by the selected 1×–4× multiplier. Preserve original wording and unresolved/qualitative measurements; do not scale time, temperature or taste claims.
- **GraphRAG:** `POST /api/recipes/{recipe_id}/ask` reuses the published CookGraph, bounded claim/evidence lookup and read-only session replay. Supported question intents include ingredients, quantities, steps, states, next actions and source evidence. Responses carry claim IDs, evidence kind and timestamped citations or abstain. The answer path is deterministic, no external model synthesis or persistent question history. Hindi/Hinglish aliases are limited; synthetic benchmarks do not establish real-world answer accuracy.
- **Recipe Relay:** the owner may invite proposals for the current publication. A participant selects a sourced detail, proposes wording/reason and explicitly consents. Proposals share limited reviewed details, not session camera frames or complete personal session history. Reviewer decisions and typed corrections feed the existing clarification/revalidation flow. New publication requires separate approval, and prior sessions remain pinned to their original revision.

## 6. Persistence, security and consent

| Store / boundary | Design |
| --- | --- |
| DynamoDB | Existing one-table string `PK` / `SK` design; conditional, versioned owner-bound metadata, job/artifact pointers, clarification, publication, calibration and session records. |
| Private S3 | Registered original video, cached transcription and immutable evidence/revision artifacts. Large payloads stored outside bounded DynamoDB items; verify size and SHA-256 on reads. |
| Browser/API | Owner identity derived from server-configured token hashes. Next.js proxies authenticated API requests with private/no-store responses. |
| Upload/playback | Short-lived presigned capabilities issued only after authenticated resource/source checks; upload confirmed/sealed before processing. Evidence references are checked before media projection. |
| Model provider | Server-side configuration and explicit consent. Never include bearer tokens, API keys, private recordings or signed links in source control, issue comments or CI artifacts. |
| Camera | Opt-in video-only preview; selectively send bounded frames, not a continuous live stream. Default camera feature disabled. Raw transient camera frames not persisted by default. |
| Publication | Private by default. Approval, publication and sharing/Relay consent are distinct. Existing revisions and originals preserved. |

The standard credential provider chain supplies AWS credentials; no long-lived credentials belong in source code. AWS profiles/roles and region are configurable. Only the selected provider receives required evidence. Unpaid external inference may involve provider data-use/review terms; use appropriate consent and authorized, non-sensitive media. The local demo is not an Internet-ready security review, and public hosting would need HTTPS, operational access controls, lifecycle management, credential management, monitoring and distributed capacity/rate-limit decisions.

## 7. Verification and scope

The release code passed [CI run #63](https://github.com/khaane-me-kya-hai/andaaz-se/actions/runs/50533604534) on the exact integrated baseline: backend and media tests, Python compilation, frontend tests, TypeScript and production build, and three browser regression scenarios. Automated CI exercises mocked cloud/model services with synthetic media; it does not provision AWS resources or trigger paid inference.

Operator-reported live validation includes private AWS storage round trips, real Hindi transcription, Gemini text/vision and Strands extraction using the same implementation, recovery of grounded drafts, and a full Gajar Halwa application journey with CookSync. This is limited demo evidence, not a measured multi-recipe accuracy evaluation. The EC2 runtime IAM issue and Bedrock model-access blocker are not claimed resolved. See [real-video validation](REAL_VIDEO_VALIDATION.md), [testing](TESTING.md), [AI providers](AI_PROVIDERS.md), and [release audit](SECURITY_AUDIT.md).

No application code, data schemas, AWS infrastructure or locked architecture were changed to produce this final submission documentation.
