# Finalized architecture

This document follows the locked backend flow in `context.txt` and `architecture.png`. The five-view product journey and future CookGraph/CookSync requirements are locked in [PRODUCT_FLOW.md](PRODUCT_FLOW.md). The implementation is incremental and does not remove or replace planned components.

## End-to-end flow

1. React/Next.js presents upload and interactive recipe experiences.
2. FastAPI issues a private S3 presigned upload policy for a source video.
3. Authenticated FastAPI upload routes issue a private S3 upload capability, then verify and seal the uploaded source under its owner. `app.api.workflow.Workflow` claims and checkpoints the job through owner-scoped DynamoDB repositories and schedules the worker. `ProcessingOrchestrator` runs local FFmpeg processing and the multimodal stages.
4. The resulting audio is transcribed in Amazon Transcribe. In parallel, the local adaptive sampler selects a sparse set of images and the explicitly selected Bedrock or consent-gated Gemini provider analyzes those images in bounded batches.
5. RecipeAlign aligns timestamped speech and visual/gesture events. Evidence sufficiency checks identify gaps and adaptive retrieval is limited to at most two additional evidence retrieval **attempts**. An attempt may retrieve one or more frames as selected by the retrieval component. The limit counts attempts, not total frames.
6. The Strands extraction agent turns supported evidence into CookGraph. CookGraph uses NetworkX for ingredient state changes, action ordering, conditional and parallel steps, and evidence edges.
7. TacitVerify performs deterministic evidence-integrity, numeric-support, graph-consistency, conservative contradiction, knowledge-gap, and CookSync-readiness checks. It returns a validation status and clarification candidates without changing the draft. The local human clarification service creates approved evidence-backed revisions, rebuilds CookGraph, and revalidates. It never publishes recipes or shares family media.
8. Owner-scoped processing/job metadata, recipe heads, immutable revision pointers, clarification checkpoints, approval records, and private publication receipts use one DynamoDB table. Large processing snapshots, local audio/frame artifacts, clarification ledgers, and immutable recipe revisions use the existing private S3 bucket.

## Component responsibilities and status

| Component | Responsibility | Status |
|---|---|---|
| Next.js frontend | Connected private upload, Home, Recipe Studio, Recipe Overview, Translator, utensils, manual CookSync, and reference player | Implemented for existing flows. Recipe Relay and camera-driven guidance remain pending |
| FastAPI | Authenticated private upload, processing, recipe, clarification, publication, calibration, and CookSync APIs | Integrated and tested with mocked AWS services. Private owner/reviewer grants remain enforced |
| Shared Pydantic schemas | IDs, timestamps, provenance, recipe graph, jobs | Implemented |
| S3 storage | Private URLs, object keys, local transfers, metadata | Implemented, mocked tests |
| FFmpeg/FFprobe | Metadata, synchronized 16 kHz mono PCM WAV, requested frames and near-EOF last-frame fallback | Implemented; synthetic integration test requires local binaries |
| Amazon Transcribe | Batch job, Hindi/Indian English/single- and multi-language ID, cached JSON, raw word events and deterministic speech segments | Implemented, mocked tests only |
| Adaptive sampler | Sparse, locally scored frame selection and targeted timestamp-window sampling | Implemented, deterministic local tests including FFmpeg synthetic video; no AWS calls |
| Vision providers | One VisionService supports explicitly selected Bedrock Converse or consent-gated Gemini analysis of selected images as evidence-backed timestamped visual events, with optional private S3 persistence | Implemented; provider calls mocked, live access unverified |
| RecipeAlign | Deterministic multimodal alignment and evidence sufficiency recommendations | Implemented |
| Adaptive evidence retrieval | Bounded targeted sampling, vision analysis, reassessment and clarification handoff | Implemented; mocked Bedrock tests only |
| Strands extraction | Evidence-grounded draft recipe and CookSync checkpoint extraction through the existing ExtractionService | Implemented with mocked Bedrock/Gemini tests; live access unverified |
| CookGraph | Deterministic graph construction and validation, ingredient state transitions, preconditions, permitted, conditional and parallel transitions, timestamped evidence, uncertainty, bounded retrieval queries, and transition assessment | Implemented with deterministic tests and connected manual CookSync session persistence/UI. Camera-driven state recognition remains pending |
| TacitVerify | Evidence integrity, quantities, conservative contradiction checks, CookGraph consistency, knowledge-gap and CookSync-readiness assessment | Implemented deterministic module; connected to clarification and exact-revision private publication gates |
| Human clarification | Evidence-linked requests, revision-bound answers, owner review, immutable draft revisions, graph rebuild and TacitVerify revalidation | Connected to authenticated recipe routes and durable owner-scoped storage |
| DynamoDB | Owner-scoped processing metadata, optimistic checkpoints, recipe heads, revision pointers, clarification workflow pointers, approval and private publication metadata | Implemented through lazy injectable single-table repositories; tested with fake clients, live AWS unverified |
| S3 persistence | Immutable content-addressed processing snapshots, local evidence files, clarification ledgers, and recipe revision artifacts | Implemented using existing private bucket; checksums/size verified; live AWS unverified |
| Publication boundary | Exact-revision owner approval, revalidated graph/validation binding, private publication receipt | Connected to authenticated owner routes; publication stays private and sharing consent is separate |
| Orchestrator | Source validation/download, preprocessing, parallel transcription and sampling, visual analysis, alignment, bounded retrieval, draft extraction, graph build, TacitVerify, clarification handoff, status/progress and retry | Connected worker workflow with owner-scoped DynamoDB checkpoints and private S3 artifacts |

