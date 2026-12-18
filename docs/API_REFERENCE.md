# API and module reference

## HTTP endpoints

### `GET /api/health`

No request body. Returns `200` with:

```json
{"status":"ok"}
```

### `POST /api/videos/upload-url`

Request:

```json
{
  "filename": "cooking.mp4",
  "content_type": "video/mp4",
  "file_size_bytes": 123456,
  "sha256": "optional 64-character hexadecimal digest"
}
```

`sha256` is optional. The response contains a `source_video_id`, unique private `object_key`, `url`, required multipart `fields`, and `expires_in_seconds`. Submit every returned field and a form file field named `file` to the returned URL. The S3 POST policy enforces the configured maximum.

### `POST /api/media/download-url`

Request:

```json
{"object_key":"videos/source-id/unique/original.mp4","filename":"cooking.mp4"}
```

`filename` is optional. Only `videos/` originals and `evidence/` frames are allowed. Returns the object key, signed GET `url`, and expiry.

Common responses are `413` for an upload over the configured size, `422` for invalid media/key/prefix input, `404` for missing objects, `503` when bucket configuration is absent or a non-development environment disables media URLs, `403` for non-loopback clients, `429` for more than 30 media URL requests per minute per loopback address/process, and `502` for storage/AWS errors. The media routes do not yet implement user authentication or object ownership. They fail closed outside local development and must not be exposed publicly until that work is done. Transcribe validates actual WAV format/duration and `transcribe_video()` runs FFprobe before any AWS upload/job.

## Python public interfaces

### `app.processing.transcription`

```python
transcribe_audio(
    audio_path: str | Path,
    source_video_id: ContractId,
    *,
    language: Literal["auto", "auto-multi", "hi-IN", "en-IN"] = "auto",
    storage: S3Storage | None = None,
    transcribe_client: Any | None = None,
    config: Settings | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    max_audio_duration_seconds: float | None = None,
) -> TranscriptionResult

transcribe_video(
    video_path: str | Path,
    source_video_id: ContractId,
    output_dir: str | Path,
    *,
    language: Literal["auto", "auto-multi", "hi-IN", "en-IN"] = "auto",
    storage: S3Storage | None = None,
    transcribe_client: Any | None = None,
    config: Settings | None = None,
    timeout_seconds: float | None = None,
    poll_interval_seconds: float | None = None,
    max_audio_duration_seconds: float | None = None,
) -> TranscriptionResult
```

`transcribe_audio` accepts an FFmpeg-extracted 16 kHz mono 16-bit PCM WAV between 0.5 seconds and the configured maximum. `transcribe_video` calls the existing `app.processing.media.extract_audio()` helper first, which probes and decodes the actual local media. Both enforce `AWS_TRANSCRIBE_MAX_AUDIO_DURATION_SECONDS` (default 300 seconds) before S3 or Transcribe calls. An explicit `max_audio_duration_seconds` may lower that cap, never raise it. Both derive cache/job keys from audio hash, language mode/options and region, check cached result/audio before upload, and reuse deterministic jobs after name conflicts.

The result contains `word_events` with the original word-level timestamps/confidence/language and `speech_events` segmented at sentence-ending punctuation or pauses greater than one second. Segments retain the original word evidence references and keep confidence unset because segment-level confidence is not an AWS output. Fixed `hi-IN` and `en-IN`, `auto` single-language identification and optional `auto-multi` multilingual identification are supported. AWS-provided language labels are preserved when available. Unknown language remains `null`, and no event is created for missing words.

`TranscriptionService` exposes the same `.transcribe_audio(...)` operation and permits injected storage, Transcribe client, settings, timeout, polling interval, sleep function, and monotonic clock for deterministic tests.

Errors include `AudioInputError`, `AudioDurationLimitError`, `TranscriptionJobFailedError`, `TranscriptionTimeoutError`, `TranscriptionResultError`, and base `TranscriptionError`. Invalid PCM format, sample rate, channels, missing audio, excessive duration, AWS failures, and existing failed jobs fail before new job submission where applicable. AWS service errors are wrapped with operation and AWS error code. Persistent throttling is surfaced rather than retried indefinitely.

### Operator smoke utility

`python scripts/transcribe_smoke.py --video-path <absolute-path>` or `--s3-key <videos/...>` runs the helper. Default behavior is local dry-run and writes `.cache/transcription-smoke-report.json`. `--allow-aws` opts into S3 calls. Paid jobs require both `--allow-aws --allow-paid-transcription` and are capped at 60 seconds. See [TESTING.md](TESTING.md) for exact PowerShell examples and report statuses.

