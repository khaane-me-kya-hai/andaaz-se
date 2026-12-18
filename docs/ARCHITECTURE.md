# Finalized architecture

This document follows the locked backend flow in `context.txt` and `architecture.png`. The five-view product journey and future CookGraph/CookSync requirements are locked in [PRODUCT_FLOW.md](PRODUCT_FLOW.md). The implementation is incremental and does not remove or replace planned components.

## End-to-end flow

1. React/Next.js presents upload and interactive recipe experiences.
2. FastAPI issues a private S3 presigned upload policy for a source video.
3. `app.processing.orchestration.ProcessingOrchestrator` validates and downloads the private original and runs local FFmpeg preprocessing. The current service is synchronous and uses an injectable repository. The default in-memory repository supports deterministic tests only and is not durable.
4. The resulting audio is transcribed in Amazon Transcribe. In parallel, the local adaptive sampler selects a sparse set of images and Bedrock vision analyzes those selected images in bounded batches.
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
| Bedrock vision | Converse analysis of selected images as evidence-backed timestamped visual events, optional private S3 evidence/result persistence | Implemented; mocked tests only, live AWS unverified |
| RecipeAlign | Deterministic multimodal alignment and evidence sufficiency recommendations | Implemented |
| Adaptive evidence retrieval | Bounded targeted sampling, vision analysis, reassessment and clarification handoff | Implemented; mocked Bedrock tests only |
| Strands extraction | Evidence-grounded draft recipe and CookSync checkpoint extraction | Implemented with mocked Bedrock tests; live access unverified |
| CookGraph | Deterministic graph construction and validation, ingredient state transitions, preconditions, permitted, conditional and parallel transitions, timestamped evidence, uncertainty, bounded retrieval queries, and transition assessment | Implemented locally with deterministic tests. Online CookSync session state persistence and UI integration pending |
| TacitVerify | Evidence integrity, quantities, conservative contradiction checks, CookGraph consistency, knowledge-gap and CookSync-readiness assessment | Implemented deterministic local module; validated recipe publication remains pending |
| Human clarification | Evidence-linked questions, trusted expert response history, typed proposals, reviewer approval/rejection, immutable draft revisions, graph rebuild and TacitVerify revalidation | Local deterministic workflow implemented; authenticated API integration pending |
| DynamoDB | Owner-scoped processing metadata, optimistic checkpoints, recipe heads, revision pointers, clarification workflow pointers, approval and private publication metadata | Implemented through lazy injectable single-table repositories; tested with fake clients, live AWS unverified |
| S3 persistence | Immutable content-addressed processing snapshots, local evidence files, clarification ledgers, and recipe revision artifacts | Implemented using existing private bucket; checksums/size verified; live AWS unverified |
| Publication boundary | Exact-revision owner approval, revalidated graph/validation binding, private publication receipt | Implemented as a Python service; authenticated routes and sharing consent remain pending |
| Orchestrator | Source validation/download, preprocessing, parallel transcription and sampling, visual analysis, alignment, bounded retrieval, draft extraction, graph build, TacitVerify, clarification pause/resume, status/progress and retry | Injectable synchronous service; default repository remains in-memory, durable owner-bound DynamoDB/S3 adapter available; authenticated HTTP integration pending |

## Future product integration

The product views build on the validated recipe graph, DynamoDB metadata, and private S3 evidence. Recipe Studio uses the recording pipeline; CookSync consumes a validated recipe version and selectively observes a separate live session. Bounded Bedrock inference provides checkpoint observations, while deterministic tracking evaluates permitted transitions and applies user confirmations or corrections. Tracking drives adaptive playback from the original timestamped video and voice. GraphRAG retrieves authorized graph evidence and expert answers. Recipe Relay feeds proposed changes back through expert approval and TacitVerify before a new version is published. See [the product flow](PRODUCT_FLOW.md) for user-facing behavior and the consent boundaries.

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
                   ├──> Boto3 Bedrock Runtime Converse (lazy client)
                   ├──> schemas.VisualEvent / EvidenceReference
                   └──> optional storage.S3Storage evidence/results
processing.evidence ──> alignment recommendations + targeted sampling + VisionService
                    └──> alignment reassessment and clarification candidates
app.agents.extraction ──> transcription + vision + alignment + optional evidence outcome
                      ├──> one Strands Agent / BedrockModel (lazy)
                      └──> schemas.Ingredient / CookingAction + draft checkpoint contracts
future orchestrator ──> media + transcription + sampling + vision + alignment + evidence + agents + graph + verification
processing.orchestration ──> private S3 download + media preprocessing
                         ├──> parallel transcription + OpenCV/FFmpeg sampling
                         ├──> VisionService + RecipeAlign + bounded adaptive retrieval
                         ├──> Strands draft extraction + CookGraph + TacitVerify
                         └──> local clarification pause/resume + revision revalidation
storage.processing ──> ProcessingRepository + OwnerStorage
                    ├──> bounded DynamoDB job metadata + conditional checkpoint transactions
                    └──> immutable S3 snapshots + verified workspace artifact restoration