## Future product integration

The product views build on the validated recipe graph, DynamoDB metadata, and private S3 evidence. Recipe Studio uses the recording pipeline; CookSync consumes a validated recipe version and selectively observes a separate live session. Its opt-in browser camera requests video only, prefers the rear camera, keeps preview local, and posts selected JPEG frames only after session and provider consent. Existing `VisionService` uses the configured Bedrock or Gemini provider without fallback and returns tentative findings tied to a current-session frame identity. Atomic versioned session writes reserve per-session frame, request and output-token caps before invocation. Raw camera frames are temporary and are not persisted by default. These findings are append-only perception events and never enter `Tracker.replay()` as confirmations. Deterministic tracking applies only existing manual confirmations and corrections. Tracking drives adaptive playback from the original timestamped video and voice. GraphRAG retrieves authorized graph evidence and expert answers. Recipe Relay feeds proposed changes back through expert approval and TacitVerify before a new version is published. See [the product flow](PRODUCT_FLOW.md) for user-facing behavior and consent boundaries.

## Shared data contracts

`backend/app/schemas/` defines `ContractId`, `MediaSeconds` (seconds), bounded `Confidence`, `SpeechEvent`, `VisualEvent`, `AlignedEvent`, `EvidenceReference`, retrieval and sufficiency results, ingredient/action/graph contracts, validation issues, clarification contracts, validated recipes, and processing job status. Transcription creates `SpeechEvent` instances and `EvidenceReference` instances with original text, word timestamps, confidence when supplied by AWS, detected/source language, audio URI, and source video ID. No measurement is inferred by the speech module.

## Module dependencies