### `app.processing.sampling`

```python
sample_video(
    video_path: str | Path,
    source_video_id: ContractId,
    output_dir: str | Path,
    *,
    config: SamplingConfig | None = None,
    ffmpeg_bin: str | Path | None = None,
    ffprobe_bin: str | Path | None = None,
    timeout_seconds: float = 120,
    cache_dir: str | Path | None = None,
) -> SamplingResult

sample_timestamp_window(
    video_path: str | Path,
    source_video_id: ContractId,
    output_dir: str | Path,
    start_seconds: float,
    end_seconds: float,
    *,
    interval_seconds: float = 0.5,
    frame_budget: int = 8,
    exclude_frame_ids: Sequence[str] = (),
    exclude_timestamps_seconds: Sequence[float] = (),
    config: SamplingConfig | None = None,
    ffmpeg_bin: str | Path | None = None,
    ffprobe_bin: str | Path | None = None,
    timeout_seconds: float = 120,
    cache_dir: str | Path | None = None,
) -> SamplingResult
```

`SamplingConfig` defaults to a 2-second candidate interval, 30 selected frames, at most 1,800 analyzed candidates, 160×90 scoring resolution, a 25% temporal-anchor target, and 1280×720 maximum output dimensions. `frame_budget` is a hard maximum, not a required output count. For a targeted call, `interval_seconds` and `frame_budget` initialize the config unless an explicit `config` is supplied. Window timestamps are seconds and must be finite, nonnegative, and ordered. Excluded frame IDs or timestamps are removed before selection.

`SamplingResult` has `source_video_id`, `frames`, and `statistics`. Each `SampledFrame` records requested and actual seconds, frame path, stable `frame_id`, 0–1 low-level importance score, and a selection reason (`beginning`, `ending`, `temporal_coverage`, `scene_transition`, `visual_change`, or `importance`). `.to_evidence_reference()` creates the shared visual evidence pointer at the actual timestamp. Statistics include duration, requested/effective interval, candidate/selected/baseline counts, potential scene changes, near-duplicate suppressions, mean selected importance, cache status, and analysis-window bounds.

`SamplingError` reports unreadable/corrupt media, OpenCV decode failures, and FFmpeg extraction failures. Invalid sampler configuration or window arguments raise `ValueError` or Pydantic validation errors. Low-level image differences, histograms, and optical flow do not identify cooking semantics. No Bedrock call is made. The cache is local JSON plus existing FFmpeg image artifacts and is keyed by content/configuration/window/exclusions/output location.

### Existing storage interfaces

`S3Storage.generate_presigned_video_post(...)`, `.generate_presigned_download_url(...)`, `.upload_file(...)`, `.download_file(...)`, `.head_object(...)`, and `.object_exists(...)` are documented with examples under the S3 media storage section in `README.md`. Transcription uses `.upload_file`, `.object_exists`, and `.download_file`.

All times in the shared event contracts are seconds. These functions do not infer ingredient quantities or other recipe content.

### `app.processing.vision`

```python
VisionService(
    *, bedrock_client: Any | None = None,
    storage: S3Storage | None = None,
    config: Settings | None = None,
    cache_dir: str | Path = ".cache/vision",
    max_frames: int | None = None,
    batch_size: int | None = None,
    max_output_tokens: int | None = None,
    max_requests: int | None = None,
    max_retries: int | None = None,
    timeout_seconds: float | None = None,
    sleep: Callable[[float], None] = time.sleep,
)

analyze_frame(frame: SampledFrame, *, persist_evidence: bool = False) -> VisionAnalysisResult
analyze_sampling_result(sampling: SamplingResult, *, persist_evidence: bool = False) -> VisionAnalysisResult
analyze_evidence_window(sampling: SamplingResult, *, persist_evidence: bool = False) -> VisionAnalysisResult
```

The service uses the lazy Bedrock Runtime `converse()` API with `modelId`, a system instruction, one user message containing timestamp/frame-ID text labels interleaved with image blocks, and `inferenceConfig` set to temperature zero and the configured `maxTokens`. The model response is expected as JSON text with an `observations` array. Each observation has `kind`, `description`, `certainty`, bounded `confidence`, exact `supporting_frame_ids`, and optional `gesture`. Local validation rejects unsupported IDs, extra fields such as model-authored timestamps, malformed JSON, and invalid confidence values. Actual times and evidence references always come from `SampledFrame`.

