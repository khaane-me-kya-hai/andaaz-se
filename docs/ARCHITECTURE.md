# Finalized architecture

This document follows the locked backend flow in `context.txt` and `architecture.png`. The five-view product journey and future CookGraph/CookSync requirements are locked in [PRODUCT_FLOW.md](PRODUCT_FLOW.md). The implementation is incremental and does not remove or replace planned components.

## End-to-end flow

1. React/Next.js presents upload and interactive recipe experiences.
2. Authenticated FastAPI issues a private S3 presigned upload policy, verifies the exact owner-scoped upload, and seals the original with an S3 conditional copy. Confirmation registers the source and queues an owner-scoped job. [HTTP contract](API.md)
3. An explicit start claims the job in DynamoDB and schedules FastAPI background processing. The evidence orchestrator resolves the stored source and runs local FFmpeg preprocessing. [Implementation status](IMPLEMENTATION_STATUS.md#prompt-11-evidence-job)
4. The resulting audio is transcribed in Amazon Transcribe. In parallel, the local adaptive sampler selects a sparse set of images and Bedrock vision analyzes those selected images in bounded batches.
5. RecipeAlign aligns timestamped speech and visual/gesture events. Evidence sufficiency checks identify gaps and adaptive retrieval is limited to at most two additional evidence retrieval **attempts**. An attempt may retrieve one or more frames as selected by the retrieval component. The limit counts attempts, not total frames.
6. The background workflow hands the stored evidence result to the Strands extraction agent, which produces an evidence-linked draft. CookGraph construction uses NetworkX to represent ingredient state changes, action ordering, conditional and parallel steps, and evidence edges in an unvalidated graph.
7. TacitVerify checks evidence, measurements, procedure, and checkpoints and opens a pending expert handoff. The clarification service records answers and explicit review, applies approved corrections to a new draft revision, and reruns TacitVerify.
8. DynamoDB records job, draft, revision, clarification, and private publication metadata. S3 stores the original media, evidence, and large revision artifacts. The private publication service verifies exact-revision validation and explicit approval. [Persistence contract](PERSISTENCE.md)

## Component responsibilities and status

| Component | Responsibility | Status |
|---|---|---|
| Next.js frontend | Five product views, including private capture and the interactive player in CookSync | Private cookbook, Recipe Studio, Recipe Overview with Andaaz Translator, and manual CookSync |
| FastAPI | Authenticated upload, job execution, family cookbook, review, publication and private playback | Implemented with server-managed bearer identities, owner and per-recipe reviewer access, and local AWS fakes. [API](API.md) |
| Shared Pydantic schemas | IDs, timestamps, provenance, recipe graph, jobs | Implemented |
| S3 storage | Private media and immutable structured artifacts | Implemented with AWS fakes, including digest verification on artifact reads. |
| FFmpeg/FFprobe | Metadata, synchronized 16 kHz mono PCM WAV, requested frames and near-EOF last-frame fallback | Implemented; synthetic integration test requires local binaries |
| Amazon Transcribe | Batch job, Hindi/Indian English/single- and multi-language ID, cached JSON, raw word events and deterministic speech segments | Implemented, mocked tests only |
| Adaptive sampler | Sparse, locally scored frame selection and targeted timestamp-window sampling | Implemented, deterministic local tests including FFmpeg synthetic video; no AWS calls |
| Bedrock vision | Converse analysis of selected images as evidence-backed timestamped visual events, optional private S3 evidence/result persistence | Implemented; mocked tests only, live AWS unverified |
| RecipeAlign | Deterministic multimodal alignment and evidence sufficiency recommendations | Implemented |
| Adaptive evidence retrieval | Bounded targeted sampling, vision analysis, reassessment and clarification handoff | Implemented; mocked Bedrock tests only |
| Strands extraction | Evidence-grounded draft generation through the Bedrock provider | Implemented with fakes. Drafts feed CookGraph construction and deterministic TacitVerify checks. [Extraction contract](IMPLEMENTATION_STATUS.md#prompt-12-extraction-draft) |
| CookGraph | Checkpoints, ingredient state transitions, preconditions, permitted, conditional and parallel transitions, timestamped evidence, and uncertainty for online tracking and graph queries | NetworkX draft builder, queries, structural issues, and v1 JSON implemented. [CookGraph contract](IMPLEMENTATION_STATUS.md#prompt-13-procedural-graph) |
| TacitVerify | Deterministic findings and pending expert questions | Implemented for CookGraph drafts. [Validation contract](IMPLEMENTATION_STATUS.md#prompt-14-deterministic-validation) |
| Human clarification | Revision-bound answers, explicit review, provenance, and revalidation | FastAPI connects the existing service to owner-scoped repositories and authorized expert/reviewer access. [Clarification contract](IMPLEMENTATION_STATUS.md#prompt-15-expert-clarification-and-revalidation) |
| DynamoDB | Owner-scoped job, recipe revision, lifecycle, and publication metadata | Implemented with AWS fakes. [Table and access patterns](PERSISTENCE.md#dynamodb-key-layout) |
| Orchestrator | Job stages from stored original through the evidence handoff | Implemented with AWS fakes. FastAPI claims jobs and persists checkpoints and outcomes through the job repository. |

## Future product integration

The product views build on the validated recipe graph, DynamoDB metadata, and private S3 evidence. Recipe Studio uses the recording pipeline; CookSync consumes a validated recipe version and selectively observes a separate live session. Bounded Bedrock inference provides checkpoint observations, while deterministic tracking evaluates permitted transitions and applies user confirmations or corrections. Tracking drives adaptive playback from the original timestamped video and voice. GraphRAG retrieves authorized graph evidence and expert answers. Recipe Relay feeds proposed changes back through expert approval and TacitVerify before a new version is published. See [the product flow](PRODUCT_FLOW.md) for user-facing behavior and the consent boundaries.

Manual CookSync pins an immutable publication receipt and the cook's selected calibration. A conditional write in the cook's existing DynamoDB partition appends each versioned observation. The tracker replays history against CookGraph prerequisites, condition gates, state transitions, and checkpoints. Individual runs distinguish repeated actions, and multiple available actions can remain active. A correction retracts its target and reevaluates dependent events. The browser selects and replays original reference evidence using the pinned recipe revision. The typed camera observation carries separate provenance for the future live path. [CookSync API](API.md#cooksync-manual-sessions)

## Shared data contracts

`backend/app/schemas/` defines `ContractId`, `MediaSeconds` (seconds), bounded `Confidence`, `SpeechEvent`, `VisualEvent`, `AlignedEvent`, `EvidenceReference`, retrieval and sufficiency results, ingredient/action/graph contracts, validation issues, clarification contracts, validated recipes, and processing job status. Transcription creates `SpeechEvent` instances and `EvidenceReference` instances with original text, word timestamps, confidence when supplied by AWS, detected/source language, audio URI, and source video ID. No measurement is inferred by the speech module.

## Module dependencies

```text
FastAPI ──> bearer identity + owner/reviewer authorization
        ├──> verified S3 upload + owner-scoped job claim
        ├──> background orchestration → extraction → clarification/validation → private draft
        └──> recipe reads + expert review + explicit private publication + private media signing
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
processing.orchestration ──> storage.S3Storage + media + transcription + sampling + vision + alignment + evidence
agents.extraction ──> orchestration.ProcessingOutcome + Strands Agent + BedrockModel
                  └──> local claim grounding and unvalidated extraction draft
processing.graph ──> ExtractionOutcome + NetworkX MultiDiGraph
                 └──> procedural draft, structural issues, queries, and v1 JSON
processing.verification ──> ProceduralCookGraph + extraction grounding helpers
                        └──> deterministic validation result and pending clarification requests
processing.clarification ──> extraction snapshot + pending requests + authorized expert review
                         └──> revised CookGraph + full TacitVerify revalidation
storage jobs/drafts ──> owner-scoped DynamoDB metadata + private S3 artifacts
storage publication ──> committed revision + exact TacitVerify result + explicit approval
                    └──> private cookbook metadata and immutable publication receipt
```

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

`processing.alignment` consumes `TranscriptionResult` and `VisionAnalysisResult`, or direct shared event lists. Segmented speech drives alignment and word events add original provenance. A chronological forward window compares intervals within a two-second default tolerance. Semantic terms gate matches. Connected speech/vision pairs form one-to-many and many-to-one `AlignedEvent` components. Unmatched events remain separate. Rejected pairs distinguish unknown terms from contradictions. Different nearby actions with no shared action term are unknown, not automatically contradictory, and cannot merge through a shared ingredient alone. The module produces deterministic sufficiency assessments and retrieval recommendations without performing retrieval. CookGraph consumes the downstream extraction draft, and TacitVerify checks the graph separately.

The score is `(0.35 × temporal + 0.45 × semantic + 0.20 × evidence quality) × (0.6 + 0.4 × minimum source confidence)`, with missing source confidence treated as a neutral 0.5. A match requires compatible semantics, semantic score at least 0.25 and final score at least 0.48. These scores rank deterministic evidence matches and are not calibrated probabilities. Bedrock live access is still blocked by `ValidationException: Operation not allowed`, so RecipeAlign integration uses synthetic contracts.

## Adaptive evidence retrieval

`processing.evidence.run_adaptive_retrieval()` takes an existing transcription, sampling result, vision result, source-video duration and optionally an existing alignment. It selects only visual evidence gaps from RecipeAlign. Overlapping windows are merged, ordered by priority, and clamped to `[0, duration]`. Each attempt calls `sample_timestamp_window()` at a finer interval and excludes earlier frame IDs and decoded timestamps. New frames pass to `VisionService.analyze_evidence_window()`. New visual events and observations are merged by stable IDs, then RecipeAlign is reassessed with original word evidence. Unchanged aligned IDs remain stable; changed groups have explicit lineage links. Attempt records and shared sufficiency retrieval results retain timestamps and provenance. Outstanding insufficiencies become clarification candidates for a future expert workflow. Missing speech alone and unsupported visual quantities never trigger image retrieval.

The whole loop has at most two additional attempts. Default cumulative budgets, including initial analysis, are 30 frames and 10 inference requests, with at most eight frames in an attempt and a 0.5-second initial targeted interval. The second attempt uses half that interval. Before a VisionService call, the loop reserves one request per batch for every configured retry, so even a failed call cannot exceed the request cap. Successful calls debit their reported actual request count; a blocked call retains the full conservative reservation because the service does not report partial usage on errors. The loop does not make AWS calls directly and cannot silently replace a blocked Bedrock response. `VisionAccessBlockedError` ends retrieval with partial evidence and clarification candidates. This is processing-module behavior, not a public API or orchestration workflow. The live blocker remains `ValidationException: Operation not allowed`.