```text
FastAPI media route ──> S3 storage ──> Boto3 S3
processing.media ──> FFmpeg / FFprobe subprocesses
processing.transcription ──> processing.media (video entry point)
                         ├──> storage.S3Storage
                         ├──> Boto3 Transcribe (lazy client)
                         └──> schemas.SpeechEvent / EvidenceReference
scripts/transcribe_smoke.py ──> processing.media + storage + processing.transcription
processing.sampling ──> OpenCV sequential candidate analysis
                    └──> processing.media.extract_frames (FFmpeg, selected timestamps only)
processing.vision ──> selected SampledFrame / SamplingResult only
                   ├──> explicitly selected Bedrock Converse or Google GenAI client
                   ├──> schemas.VisualEvent / EvidenceReference
                   └──> optional storage.S3Storage evidence/results
processing.evidence ──> alignment recommendations + targeted sampling + VisionService
                    └──> alignment reassessment and clarification candidates
app.agents.extraction ──> transcription + vision + alignment + optional retrieval outcome
                      ├──> one Strands Agent / selected Bedrock or Gemini model
                      └──> evidence-grounded ExtractionOutcome
app.processing.graph ──> builder + versioned graph contracts + bounded CookSync queries
app.processing.verification ──> deterministic TacitVerify over ProceduralCookGraph
app.processing.clarification ──> revision-bound answer/review/correction workflow
app.api.workflow.Workflow ──> authenticated route dependencies + bounded background job claim
                      ├──> ProcessingOrchestrator and selected ExtractionService
                      ├──> DynamoProcessingJobRepository + DynamoClarificationRepository
                      └──> RecipePublicationService + S3/DynamoDB private artifacts
app.storage.drafts ──> immutable DraftRevision artifacts + conditional current revision pointer
app.storage.publication ──> exact-revision owner approval + private publication receipt
app.processing.cooksync ──> persisted manual session + deterministic CookGraph tracker
```

`ProcessingJob` stores job status, current processing stage, progress, attempt, retryability, errors, and external-provider consent provenance. `DynamoProcessingJobRepository` persists versioned job checkpoints and large evidence/extraction contracts as private owner-scoped S3 artifacts. `DynamoClarificationRepository` stores immutable draft revisions and clarification ledgers. The API workflow uses conditional writes and existing key layouts. It preserves the original source object and does not migrate existing records as part of routine processing.

The worker bounds active jobs, downloads the registered private source into a temporary workspace, and removes local video/WAV/frame files when the call finishes. Results required after cleanup are persisted through the owner-bound `OwnerStorage` artifact adapter. A completed processing job means validation passed and a draft is ready for owner review. Clarification-required jobs remain unresolved. Publication is a separate exact-revision owner approval and private publication operation. Sharing consent is independent.

Bedrock access errors, including `ValidationException: Operation not allowed`, stop the affected job while preserving earlier successful results. Gemini quota exhaustion also stops without provider or model fallback. Normal CI mocks Transcribe, S3, DynamoDB, Bedrock, and Gemini. The app never substitutes mock responses in production. One VisionService is reused for the initial analysis and targeted retrieval within a processing run.

The connected workflow and existing records use the selected PKS contracts in `app.agents.extraction`, `app.processing.graph`, `app.processing.verification`, `app.processing.clarification`, `app.processing.orchestration`, and `app.storage`. Vineet commits remain in history. Superseded implementations are not imported by the production tree. No key migration or automatic record rewrite is part of this integration. See [PERSISTENCE.md](PERSISTENCE.md) for key layout, setup, IAM, recovery behavior, and mocked persistence verification.

## Adaptive sampling design

`backend/app/processing/sampling/` performs one sequential OpenCV decode pass at a bounded candidate interval. Frames are resized to a small analysis surface and are not written to disk during analysis. Its deterministic low-level score combines normalized grayscale pixel differences (35%), histogram differences (35%), and optical-flow magnitude (30%). A short-history comparison helps reveal gradual visual changes. Large histogram or combined changes are flagged as potential scene transitions. These are image-change signals only and do not identify food, actions, or gestures.

Selection preserves the beginning and final requested context and reserves evenly spaced temporal anchors based on `baseline_fraction`. Remaining budget favors high scores. Perceptual difference hashes and timestamp separation suppress redundant scored candidates. Baseline anchors and endpoint context may intentionally retain visually similar frames so static periods still have temporal coverage. A final timestamp request is made at the end boundary when the last decoded frame precedes container duration. FFmpeg's existing extraction helper returns the actual decoded timestamp, including its near-EOF fallback.