`VisionAnalysisResult` includes source video ID, validated `VisionObservation` values, shared `VisualEvent` values, analyzed frame count, this invocation's AWS request count, input/output token usage when returned, cache status/key, and the count of newly uploaded evidence objects. Local successful batches are cached before later calls. `persist_evidence=True` enables private S3 frame/result storage and S3 result-cache lookup. It requires `AWS_S3_BUCKET` and may perform S3 calls. Results are not streamed to the frontend API yet.

Errors are `VisionInputError`, `VisionResponseError`, `VisionRequestLimitError`, `VisionConfigurationError`, and base `VisionError`. Transient throttling/service failures receive only the configured bounded retries. Access denial fails immediately with an IAM/model-access hint. There is no model fallback. The model is instructed to omit quantities, temperatures, durations, and invisible ingredients. Gesture enums are emitted only for visible, confident support across distinct timestamps. `certainty="uncertain"` remains explicit in observations and is prefixed in the shared event description.

`python scripts/bedrock_vision_smoke.py --s3-key videos/... --video-id smoke-id --allow-aws --approve-paid-inference` checks the existing private original is at most the configured upload-size limit (100 MiB by default), downloads it and invokes at most five frames. It is paid and must only be run after explicit approval. The GitHub workflow is manual and uses a branch-scoped OIDC role. It has not been run for this implementation.
### Independent Bedrock configuration and authentication

Bedrock uses `AWS_BEDROCK_REGION` and `AWS_BEDROCK_MODEL_ID`, independently of `AWS_REGION`. Authentication can use `AWS_BEDROCK_PROFILE`, the standard Boto3 provider chain (including an attached or OIDC role), or an optional `AWS_BEDROCK_ROLE_ARN` assumed from that source identity. `AWS_BEDROCK_ROLE_EXTERNAL_ID` and `AWS_BEDROCK_ROLE_SESSION_NAME` configure cross-account STS access. STS credentials are temporary, held only by the in-memory Boto3 session, and never logged or written to disk. No access-key settings are defined. There is no automatic model fallback.

`VisionAccessBlockedError` identifies the specific Bedrock `ValidationException` message `Operation not allowed`. Automated tests mock this response. The current live AWS blocker is recorded as `ValidationException: Operation not allowed`, and no live call has been made during this continuation.
### `app.processing.alignment`

```python
align_events(source_video_id, speech_events, visual_events, *, word_events=(), observations=(), config=None) -> AlignmentResult
align_results(transcription: TranscriptionResult, vision: VisionAnalysisResult, *, config=None) -> AlignmentResult
assess_evidence_sufficiency(result, *, speech_events, visual_events, observations=(), config=None, additional_attempts_used=0) -> tuple[list[EvidenceSufficiencyResult], list[RetrievalRecommendation]]
reassess_after_evidence(result, *, speech_events, visual_events, word_events=(), observations=(), additional_attempts_used=1, config=None) -> AlignmentResult
interval_overlap(a_start, a_end, b_start, b_end) -> float
interval_distance(a_start, a_end, b_start, b_end) -> float
```

`AlignmentConfig` defaults to a two-second temporal tolerance, 0.35 temporal weight, 0.45 semantic weight, 0.20 evidence weight, 0.25 minimum semantic score, 0.48 final match threshold, and two-second retrieval window padding. Weights must total one. `AlignmentResult` contains aligned events, match explanations, rejected semantic pairs, unmatched IDs, sufficiency results and retrieval recommendations. Recommendations include target event ID, reason, missing type, window and priority. The assessor enforces the existing maximum of two additional attempts. It never retrieves evidence itself.

For example, narrated “Stir the onions” from 1–2 seconds and a sampled “A hand stirs onions” frame at 3 seconds align under the default tolerance. An overlapping spoon observation remains unmatched because temporal proximity alone does not establish semantic support. Original speech and frame references are retained.

### `app.processing.evidence`

```python
run_adaptive_retrieval(
    video_path: str | Path,
    output_dir: str | Path,
    duration_seconds: float,
    transcription: TranscriptionResult,
    initial_sampling: SamplingResult,
    initial_vision: VisionAnalysisResult,
    vision_service: VisionService,
    *,
    alignment: AlignmentResult | None = None,
    config: EvidenceRetrievalConfig | None = None,
    alignment_config: AlignmentConfig | None = None,
    sample_window: Callable[..., SamplingResult] = sample_timestamp_window,
) -> EvidenceRetrievalOutcome
```