storage.recipes ──> immutable clarification ledger + revision artifacts + current revision pointer
storage.publication ──> exact-revision owner approval + private publication receipt
```

`ProcessingJob` carries status, current stage, monotonic timestamps, per-attempt progress, bounded retry metadata, separate recipe validation status, and timestamped stage history. Job `completed` means TacitVerify returned `validated` and the draft is ready for owner review. It does not publish or share the recipe. Essential validation issues transition to `awaiting_clarification`. Approved corrections resume from the stored draft and rebuild CookGraph/TacitVerify without repeating transcription, vision, retrieval, or extraction. Results retain source identity and every completed intermediate contract, usage counters, and failures.

The worker bounds concurrent jobs and creates a temporary workspace for downloaded video, extracted WAV, and generated frames. The workspace is removed when the processing call returns. Serializable artifact paths can refer to that removed workspace. Prompt 15 persistence must store required media/evidence artifacts separately before using those paths across processes. The in-memory repository is thread-safe and owner-scoped but loses data on process exit. Its interface is the persistence seam for the future DynamoDB/S3 repository.

Bedrock access errors, including `ValidationException: Operation not allowed`, stop the job with `failed` status while preserving earlier successful results. The orchestrator never substitutes mock results in normal operation. Module-level caches and request budgets are reused, and retries are explicit, limited, and resume from saved result contracts. A single active `VisionService` instance is reused through initial and targeted evidence analysis in one run.

The durable implementation reuses the owner-partition, conditional transaction, and content-addressed artifact patterns inspected in the `pks` branch, adapted to this branch's `ProcessingRun`, `ClarificationSession`, `RecipeRevision`, and current S3 client. `DynamoProcessingRepository` is constructed with a single owner's `OwnerStorage`. Its jobs are idempotent by owner/source/configuration and each save advances a conditional repository version. Large serialized contracts and stage history are in S3, while DynamoDB stores small job and S3-reference metadata. Local paths are replaced with stable same-bucket URIs in persisted snapshots and restored with verified checksums before resumed local stages use them. `DynamoRecipeRepository` writes versioned clarification ledgers and immutable recipe artifacts before atomically moving the current revision pointer. `RecipePublicationService` independently requires owner approval for the exact current draft/graph/validation digest, rechecks deterministic validation, and stores only a private publication record. There are no new HTTP routes. See [PERSISTENCE.md](PERSISTENCE.md) for the exact key layout, setup, IAM, smoke workflow, and recovery behavior.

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

`processing.alignment` consumes `TranscriptionResult` and `VisionAnalysisResult`, or direct shared event lists. Segmented speech drives alignment and word events add original provenance. A chronological forward window compares intervals within a two-second default tolerance. Semantic terms gate matches. Connected speech/vision pairs form one-to-many and many-to-one `AlignedEvent` components. Unmatched events remain separate. Rejected pairs distinguish unknown terms from contradictions. Different nearby actions with no shared action term are unknown, not automatically contradictory, and cannot merge through a shared ingredient alone. The module produces deterministic sufficiency assessments and retrieval recommendations without performing retrieval. CookGraph and TacitVerify remain separate future components.

The score is `(0.35 × temporal + 0.45 × semantic + 0.20 × evidence quality) × (0.6 + 0.4 × minimum source confidence)`, with missing source confidence treated as a neutral 0.5. A match requires compatible semantics, semantic score at least 0.25 and final score at least 0.48. These scores rank deterministic evidence matches and are not calibrated probabilities. Bedrock live access is still blocked by `ValidationException: Operation not allowed`, so RecipeAlign integration uses synthetic contracts.

## Adaptive evidence retrieval

`processing.evidence.run_adaptive_retrieval()` takes an existing transcription, sampling result, vision result, source-video duration and optionally an existing alignment. It selects only visual evidence gaps from RecipeAlign. Overlapping windows are merged, ordered by priority, and clamped to `[0, duration]`. Each attempt calls `sample_timestamp_window()` at a finer interval and excludes earlier frame IDs and decoded timestamps. New frames pass to `VisionService.analyze_evidence_window()`. New visual events and observations are merged by stable IDs, then RecipeAlign is reassessed with original word evidence. Unchanged aligned IDs remain stable; changed groups have explicit lineage links. Attempt records and shared sufficiency retrieval results retain timestamps and provenance. Outstanding insufficiencies become clarification candidates for a future expert workflow. Missing speech alone and unsupported visual quantities never trigger image retrieval.

The whole loop has at most two additional attempts. Default cumulative budgets, including initial analysis, are 30 frames and 10 inference requests, with at most eight frames in an attempt and a 0.5-second initial targeted interval. The second attempt uses half that interval. Before a VisionService call, the loop reserves one request per batch for every configured retry, so even a failed call cannot exceed the request cap. Successful calls debit their reported actual request count; a blocked call retains the full conservative reservation because the service does not report partial usage on errors. The loop does not make AWS calls directly and cannot silently replace a blocked Bedrock response. `VisionAccessBlockedError` ends retrieval with partial evidence and clarification candidates. This is processing-module behavior, not a public API or orchestration workflow. The live blocker remains `ValidationException: Operation not allowed`.

## Configurable vision and extraction model provider

`AI_PROVIDER` selects `bedrock` (default) or `gemini` for both VisionService and the existing Strands ExtractionService. The shared `app.processing.model_providers` module exposes `provider_identity()`, `create_strands_model()`, and `inference_slot()`. It does not provide automatic fallback. Bedrock retains its independent region, model, standard AWS credential/profile and optional cross-account role behavior. Gemini uses the official Google GenAI SDK for vision and the official Strands `GeminiModel` integration for extraction, configured by `GEMINI_API_KEY` and `GEMINI_MODEL`. The same VisionAnalysisResult, VisualEvent, ModelDraft, and ExtractionOutcome contracts are retained with additive provider/model provenance.

Gemini requires explicit per-job external-processing consent persisted in the job contract and rechecked by the worker. Vision checks consent before cache access. Both stages share a bounded per-process concurrency semaphore, existing request/frame/token limits, model-specific caches, and bounded retries. Quota exhaustion stops without provider/model fallback. Provider/model identity participates in provenance and cache keys. CI mocks external calls. See [AI_PROVIDERS.md](AI_PROVIDERS.md) for Google's current free-tier listing and sensitive-data warnings. A listing is not proof of account eligibility.

## Strands draft extraction

The selected production interface is app.agents.extraction.ExtractionService.extract(outcome: ProcessingOutcome) -> ExtractionOutcome. It consumes transcript, vision, alignment and optional bounded retrieval already collected by the orchestrator. It creates draft claims grounded in supplied evidence IDs, preserves original quotes and uncertainty, and validates those references locally. It makes no additional vision requests and does not publish recipes.

The service uses one bounded Strands Agent with no external tools. Its model_provider injection accepts a Strands Model and allows a future explicit provider adapter. Bedrock remains the default and is configured independently by region, model, profile or approved role. VisionService accepts an injected Bedrock client. These are testable injection seams. Provider selection and an OpenRouter adapter are deferred to a separate task. The system does not automatically switch providers. Live Bedrock access remains blocked by ValidationException: Operation not allowed.

## CookGraph processing and query boundaries

`backend/app/processing/graph/cookgraph.py` converts the existing Strands `DraftRecipe` into a stable `CookGraph` without changing extraction claim models. Existing `Ingredient`, `CookingAction`, `CookSyncCheckpoint`, and `EvidenceReference` values are retained, including quantity qualification, evidence IDs and source timestamps. Each build sorts stable IDs and returns diagnostics rather than mutating the draft. Extraction drafts with an action/state ingredient association mismatch receive a warning while the structural references remain intact.

Action dependencies form the directed execution graph and are checked for cycles. Ingredient state nodes are linked to their owning ingredient and to actions that expect or produce the state. An action expecting a non-initial state remains blocked until a producer action is completed or the recipe declares that state as current. Conditions are explicit conditional edges and remain unknown until a caller provides a matching satisfied condition. Checkpoints carry observability, required user confirmation, expected states, permitted next-action IDs, evidence, provenance, and confidence in node metadata. Every permitted action waits for an explicit checkpoint signal. Observable checkpoints accept a deterministic observation or user confirmation. Unobservable or explicitly user-confirmation checkpoints require user confirmation. Missing preconditions are never treated as satisfied by absence.

Parallel actions share a stable group identifier and are represented by paired typed edges. Direct dependencies inside a parallel group are diagnosed. Deterministic execution layers and bounded contextual graph/evidence queries support future CookSync state evaluation and GraphRAG retrieval. They do not persist session state, invoke a model, authorize evidence, or produce answers. Future callers must use only a validated recipe version and separately enforce user/session access control.

`CookGraph` schema fields added for provenance, metadata, checkpoint kind, and relation types are additive with defaults. JSON round-trips sort nodes and edges and preserve checkpoint metadata, source video ID, draft recipe ID, and schema version. The existing extraction output remains a draft and must still pass TacitVerify and human clarification before publication.


## 16R integration decision and pending work

The production application starts from the latest PKS branch, whose parent is the current main tip. Its existing API, frontend, persistence and manual CookSync contracts are used as one coherent stack. The branch-specific Vineet implementations of extraction, graph, verification, clarification, orchestration and repositories overlap these modules and are not loaded as parallel production paths. Compatible behavior is retained through the selected evidence-grounding, bounded retrieval, checkpoint and revision checks, durable artifacts and regression tests. A Windows sampling cache write was hardened to use short content-derived names, unique temporary files and non-fatal cache-write failures.

The inference seams remain injectable so a separately authorized provider can be added in a later task. Bedrock and Strands remain architecture components. No automatic provider switching or external handling of private recordings is part of this integration. Live Bedrock access is still blocked by ValidationException: Operation not allowed.

The next implementation prompts reuse existing contracts. 17R extends CameraObservation and the CookSync session UI. 18R extends Tracker and append-only session events. 19R extends the reference player and Translator. 20R uses bounded CookGraph queries and authorized evidence for GraphRAG. 21R extends durable cooking-session history for summaries and separately consented Relay proposals. 22R covers deployment and evaluation. See PRODUCT_FLOW.md for the complete staged plan.