Candidate analysis is streamed with only a few small grayscale arrays resident. The number of analysis candidates is capped by `max_candidates` (default 1,800). Selected image count is hard-limited by `frame_budget` (default 30, maximum 300). Targeted-window analysis seeks OpenCV to the requested start time when the decoder supports seeking, so a short late-video window avoids decoding the entire preceding timeline. Selection cache identity includes source content hash, configuration, time window, exclusions, and output directory. FFmpeg continues to cache image artifacts by source hash and extraction parameters. The retrieval component calls the timestamp-window function with narrower intervals, a smaller budget, and earlier frame IDs/timestamps to exclude. The sampler does not decide whether retrieval should run and does not implement Bedrock.

Results contain each source video ID, requested and actual seconds, local frame path, stable content/timestamp-derived frame ID, bounded importance score, and selection reason. `SamplingStatistics` reports duration, requested/effective intervals, candidate and selected counts, budget, temporal-anchor count, potential scene-change count, suppressed near duplicates, mean selected score, analysis window, and cache status. Frames expose conversion to the shared `EvidenceReference` contract.

Transcribe WAV keys are based on video ID and content hash. Transcription output keys and job names are derived from audio content hash, language mode/options, and region. Cached output is checked before uploading audio or submitting a paid job. The output JSON is stored in the configured S3 bucket. Audio is validated as uncompressed mono 16-bit PCM WAV at 16 kHz and is limited to 300 seconds by default before AWS calls. Smoke tooling lowers that cap to 60 seconds. `word_events` preserve raw word timestamps and `speech_events` group deterministically at sentence punctuation or pauses greater than one second. Segment confidence remains unknown rather than averaging word confidence. Clients are created on first operation using the same injected `AWS_REGION` and `AWS_PROFILE` settings and Boto3 credential provider behavior.

## Security boundary and dataset tooling

Public media URL authorization/ownership is not implemented. Until it is, upload/download URL routes require `APP_ENV=development` and a loopback client. They enforce a fixed per-process limit of 30 requests per minute per loopback address. Any non-development environment returns `503`, and non-loopback requests return `403`. Production exposure requires real authentication, per-object ownership checks, and distributed rate limiting before enabling these endpoints.

The root `.gitignore` excludes TacitBench directories, common raw media formats, `.cache/`, `artifacts/`, and processed-data directories. `datasets/tacitbench-manifest.csv` is a tracked header-only template. `scripts/transcribe_smoke.py` accepts an arbitrary local video path or an existing `videos/` S3 key. It defaults to local dry-run. S3 requests require `--allow-aws`, and Transcribe additionally requires `--allow-paid-transcription`.

## Preserved constraints

- Preserve original speech and timestamp/evidence provenance.
- Keep processing deterministic where possible and cache reusable artifacts.
- Keep objects private and do not store AWS credentials in source control.
- Never invent measurements or evidence.
- Adaptive evidence retrieval remains capped at two additional attempts.
- Do not change the finalized architecture without approval.

## Bedrock vision

`app.processing.vision.VisionService` accepts only `SampledFrame` and `SamplingResult` outputs from the adaptive sampler. It orders frames by actual decoded timestamp, enforces a configurable maximum of 30 distinct frames per video, and sends small image batches through the Bedrock Runtime Converse API. The default is `amazon.nova-lite-v1:0` in `ap-southeast-2`, temperature zero, four frames per request, 1,200 output tokens, 10 inference requests, two application retries, and a 60-second read timeout. `AWS_BEDROCK_REGION`, model ID, and profile are independently configurable from S3 and Transcribe. A configured IAM role ARN is assumed through STS using the independent Bedrock profile or standard provider chain. Hosted IAM roles do not require a profile.

Each prompt includes frame IDs and actual timestamps as evidence labels. The response schema contains no timestamp fields. Pydantic rejects unknown fields, invalid confidence values, empty evidence lists, and IDs absent from the supplied batch. Valid observations become shared `VisualEvent` objects with `EvidenceReference` entries from `SampledFrame.to_evidence_reference()`. Single-frame gesture labels are suppressed. A typed gesture is emitted only when the model marks it visibly supported across multiple distinct timestamps with confidence at least 0.7. Uncertain text remains labeled as uncertain. The vision model is instructed to omit quantities, temperatures, durations, and invisible ingredients. Textual semantic claims still depend on model behavior and must be checked by later validation.