`EvidenceRetrievalConfig` defaults to `max_attempts=2`, `total_frame_budget=30`, `total_inference_request_budget=10`, `frames_per_attempt=8`, `interval_seconds=0.5`, and `duplicate_tolerance_seconds=0.05`. Frame and inference limits include the initial results. Request allowance reserves all configured VisionService retries before each call. A failed Bedrock call conservatively consumes its reserved allowance. Use the same VisionService instance as the initial analysis when its per-video frame cap matters. The injected `sample_window` enables deterministic tests. Video duration must be positive and finite, and all input source video IDs must match.

`EvidenceRetrievalOutcome` contains the final `alignment` and aggregated `vision`, `attempts` with windows, actual frame times, frame/event IDs, request usage and any blocked-access error, `lineage` links between old and new aligned IDs, cumulative `frames_used` and `inference_requests_used`, unresolved IDs, `clarification_candidates` with reasons and evidence, and a status of `sufficient`, `attempt_limit`, `budget_exhausted`, `no_visual_recommendation`, or `bedrock_blocked`. `EvidenceSufficiencyResult.retrieval_results` records targeted attempt numbers and any newly supporting visual evidence. All contracts serialize through Pydantic JSON mode.

Only `missing_evidence_type="visual"` recommendations produce windows. Missing speech and unobservable claims are passed through as unresolved clarification candidates. The module does not expose an HTTP endpoint or create AWS clients. `VisionAccessBlockedError` is caught and reported with partial results; other media, validation, and service errors remain explicit exceptions. Never substitute mock results during production processing.

### `app.processing.extraction`

```python
StrandsExtractionService(
    *, config: Settings | None = None,
    limits: ExtractionConfig | None = None,
    model: strands.models.Model | None = None,
    cache_dir: str | Path = ".cache/extraction",
)

extract(
    transcription: TranscriptionResult,
    vision: VisionAnalysisResult,
    alignment: AlignmentResult,
    *, retrieval: EvidenceRetrievalOutcome | None = None,
) -> ExtractionResult
```

If `retrieval` is supplied, its final vision and alignment replace the earlier arguments after source-video ID validation. The service lazily creates one Strands `Agent` with a `BedrockModel`, no external tools, no autonomous agents, and `ExtractionPayload` as its Pydantic structured-output schema. The model receives only existing event/evidence JSON. It may return ingredient, state, action, and checkpoint claims with evidence IDs, exact quotes, and `observed`/`narrated`/`inferred`/`uncertain` provenance. Local validation resolves IDs, rejects missing source quotes, derives action timestamps from supplied references, checks numeric quantities against narration, requires evidence for dependencies and parallel cues, and rejects visually inferred taste or safety checkpoints.

`ExtractionResult.draft` is a `DraftRecipe`, never a `ValidatedRecipe`. It contains shared `Ingredient` and `CookingAction` models, `ActionDetail` technique/gesture evidence, `CookSyncCheckpoint` values, provenance annotations, original speech and word events, visual events, retrieval attempts/lineage, unresolved gaps and clarification candidates. A proposed title absent from the exact quote has `name_is_inferred=True` and an unresolved review note. A checkpoint records expected start/result state IDs, permitted next action IDs, observability and confirmation need. Example: “Stir onion then add milk when brown” can yield a stir action, a brown-onion state, and a conditional add-milk action if the quote and references are supplied. A taste condition is unobservable and requires user confirmation.

`ExtractionConfig` defaults to `max_invocations=2`, `max_structured_output_failures=1`, `max_input_chars=40000`, `max_total_tokens=6000`, and `max_output_tokens=1200`. Strands enforces turn and structured-output limits and reports usage; SDK total-token limits are soft at a model-turn boundary, so reported overuse causes `ExtractionBudgetError`. Successful outputs are cached under evidence/model/prompt/schema/limits identity. `ExtractionResponseError` covers malformed, missing, conflicting or invented evidence and invalid references. `ExtractionAccessBlockedError` surfaces `ValidationException: Operation not allowed`; `ExtractionError` covers other service failures. All outputs support Pydantic JSON serialization. This module has no HTTP endpoint or live AWS verification.


### `app.processing.graph`

