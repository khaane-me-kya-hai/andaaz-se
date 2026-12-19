# API and module reference

See [the private cookbook API](API.md) for current HTTP routes and authentication.

## Python public interfaces

### CookSync camera perception

```python
POST /cooking-sessions/{session_id}/camera-observations

CameraFrameRequest(
    request_id: UUID,
    version: Version,
    image_base64: str,
    content_type: Literal["image/jpeg"],
    camera_processing_consent: Literal[True],
    provider_consent: Literal[True],
) -> SessionView

VisionService.analyze_camera_image(
    image_bytes: bytes,
    *, session_id: str,
    frame_id: str,
    context: dict[str, Any],
    checkpoint_ids: Sequence[str],
    max_image_bytes: int = 384_000,
) -> VisionAnalysisResult
```

The route authorizes the session owner and exact pinned publication, requires active status and an expected-version match, validates JPEG type, size and dimensions before decode, then reserves usage with a conditional session write before inference. Duplicate request IDs replay only when the image, provider/model and submitted version fingerprint match. Successful output appends `CameraObservation(value=CameraPerception(...))`. Camera images use ephemeral local files and are not S3 evidence. Perception has a hash-based frame identity and no reference-video timestamp. Every candidate has uncertainty and cannot mutate `Tracker` progress. `reserve_camera_usage()` and `settle_camera_usage()` preserve conservative usage counters and clear an expiring single-flight lease. Provider failures retain the manual tracker path.

`Tracker.assess_camera_events(events) -> list[CameraAssessment]` derives confirmation-required assessments from saved camera findings and the session's pinned graph. Checkpoint proposals require a pinned visually-observable classification, an active action, a graph-owned checkpoint ID, and conservative wording overlap. Explicit visible action or ingredient-addition cues can raise possible-prerequisite warnings, with related action IDs and uncertainty retained when several steps could match. Assessments are computed into `SessionView.camera_assessments`, do not create progress events, and do not mutate tracker state. The CookSync view shows expected/observed wording and can seek the existing original-video player to timestamp-linked evidence. The current camera route deliberately marks all model findings uncertain, so normal provider responses remain proposals. Camera imagery is not yet compared with an original reference image.

`SessionView.confirmed_progress_version` counts non-camera session events and remains unchanged by camera observations. It is an additive synchronization signal for future adaptive playback. It is not an action count or a substitute for evaluating the replayed tracker state after a correction.

Configuration is disabled by default. `COOKSYNC_CAMERA_MAX_FRAMES_PER_SESSION` defaults to 8, `COOKSYNC_CAMERA_MAX_REQUESTS_PER_SESSION` to 4, `COOKSYNC_CAMERA_MAX_TOKENS_PER_SESSION` to 1024, and `COOKSYNC_CAMERA_MAX_OUTPUT_TOKENS` to 256. `COOKSYNC_CAMERA_MAX_IMAGE_BYTES` defaults to 384000, with 1280 by 720 maximum dimensions and a five-second local sampling interval. Vision is configured for one frame, one request, zero retries per camera observation. The output token counter reserves the configured maximum before provider inference and reconciles actual reported usage after completion.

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
    gemini_client: Any | None = None,
    external_ai_consent: bool = False,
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

`AI_PROVIDER=bedrock` uses the lazy Bedrock Runtime `converse()` API. `AI_PROVIDER=gemini` uses the Google GenAI `models.generate_content()` API with JSON MIME output and selected frame bytes. Both use the same prompt semantics and `_ModelResponse` parser. Each observation has `kind`, `description`, `certainty`, bounded `confidence`, exact `supporting_frame_ids`, and optional `gesture`. Local validation rejects unsupported IDs, extra fields such as model-authored timestamps, malformed JSON, and invalid confidence values. Actual times and evidence references always come from `SampledFrame`. Gemini requires `external_ai_consent=True` and `GEMINI_API_KEY`, checks consent before cache lookup, and returns provider/model identity in the result. A 429 quota failure stops without fallback. `VisionQuotaExhaustedError` identifies it.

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

### app.agents.extraction