Successful batches are written to a local content/configuration cache before the next inference request. Cache identity includes ordered image hashes and frame IDs/timestamps, source video ID, model ID, prompt version, batch size, temperature, and token limit. On cache hits no Bedrock request is made. When `persist_evidence=True`, the service additionally uploads the supporting frames and analysis JSON using existing private S3 helpers and keys. The option also enables S3 result-cache lookup. Default analysis makes no S3 calls. Storage failure is surfaced to the caller. The module does not send video files, choose sampler frames, or perform retrieval decisions.

Public entry points are `VisionService.analyze_frame(frame)`, `VisionService.analyze_sampling_result(result)`, and `VisionService.analyze_evidence_window(result)`. The last method consumes the result of a caller-requested sampler window and does not decide whether to retrieve more evidence.

Live-access status: the user reported `ValidationException: Operation not allowed` from Amazon Bedrock. This is recorded as an AWS-side access blocker. No live calls were made to diagnose it. The code surfaces this response with guidance to verify account/model access, model/region compatibility, and applicable cross-account policies. It does not change models or retry the validation error. All current verification is mocked and does not establish live AWS access.
## RecipeAlign implementation

`processing.alignment` consumes `TranscriptionResult` and `VisionAnalysisResult`, or direct shared event lists. Segmented speech drives alignment and word events add original provenance. A chronological forward window compares intervals within a two-second default tolerance. Semantic terms gate matches. Connected speech/vision pairs form one-to-many and many-to-one `AlignedEvent` components. Unmatched events remain separate. Rejected pairs distinguish unknown terms from contradictions. Different nearby actions with no shared action term are unknown, not automatically contradictory, and cannot merge through a shared ingredient alone. The module produces deterministic sufficiency assessments and retrieval recommendations without performing retrieval. CookGraph and TacitVerify consume those results through their separate integrated packages.

The score is `(0.35 × temporal + 0.45 × semantic + 0.20 × evidence quality) × (0.6 + 0.4 × minimum source confidence)`, with missing source confidence treated as a neutral 0.5. A match requires compatible semantics, semantic score at least 0.25 and final score at least 0.48. These scores rank deterministic evidence matches and are not calibrated probabilities. Bedrock live access is still blocked by `ValidationException: Operation not allowed`, so RecipeAlign integration uses synthetic contracts.

## Adaptive evidence retrieval

`processing.evidence.run_adaptive_retrieval()` takes an existing transcription, sampling result, vision result, source-video duration and optionally an existing alignment. It selects only visual evidence gaps from RecipeAlign. Overlapping windows are merged, ordered by priority, and clamped to `[0, duration]`. Each attempt calls `sample_timestamp_window()` at a finer interval and excludes earlier frame IDs and decoded timestamps. New frames pass to `VisionService.analyze_evidence_window()`. New visual events and observations are merged by stable IDs, then RecipeAlign is reassessed with original word evidence. Unchanged aligned IDs remain stable; changed groups have explicit lineage links. Attempt records and shared sufficiency retrieval results retain timestamps and provenance. Outstanding insufficiencies become clarification candidates for a future expert workflow. Missing speech alone and unsupported visual quantities never trigger image retrieval.

The whole loop has at most two additional attempts. Default cumulative budgets, including initial analysis, are 30 frames and 10 inference requests, with at most eight frames in an attempt and a 0.5-second initial targeted interval. The second attempt uses half that interval. Before a VisionService call, the loop reserves one request per batch for every configured retry, so even a failed call cannot exceed the request cap. Successful calls debit their reported actual request count; a blocked call retains the full conservative reservation because the service does not report partial usage on errors. The loop does not make AWS calls directly and cannot silently replace a blocked Bedrock response. `VisionAccessBlockedError` ends retrieval with partial evidence and clarification candidates. This is processing-module behavior, not a public API or orchestration workflow. The live blocker remains `ValidationException: Operation not allowed`.