```python
build_cookgraph(draft: DraftRecipe) -> CookGraphBuildResult
validate_draft_recipe(draft: DraftRecipe) -> list[GraphDiagnostic]
validate_cookgraph(graph: CookGraph) -> list[GraphDiagnostic]
load_networkx(graph: CookGraph | str | bytes | dict) -> networkx.MultiDiGraph
serialize_networkx(network: networkx.MultiDiGraph) -> CookGraph

action_assessment(graph, action_id, completed_actions=(), *, confirmed_checkpoints=(), observed_checkpoints=(), satisfied_conditions=()) -> TransitionAssessment
check_transition(
    graph: CookGraph | networkx.MultiDiGraph,
    action_id: str,
    completed_actions: Iterable[str] = (),
    *, confirmed_checkpoints: Iterable[str] = (),
    observed_checkpoints: Iterable[str] = (),
    satisfied_conditions: Iterable[str] = (),
) -> TransitionAssessment

available_actions(graph, completed_actions, *, confirmed_checkpoints=(), observed_checkpoints=(), satisfied_conditions=()) -> list[str]
get_valid_next_actions(graph, completed_actions, *, confirmed_checkpoints=(), observed_checkpoints=(), satisfied_conditions=()) -> list[str]
missing_prerequisites(graph, action_id, completed_actions, *, confirmed_checkpoints=(), observed_checkpoints=(), satisfied_conditions=()) -> list[str]
action_prerequisites(graph, action_id) -> list[str]
get_execution_layers(graph) -> list[list[str]]
get_parallel_actions(graph, action_id: str | None = None) -> list[list[str]]
expected_action_states(graph, action_id: str) -> dict[str, list[str]]
get_checkpoints(graph, action_id: str | None = None) -> list[dict]
get_ingredient_state_history(graph, ingredient_id: str) -> list[str]
get_relevant_evidence(graph, entity_id: str, *, limit: int = 20) -> list[EvidenceReference]
contextual_subgraph(graph, entity_ids, *, radius: int = 1, max_nodes: int = 100) -> CookGraph
```

### TacitVerify module

`app.processing.verification` is a deterministic Python module. It makes no model or AWS calls. Public interfaces are:

```python
verify_draft(draft: DraftRecipe, graph: CookGraph | CookGraphBuildResult | None = None, *, video_duration_seconds: float | None = None) -> VerificationOutcome
revalidate_draft(draft: DraftRecipe, graph: CookGraph | CookGraphBuildResult | None = None, *, video_duration_seconds: float | None = None) -> VerificationOutcome
verify_evidence(draft: DraftRecipe, *, video_duration_seconds: float | None = None) -> list[ValidationIssue]
validate_quantities(draft: DraftRecipe) -> tuple[list[ValidationIssue], list[ClaimVerification]]
detect_contradictions(draft: DraftRecipe) -> tuple[list[ValidationIssue], list[ClaimVerification]]
assess_graph_consistency(draft: DraftRecipe, graph: CookGraph | CookGraphBuildResult | None = None) -> list[ValidationIssue]
assess_cooksync_readiness(draft: DraftRecipe, graph: CookGraph | None = None) -> list[CookSyncCheckpointReadiness]
detect_knowledge_gaps(draft: DraftRecipe, issues: list[ValidationIssue] | None = None) -> list[VerificationClarificationCandidate]
```

`VerificationOutcome` serializes through Pydantic JSON methods and carries a stable validation ID, source/draft/graph IDs, status, structured issues, claim-level dispositions, unresolved issue IDs, nonessential uncertainties, clarification candidates, CookSync checkpoint readiness, and a separate empty-by-default proposed-corrections list. `REJECTED` is reserved for evidence-integrity failures such as cross-video or out-of-duration references. `NEEDS_CLARIFICATION` means deterministic checks found unresolved essential claims or graph errors. `VALIDATED` means no blocking findings under the implemented lexical and structural rules. Nonessential unknown quantities and CookSync readiness gaps are still surfaced as candidates and readiness items, while remaining outside the global publication status. It is not proof of semantic correctness, cooking safety, expert approval, publication consent, or taste. Confidence scores do not replace evidence. Qualitative phrases and unknown quantities stay intact. Revalidation reruns the same checks and never modifies the input draft.

The verifier is deliberately conservative. It checks direct cited phrases for numeric measures and identifies explicit overlapping negation only when a speech/visual pair shares a subject term. It does not translate units, infer ingredient identity from images, treat nearby unrelated actions as contradictions, or convert ambiguous phrases into measurements. Knowledge-gap classification is deterministic and heuristic, so an operator must review candidates.