The selected production interface is `ExtractionService.extract(outcome: ProcessingOutcome, *, external_ai_consent: bool = False) -> ExtractionOutcome`. It consumes already collected transcript, vision, RecipeAlign and retrieval data. It creates evidence-linked draft claims, validates cited IDs and source quotes locally, preserves uncertainty and returns a draft status. It does not call vision, publish recipes, or grant sharing access. `AI_PROVIDER=bedrock` retains the existing Bedrock Strands model. `AI_PROVIDER=gemini` uses the official Strands Gemini model adapter and `ModelDraft` structured output. Explicit consent and a configured key are required. No automatic switching occurs. Provider/model identity is included in ExtractionOutcome and cache identity. Bedrock access remains blocked live. Gemini account eligibility is unverified. Automated tests use mocks.

### Provider configuration and health

`GET /api/health` returns `status`, selected `ai_provider`, and selected `ai_model`. Configure `AI_PROVIDER`, `GEMINI_API_KEY`, and `GEMINI_MODEL` server-side. `POST /api/jobs/{source_video_id}/start` accepts `external_ai_consent: true` for Gemini jobs. The recipe studio asks the owner before sending recording-derived text/images to Google. A missing consent is rejected before processing. Keys are `SecretStr` backend settings and are never returned to the frontend or health response.

### `app.processing.graph`

The authoritative package is `backend/app/processing/graph/` with `builder.py`, `contracts.py`, `queries.py`, and `__init__.py`. Do not import or recreate the removed `app.processing.graph.cookgraph` module. `build_cookgraph()` returns the selected `ProceduralCookGraph` wrapper around its versioned `CookGraphDocument`.

```python
build_cookgraph(extraction: ExtractionOutcome) -> ProceduralCookGraph
ProceduralCookGraph.document -> CookGraphDocument
ProceduralCookGraph.to_json() -> str
ProceduralCookGraph.from_json(payload: str | bytes) -> ProceduralCookGraph
ProceduralCookGraph.to_networkx() -> networkx.MultiDiGraph
ProceduralCookGraph.prerequisites(action_id: str) -> ActionPrerequisites
ProceduralCookGraph.candidate_next_actions(*, completed_action_ids=(), satisfied_condition_ids=(), current_state_ids=(), active_action_ids=()) -> list[ExtractedClaim]
ProceduralCookGraph.permitted_transitions(action_id: str, *, current_state_ids=None) -> list[StateTransition]
ProceduralCookGraph.ingredient_states(ingredient_id: str) -> list[ExtractedClaim]
ProceduralCookGraph.checkpoints(action_id: str, *, observable_only=False) -> list[ExtractedClaim]
ProceduralCookGraph.pending_checkpoints(action_id: str, *, satisfied_checkpoint_ids=()) -> list[ExtractedClaim]
ProceduralCookGraph.parallel_actions(action_id: str) -> list[ExtractedClaim]
ProceduralCookGraph.unresolved_conditions(action_id: str | None = None) -> list[ExtractedClaim]
ProceduralCookGraph.evidence_for(claim_id: str, *, include_relationships=False) -> list[EvidenceReference]
```

Graph nodes retain the source extraction claim or an evidence reference. Typed edges represent ingredient, quantity, state, action, dependency, precondition, conditional, parallel, checkpoint, and evidence-support relationships. Queries use only caller-supplied progress/confirmation sets. Missing actions, states, and conditions remain unsatisfied. CookSync must separately enforce user confirmation for unobservable checkpoints and persist session state. The graph is an unvalidated draft until TacitVerify and the expert workflow complete.

### TacitVerify

```python
validate_cookgraph(graph: ProceduralCookGraph) -> TacitVerifyResult
```

`app.processing.verification` runs deterministic evidence, quantity, structural, procedural, contradiction, and checkpoint checks. It returns `TacitVerifyResult` with status, issues, checkpoints, clarification requests, unresolved candidates, and upstream failures. It does not invoke a model, edit the extraction, approve a recipe, or publish it. The selected `ClarificationService` calls `validate_cookgraph()` again after approved corrections.

### Expert clarification

The local workflow is implemented by `app.processing.clarification.ClarificationService`, which accepts a `ClarificationRepository` and an explicit authorization callback. The connected API supplies trusted actor IDs and uses `DynamoClarificationRepository` for durable owner-scoped revisions and answer history.