## Configurable vision and extraction model provider

`AI_PROVIDER` selects `bedrock` (default) or `gemini` for both VisionService and the existing Strands ExtractionService. The shared `app.processing.model_providers` module exposes `provider_identity()`, `create_strands_model()`, and `inference_slot()`. It does not provide automatic fallback. Bedrock retains its independent region, model, standard AWS credential/profile and optional cross-account role behavior. Gemini uses the official Google GenAI SDK for vision and the official Strands `GeminiModel` integration for extraction, configured by `GEMINI_API_KEY` and `GEMINI_MODEL`. The same VisionAnalysisResult, VisualEvent, ModelDraft, and ExtractionOutcome contracts are retained with additive provider/model provenance.

Gemini requires explicit per-job external-processing consent persisted in the job contract and rechecked by the worker. Vision checks consent before cache access. Both stages share a bounded per-process concurrency semaphore, existing request/frame/token limits, model-specific caches, and bounded retries. Quota exhaustion stops without provider/model fallback. Provider/model identity participates in provenance and cache keys. CI mocks external calls. See [AI_PROVIDERS.md](AI_PROVIDERS.md) for Google's current free-tier listing and sensitive-data warnings. A listing is not proof of account eligibility.

## Strands draft extraction

The selected production interface is `app.agents.extraction.ExtractionService.extract(outcome: ProcessingOutcome, *, external_ai_consent: bool = False) -> ExtractionOutcome`. It consumes transcript, vision, alignment and optional bounded retrieval already collected by the orchestrator. It creates draft claims grounded in supplied evidence IDs, preserves original quotes and uncertainty, and validates those references locally. It makes no additional vision requests and does not publish recipes. One bounded Strands Agent has no external tools. `AI_PROVIDER` explicitly selects Bedrock or Gemini for both visual analysis and extraction. Gemini requires a configured key and owner consent recorded for the job. There is no automatic provider switching. Live Bedrock access remains blocked by ValidationException: Operation not allowed; Gemini account access is unverified.

## CookGraph processing and query boundaries

The authoritative implementation is `app.processing.graph` in `builder.py`, `contracts.py`, `queries.py`, and `__init__.py`. `build_cookgraph(extraction: ExtractionOutcome) -> ProceduralCookGraph` builds the versioned `CookGraphDocument` from the existing extraction claims and evidence. The document stores typed claim/evidence nodes, typed relation edges, stable IDs, source/job identity, aligned events, unresolved candidates, processing failures, and structural diagnostics. It does not define a parallel `CookGraph` made of separate ingredient/action Pydantic types. The removed `app.processing.graph.cookgraph` module must not be recreated.

`ProceduralCookGraph` exposes deterministic JSON and NetworkX round-trips plus bounded queries for prerequisites, candidate next actions, declared state transitions, ingredient states, checkpoints, conditions, parallel relationships, and evidence. Candidate actions are evaluated only against caller-supplied completed actions, satisfied conditions, current ingredient states, and active action IDs. Missing confirmations remain unsatisfied. CookSync owns session progress and must enforce checkpoint confirmation before recording a transition. TacitVerify separately consumes the graph and returns `TacitVerifyResult`; graph construction alone does not establish validity or publication readiness.

The established imports are `from app.processing.graph import build_cookgraph, CookGraphDocument, ProceduralCookGraph` and `from app.processing.graph.contracts import ...` for typed contracts. Production clarification and publication modules import this same builder. JSON serialization preserves the document schema version, provenance, uncertainty, and evidence references. The current implementation and tests from PKS commit `59491a5` are authoritative over the superseded Vineet graph from `328a7b2`.


## 16R integration decision and pending work