All graph queries accept either the shared Pydantic `CookGraph` or an already-loaded `networkx.MultiDiGraph`. `TransitionAssessment.status` is `supported`, `blocked`, or `unknown`; it also reports missing actions, unmet conditions, and required checkpoint IDs. `completed_actions`, `confirmed_checkpoints`, `observed_checkpoints`, and `satisfied_conditions` are explicit caller-supplied session facts. Absence from these sets never implies completion. Checkpoint IDs are stable IDs returned by `get_checkpoints()`. Every permitted next action is blocked until its checkpoint is explicitly recorded as observed or confirmed. An observable checkpoint accepts `observed_checkpoints` or `confirmed_checkpoints`. An unobservable checkpoint accepts only `confirmed_checkpoints`, which the future CookSync client must populate through user confirmation.

`get_execution_layers()` honors action dependencies and returns parallel-ready actions together when no dependency orders them. `contextual_subgraph()` preserves the requested seed entities within its node limit and rejects a limit smaller than the resolved seed set. `get_parallel_actions()` reports declared parallel groups. `get_ingredient_state_history()` is a static state-transition ordering, not a live session state. `get_relevant_evidence()` and `contextual_subgraph()` are bounded, evidence-preserving retrieval primitives for future GraphRAG integration. They do not generate answers or perform authorization. `GraphValidationError` is raised when loading or serializing an invalid graph; `validate_*()` returns structured diagnostics for inspection. Unknown condition/state/action claims remain visible as diagnostics or an `unknown` assessment instead of being silently treated as true.

## Expert clarification workflow

`app.processing.clarification` uses Pydantic contracts and deterministic local functions. It has no AWS/LLM calls and no HTTP endpoint. The hosting API must supply `TrustedIdentityContext` from authenticated authorization data. A person-entered name alone is never trusted. Experts submit verbatim answers and optional discriminated typed correction values. An answer without a typed correction is retained and marked as requiring structured confirmation. Reviewer identities approve or reject each proposal. An owner/reviewer applies only approved proposals against an expected workflow version and draft revision.

Public interfaces:

```python
generate_targeted_questions(draft: DraftRecipe, verification: VerificationOutcome) -> list[ClarificationQuestion]
create_clarification_session(draft, verification, graph=None, *, identity: TrustedIdentityContext) -> ClarificationSession
list_pending_questions(session: ClarificationSession) -> list[ClarificationQuestion]
submit_expert_answer(session, question_id, original_answer, *, identity, expected_session_version, structured_correction=None) -> ClarificationSession
skip_question(session, question_id, *, identity, expected_session_version, reason="Skipped by expert") -> ClarificationSession
review_correction(session, correction_id, *, approve, identity, expected_session_version, note=None) -> ClarificationSession
apply_approved_corrections(session, *, identity, expected_session_version, expected_revision_id, graph_builder=build_cookgraph, verifier=revalidate_draft) -> ClarificationSession
unresolved_essential_gaps(session: ClarificationSession) -> list[str]
```

`ClarificationService` is an injectable facade over the same operations. Structured corrections cover ingredient identity/quantity, utensil capacity, action, state, completion condition, observable checkpoint, dependencies, duration, and temperature. Corrections are immutable proposals. Rejected or conflicting proposals cannot modify a draft. To resolve a conflict, a reviewer may reject a not-yet-applied approval and leave the other reviewed proposal intact.

Applying corrections creates a new `DraftRecipe` with an incremented `revision_number`, deterministic `revision_id`, stable `source_draft_id`, human provenance annotations, and the original evidence plus answer-linked `EvidenceSourceKind.HUMAN` references. Those human references have no video timestamps. Their URI binds the answer, question, approval, revision, and target. Original speech, visual events, evidence IDs, and prior revision snapshots remain available. The service then calls `build_cookgraph()` and `revalidate_draft()`. A stale expected revision is rejected. Human answer and reviewer context are retained separately from the original video source.

Example: if a draft lists `250 ml` milk without direct source support, the service asks what the family records for milk and shows the cited recording. The cook answers `I add 250 ml of milk.` and submits a typed exact `Quantity(amount=250, unit="ml")`. A reviewer approves it. The immutable new draft contains an exact quantity annotation with human provenance, a source-answer reference and original video references. CookGraph is rebuilt and TacitVerify validates the revised evidence binding. A qualitative answer such as `a small katori` remains approximate with no amount or unit. Unknowns are never converted to invented measurements.

The answer and approval workflow is separate from recipe publication, family access control, and sharing consent. DynamoDB persistence and authenticated FastAPI orchestration are pending. See [Testing](TESTING.md) and [Cost management](COST_MANAGEMENT.md).