```python
ClarificationService(repository, *, authorize, clock=...)
create_draft(draft_id: str, extraction: ExtractionOutcome, *, actor_id: str) -> ClarificationDraft
get_draft(draft_id: str, *, actor_id: str) -> ClarificationDraft
submit_answer(draft_id, revision_id, case_id, *, actor_id, answer: ExpertAnswer, reason: str) -> ClarificationCase
review_answer(draft_id, revision_id, case_id, *, actor_id, approved: bool, reason: str) -> ClarificationCase
supersede_answer(draft_id, revision_id, case_id, *, actor_id, reason: str) -> ClarificationCase
apply_approved(draft_id, revision_id, case_ids, *, actor_id) -> DraftRevision
```

Answers and reviews are revision-bound. Corrections are typed, require expert submission and review, create immutable revisions, rebuild CookGraph, and rerun TacitVerify. Unknown answers preserve uncertainty and do not modify recipe claims. HTTP request/response examples and the current routes are in [API.md](API.md).

### Processing and persistence

The connected production entry is `app.api.workflow.Workflow`. Authenticated FastAPI routes own request validation and actor identity. `Workflow.claim()` conditionally claims an owner-scoped job, records consent when Gemini is selected, and `run_claimed()` calls `ProcessingOrchestrator.run()` and the existing `ExtractionService`. The orchestrator is a synchronous pipeline service invoked by the API's background task. It does not define a second HTTP API or repository.

```python
ProcessingOrchestrator.run(job: ProcessingJob, source_key: str, *, on_stage=None, external_ai_consent: bool = False) -> ProcessingOutcome
ExtractionService.extract(outcome: ProcessingOutcome, *, external_ai_consent: bool = False) -> ExtractionOutcome
DynamoTable(*, client=None, config=None, table_name=None)
OwnerStorage(owner_id: str, *, table: DynamoTable, s3: S3Storage)
DynamoProcessingJobRepository(owner: OwnerStorage)
DynamoClarificationRepository(owner: OwnerStorage)
```

`DynamoProcessingJobRepository` stores conditional job checkpoints and S3 artifact references while preserving the existing owner/source keys. `DynamoClarificationRepository` stores draft heads, immutable revision bodies/graphs/validation, and clarification cases. `OwnerStorage` validates source registration, owner scope, evidence source, bucket, size, and digest. No schema migration or existing-record rewrite is performed by this integration.

### Recipe publication and connected APIs

`app.storage.publication.RecipePublicationService` is the single private publication boundary. It requires authorization for the actor, current exact revision, passed TacitVerify result, and revision-bound approval before publication. Published visibility remains private. `app.api.routes.recipes` exposes draft, validation, clarification, approval, correction, and publication routes. `app.api.routes.cooksync` uses the same CookGraph contracts and persisted session repositories for the existing manual tracker. Upload, processing, playback, translator, utensil calibration, recipe, and CookSync routes are listed in [API.md](API.md).

`GET /api/health` returns the selected provider and model without exposing credentials. `POST /api/jobs/{job_id}/start` accepts `external_ai_consent: true` only when the selected provider is Gemini. The consent is saved with provider/model/time provenance and rechecked by the worker. Bedrock remains the default. There is no automatic provider fallback.

### Duplicate and compatibility boundary

Use only `app.agents.extraction.ExtractionService` for the production Strands extraction path, `app.processing.graph` for CookGraph, `app.processing.verification` for TacitVerify, `app.processing.clarification` for revision-bound expertise, `app.processing.orchestration` for multimodal processing, and `app.storage` for persistence/publication. The integration commit `0b33748` selected the connected PKS contracts represented by commit `59491a5`. Superseded Vineet source implementations remain in Git history and are not production modules. Preserve useful behavior through compatible changes and regression tests within the selected modules. Do not duplicate module responsibilities under new package or class names.

## Recipe question refinement

POST /recipes/{recipe_id}/ask supports question, optional revision_id, session_id, language, quantity_scale (0.5, 1, 2, 3, 4), related_claim_id, and an authorized target utensil reference. Language can be en, hi, hinglish, or auto. The response includes localized deterministic answer text, answer status, intent, revision, claim-level evidence citations, related claim IDs, measurement context when available, and session event IDs when progress is discussed. Citation timestamps continue to use the existing source-video seek interface.

The route validates the publication, validation result, graph identity, and session publication/revision/graph binding before reading context. A session can supply its pinned revision when the request omits one. related_claim_id is accepted only when it belongs to the authorized graph. Session questions are read-only and do not persist question history. Unsupported, ambiguous, absent, or uncertain claims are abstained from or clarified.

Language-model synthesis is disabled and no inference provider is invoked. Recipe questions use deterministic composition over graph facts and verified session progress.