The preserved integration commit `0b33748` connected the PKS application stack to Vineet history. Current production modules use its authenticated API, frontend, persistence, Translator and manual CookSync contracts, with compatible Vineet evidence grounding, bounded retrieval, checkpoint and revision checks, durable artifacts and regression coverage retained in the selected modules. The selected CookGraph implementation is the package established in `59491a5`; the superseded implementation from `328a7b2` is absent from the production source tree. A Windows sampling-cache write uses short content-derived names, unique temporary files and non-fatal cache-write failures.

The existing `VisionService` and `ExtractionService` explicitly select Bedrock (default) or Gemini through `AI_PROVIDER`. They keep the same evidence contracts, require consent for Gemini processing of private media, and never switch providers automatically. Live Bedrock access remains blocked by `ValidationException: Operation not allowed`; Gemini account access remains unverified.

Prompt 17R extends the existing CameraObservation contract, session UI and VisionService without changing the CookGraph, extraction or persistence architecture. Prompt 18R adds read-only, deterministic checkpoint assessments and cautious prerequisite warnings over recorded camera events. Assessments are serialized in the existing session view and are recomputed from append-only history. They do not mutate the manual tracker. The route continues to mark camera findings uncertain, and manual confirmation remains the only way to advance progress. Reference guidance seeks the existing player using authorized timestamp-linked recipe evidence. Direct comparison of the current frame with original reference imagery remains pending. Prompt 19R extends the reference player and Translator. Prompt 20R uses bounded CookGraph queries and authorized evidence for GraphRAG. Prompt 21R extends durable cooking-session history for summaries and separately consented Relay proposals. Prompt 22R covers deployment and evaluation. See PRODUCT_FLOW.md for the complete staged plan.


## Recipe question answering

The question route reuses `RecipeAccess.published`, the stored validated CookGraph revision, `ProceduralCookGraph.evidence_for`, existing owner-scoped `CookingSessions`, and `Tracker.replay`. It never rebuilds a graph or calls a model provider. Retrieval is bounded to eight candidate claims and eight source references. The graph's support edges are checked and citations are projected through the existing private response sanitizer.

Intent interpretation supports deterministic English, Hindi and Hinglish cues for quantities, steps, next actions, states/checkpoints, source lookup, ingredients and session progress. Evidence is sufficient only when a certain published claim has an authorized graph-supported source. Inferred, unresolved, unobservable, unsupported or ambiguous details abstain or request clarification. Absence of a claim is not evidence that an ingredient or step was absent. Session progress uses read-only replay of manual confirmations and corrections, which excludes camera-only events.

The frontend contract is `POST /api/recipes/{recipe_id}/ask` and the shared `RecipeQuestion` component. It displays source attribution and routes timestamp clicks into the existing video seek callback. Quantity answers use published source wording. CookSync scaling remains served by the existing translation endpoint and is not recalculated by question answering.

## Contextual GraphRAG refinement

Recipe questions remain on the canonical ProceduralCookGraph and /recipes/{recipe_id}/ask path. Unicode NFKC normalization retains Devanagari characters and marks, and a bounded alias map supports selected English, Hindi, and Hinglish ingredient names. Compound modifiers are checked to avoid resolving a request for a specific ingredient form to a generic ingredient claim. Intent handlers query existing graph relationships for quantities, ingredient use, action dependencies, checkpoints, and source evidence.

The question route and CookSync route share published-context loading. It verifies the exact published revision, passed validation, and graph identity. Session access also binds owner, recipe, publication, revision, and graph. Related-claim context is a single graph-validated claim reference on the request and is not persisted.

Quantities flow through the existing Translator and owner-confirmed utensil calibration records. Scaling happens once in Translator output. Contextual answer composition does not rescale durations, temperatures, or qualitative descriptions. User-confirmed progress events are attributed separately from source citations. Camera observations remain suggestions and never count as progress confirmation.

Composition is deterministic. Model synthesis is disabled, and recipe questions make no external inference calls. This preserves privacy and avoids paid inference while leaving a future opt-in integration point outside the current implementation.