## Processing orchestration service

`app.processing.orchestration.ProcessingOrchestrator` coordinates the existing local and AWS-backed intelligence modules. It is a synchronous service for a future authenticated worker/API integration. This implementation adds no HTTP routes and does not create an AWS client at module import. An injected `ProcessingRepository` stores serializable run checkpoints. The default `InMemoryProcessingRepository` is thread-safe for tests and local use but loses data when its process exits.

Public service interfaces:

```python
ProcessingOrchestrator(storage, *, repository=None, config=None,
    transcriber_factory=None, vision_factory=None, extractor_factory=None,
    preprocess=preprocess_video, sampler=sample_video,
    workspace_root=None, worker_concurrency=2)

create_processing_job(source_video_id: str, source_key: str, *, owner_id: str) -> ProcessingJob
start_processing(job_id: str, *, identity: TrustedIdentityContext) -> ProcessingJob
get_job_status(job_id: str, *, owner_id: str) -> ProcessingJob
get_processing_artifacts(job_id: str, *, owner_id: str) -> ProcessingRun
resume_after_clarification(job_id: str, session: ClarificationSession, *,
    identity: TrustedIdentityContext, expected_session_version: int) -> ProcessingJob
retry_failed_job(job_id: str, *, identity: TrustedIdentityContext) -> ProcessingJob
```

`ProcessingRepository` is a protocol with `create(run) -> (run, created)`, owner-scoped `get(job_id)`, `get_by_idempotency_key(key)`, and optimistic `save(run, expected_updated_at=None)`. `InMemoryProcessingRepository` supports local tests. `DynamoProcessingRepository` is the durable owner-bound implementation. It writes content-addressed S3 snapshots before conditional DynamoDB metadata transactions. Current `ProcessingRun` fields include the `ProcessingJob`, repository version, owner scope, idempotency/config fingerprints, source key, serialized intermediate contracts, stage history, errors and usage. The result contracts cover FFmpeg metadata, `TranscriptionResult`, sampling, vision, alignment, `EvidenceRetrievalOutcome`, `ExtractionResult`, `CookGraphBuildResult`, `VerificationOutcome`, and `ClarificationSession`.

The job `status` is `queued`, `running`, `awaiting_clarification`, `completed`, or `failed`. `stage`, `progress_percent`, `created_at`, `updated_at`, `attempt`, `retryable`, `error_code`, `error_message`, `validation_status`, and timestamped `stage_history` remain distinct. A completed job has `validation_status="validated"` and is ready for owner review. It does not mean publication or sharing occurred. Essential issues pause the job with `awaiting_clarification`. `resume_after_clarification()` accepts the updated session only when it belongs to the job, applies only separately approved typed corrections, rebuilds CookGraph and reruns TacitVerify. It uses saved upstream artifacts and does not repeat Transcribe, vision, retrieval or extraction. If essential issues remain, the job stays awaiting clarification with newly generated questions. `retry_failed_job()` is explicit and limited by `OrchestrationConfig.max_job_attempts` (default two total attempts).

Example status responses are Pydantic `ProcessingJob` JSON:

```json
{"id":"job-…","source_video_id":"video-1","status":"running","stage":"retrieving_evidence","progress_percent":70,"attempt":1,"retryable":false,"validation_status":null,"stage_history":[]}
```

```json
{"id":"job-…","source_video_id":"video-1","status":"awaiting_clarification","stage":"awaiting_clarification","progress_percent":96,"attempt":1,"retryable":false,"validation_status":"needs_clarification","stage_history":[]}
```

```json
{"id":"job-…","source_video_id":"video-1","status":"failed","stage":"failed","progress_percent":45,"attempt":1,"retryable":false,"error_code":"bedrock_blocked","error_message":"ValidationException: Operation not allowed","stage_history":[]}
```

The ellipsis stands for generated IDs. In actual responses, `stage_history` contains timestamped `ProcessingStageEvent` values and failure detail. `ProcessingUsage` reports configured bounds, selected/additional/total frames, visual request and token counts, extraction invocations and token counts, Transcribe duration limit and cache hits. Counts are actual module-reported values and never include a fabricated response.

The methods check that `owner_id` matches the stored job scope. This is an ownership boundary inside the service, not authentication. The API must derive `owner_id` and `TrustedIdentityContext` from verified authorization data and enforce expert/reviewer membership before accepting clarification session changes. Do not expose private job data through unauthenticated endpoints. Original S3 source keys must match `videos/{source_video_id}/{upload-id}/original.<supported extension>`.

The orchestrator and persistence adapters reuse compatible patterns inspected in `pks`, including owner partitions, conditional transactions, strong reads, and content-addressed artifacts. The branch's `app.agents.extraction.ExtractionService`/`ExtractionOutcome`, `TacitVerifyStatus`, `DynamoProcessingJobRepository`, and draft types do not match vineet's `StrandsExtractionService`/`ExtractionResult`, `VerificationOutcome`, `ClarificationSession`, `RecipeRevision`, or repository protocol. The persistence layer was adapted to vineet contracts. No alternate `pks` workflow or intelligence modules were merged. Authenticated routes remain pending.

The workspace is temporary and removed at the end of each processing call. The durable repository stores needed local files as private, content-addressed S3 objects, replaces local paths in the persisted snapshot with stable S3 URIs, and restores files into the next workspace when processing resumes. Original media is referenced through its registered key and is never copied or removed. The current HTTP routes do not expose these artifacts. Authentication and repository wiring into a production worker/API remain pending.

## Durable persistence and private publication interfaces

These are Python service interfaces only. Prompt 15 adds no FastAPI route and performs no live AWS request.

```python
DynamoTable(*, client=None, config=None, table_name=None)
get_dynamo_table() -> DynamoTable
OwnerStorage(owner_id: str, *, table: DynamoTable, s3: S3Storage)
OwnerStorage.register_source(source_video_id: str, original_key: str) -> None
OwnerStorage.original_key(source_video_id: str) -> str

DynamoProcessingRepository(owner: OwnerStorage)
create(run: ProcessingRun) -> tuple[ProcessingRun, bool]
get(job_id: str, *, owner_id: str | None = None) -> ProcessingRun | None
get_by_idempotency_key(key: str, *, owner_id: str | None = None) -> ProcessingRun | None
save(run: ProcessingRun, *, expected_updated_at=None) -> ProcessingRun
restore_for_workspace(run, workspace, *, original_video_path) -> ProcessingRun
list_jobs(*, owner_id=None, limit=50, after=None) -> ProcessingCheckpointPage

DynamoRecipeRepository(owner: OwnerStorage)
save(session: ClarificationSession, *, expected_workflow_version=None) -> ClarificationSession
get(recipe_id: str) -> ClarificationSession | None
get_revision(recipe_id: str, revision_id: str) -> RecipeRevision | None
list_revisions(recipe_id: str, *, limit=100) -> list[RecipeRevision]
list_recipes(*, limit=50, after=None) -> RecipeHeadPage

RecipePublicationService(recipes: DynamoRecipeRepository, *, clock=...)
approve(recipe_id, revision_id, *, owner_id, actor_id) -> RecipePublicationApproval
publish(recipe_id, revision_id, approval_id, *, owner_id, actor_id, title) -> PublishedRecipe
get_published(recipe_id, *, owner_id, revision_id=None) -> PublishedRecipe | None
```

`OwnerStorage` is an owner-scoped capability and validates source registration and evidence provenance. Durable job reads and writes are limited to its owner partition. `ProcessingRun.repository_version` is incremented after each successful conditional checkpoint. The S3 snapshot keeps full stage history and large contracts; DynamoDB stores a small typed status record and artifact pointer. Local audio, frame, and preprocessing paths are rewritten into permanent S3 URIs before persistence. `restore_for_workspace()` verifies and restores files after process restart. Checksum, size, owner-prefix, and source checks fail closed.

`DynamoRecipeRepository` stores clarification questions, answer/edit histories, approval records, human evidence, and revision lineage in immutable S3 ledgers/revision artifacts. Its DynamoDB recipe head points to the current revision independently from historical revision rows. Each update requires the expected workflow version. `RecipePublicationService.approve()` is separate from `publish()`. Both require the trusted owner ID supplied by the future authenticated caller. Approval captures exact revision/graph/verification digests. Publication rechecks the current revision and deterministic validation, rejects unresolved essential issues, and sets visibility to private. It does not enable sharing.

Important persistence errors are `PersistenceError` for storage failures, `PersistenceConflict` for stale conditional writes, and `PublicationNotReady` when a recipe revision fails the publication boundary. S3/local paths never become public responses. A future API must apply authorization before calling these services. See [Persistence](PERSISTENCE.md) for table keys, IAM and recovery details.
