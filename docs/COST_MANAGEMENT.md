# AWS cost management

## Billing considerations

### Optional Gemini provider

Google AI Studio's current model/pricing pages list `gemini-3.5-flash-lite` with a Free tier. This can still be unavailable to a particular account or quota-limited. Verify the account's active limits before any opt-in test. This implementation never enables billing, selects a paid tier, or automatically changes providers/models after quota exhaustion. Set `AI_PROVIDER=gemini` explicitly, keep each request bounded by the existing frame, request, token and concurrency caps, and cache by provider/model identity. Vision permits at most 30 images per video and bounded request retries; adaptive retrieval remains capped at two attempts. Strands extraction keeps its configured one-turn invocation and bounded output/input limits. Check current official pricing and limits before use.

Google's unpaid-service terms state that inputs and outputs may be used to improve Google products and may be reviewed by human reviewers. They advise against submitting sensitive, confidential, or personal information. Family recordings can contain such information. The application requires explicit owner consent for an external Gemini processing job, but the operator must assess whether using unpaid processing is appropriate. Never send private family recordings without authorization. No external request was made for this implementation.

- Amazon Transcribe batch jobs incur charges based on audio duration and selected service/region pricing. The first optional live test should contain no more than 60 seconds of audio. Check current pricing for `ap-southeast-2` before launching any job.
- S3 storage, requests, transfer, and lifecycle-retained artifacts can incur charges. WAV is larger than compressed source audio because preprocessing standardizes it to PCM. Transcription JSON is small but retained in S3 for cache reuse.
- Presigned requests do not provision infrastructure. Upload/download traffic still uses S3 and may be billable.
- No paid AWS job was run during implementation or automated tests.
- The development transcription cap defaults to 300 seconds via `AWS_TRANSCRIBE_MAX_AUDIO_DURATION_SECONDS`. The smoke utility enforces a stricter 60-second maximum. A regular call is rejected locally before upload/job creation when it exceeds the configured cap.

## TacitVerify cost boundary

TacitVerify is local deterministic Python processing over already available draft and CookGraph data. It makes no AWS or paid inference calls. Runtime cost is local CPU proportional to claim, evidence, and graph size. It does not increase Bedrock vision or Strands usage, and it performs no automatic retry or model fallback.

## Budgets and alerts

Use the already configured AWS Budget. Confirm its alert email and threshold in **Billing and Cost Management → Budgets**. Budget notifications are alerts and do not automatically stop requests or impose a hard spending ceiling. The application does not read or change budgets.

## Caching and duplicate protection

The transcription cache key hashes audio bytes, schema version, language mode/options, and AWS region. The same audio/settings resolve to one deterministic job name and one S3 result key. Before uploading WAV or submitting, the service checks for cached JSON and its audio object. If a deterministic job name already exists, the service retrieves that job instead of launching another. If an existing job failed, it reports the failure and does not automatically submit a new billable job. S3 helper uploads also skip uploads when checksum metadata already matches. Do not manually delete the result object if the corresponding job may need re-use.

## Adaptive sampling and expected vision cost

The local sampler has no AWS cost. Its default 30-frame hard budget bounds the maximum number of images that a future Bedrock vision stage would receive per whole-video pass. For an illustrative 10-minute, 30-fps source, dense per-frame vision would process 18,000 images. A 30-image sample would reduce image inputs by about 99.83% (600× fewer) if the future implementation sent one image per request and the same image resolution. This is an expected upper-bound comparison, not measured Bedrock savings. Actual cost depends on model pricing, image tokenization/resolution, prompt/request batching, and future targeted retrieval. Every extra retrieval attempt can add selected image inputs, while the architecture allows at most two such attempts.

The sampler uses local `.sampling-cache` selection JSON and the FFmpeg frame artifact cache keyed from source hash and parameters. Repeating the same source/configuration avoids another OpenCV selection pass and reuses extracted frames. Changing configuration, output location, requested time window, or exclusions creates a distinct selection cache entry. `SamplingStatistics` exposes candidate count, selected count, budget, intervals, potential scene changes, duplicate suppressions, mean importance, and cache-hit status. Avoid uploading all candidates to a vision service. Only the returned selected frames should be passed by a future orchestrator.

## Limits and failure modes

Transcribe quotas, accepted file sizes/durations, language feature availability, concurrent jobs, and prices can vary by region/account and change over time. Polling is bounded by `AWS_TRANSCRIBE_TIMEOUT_SECONDS`, default 900 seconds. A timeout does not cancel a remote AWS job. Inspect the job before manually retrying. The current code retries transient throttling during submission and polls with a bounded schedule. Persistent AWS failures are returned to the caller. The media API rate limit is 30 requests per minute per process and is a local development guard, not a production distributed limiter.

## Mock testing and live tests

Automated tests inject a fake S3 storage interface and mock Transcribe client. They do not make AWS calls and do not verify an account's IAM or bucket policy. Any actual batch job incurs potential charges. Keep initial live testing to at most 60 seconds and record the job ID, region, language selection, and outcome in the development log only after user-authorized execution.

## Cleanup

Completed jobs appear under **Amazon Transcribe → Transcription jobs** in `ap-southeast-2`. Remove only test jobs/artifacts that are no longer required by the owner. Delete test objects using the correct bucket and exact prefix, for example:

```powershell
aws s3 rm s3://andaaz-se-hackathon-first-s3-bucket/audio/TEST_SOURCE_ID/ --recursive --profile andaaz-se
aws s3 rm s3://andaaz-se-hackathon-first-s3-bucket/transcriptions/TEST_HASH.json --profile andaaz-se
```

Review each key before running deletion commands. This repository does not delete production media, S3 artifacts, or Transcribe jobs automatically.

For local dataset outputs, remove only generated smoke files after checking the path:

```powershell
Get-ChildItem -LiteralPath .cache\smoke-media
Get-Item -LiteralPath .cache\transcription-smoke-report.json
```

Then remove only files that you have confirmed are generated artifacts. Keep original TacitBench videos in their current location. No folder-wide dataset upload or deletion is performed by the tooling.

## Bedrock vision controls

### CookSync camera perception

Live camera perception is disabled by default. If explicitly enabled, only selected images are sent after per-session consent. The initial per-session ceilings allow at most 8 selected frames, 4 provider requests, and 1,024 reserved output tokens. Each camera request is capped at 256 output tokens, one image and one provider request, with zero application retries. Caching includes image hash, session context, provider and model identity. Cache hits consume a frame but refund the reserved inference request and tokens. Providers may charge per image/input/output token, and a free Gemini account may have a finite quota or change terms. Bedrock is billable. The feature must remain disabled unless an operator has verified provider access, selected an allowed free-tier model where applicable, and authorized external processing. No live camera inference was used in tests. Google unpaid data-handling considerations are covered in [AI_PROVIDERS.md](AI_PROVIDERS.md). The manual tracker continues to work when camera inference is disabled, blocked or out of quota.

CookGraph assessment is local and deterministic and adds no inference request or cloud artifact. It recomputes proposals from saved session events. Every assessment remains user-confirmation-required. No camera-derived event advances the tracker. Reference-image comparison is not implemented, so original image bytes do not consume camera budgets at this stage. Any future reference image must count as an additional submitted image and be restricted to evidence authorized by the pinned recipe revision.

The sampler performs local frame selection before any Bedrock request. Vision accepts no more than 30 distinct selected frames per video by default, batches at most four images, caps output at 1,200 tokens by default, sets temperature to zero, permits at most 10 actual Converse attempts per analysis and retries transient failures at most twice. The separately triggered live smoke utility is capped at five frames and disables application retries. It never falls back to a larger model. Cache identity includes image bytes/hashes in order, frame IDs and actual timestamps, source video ID, model, prompt version, batch size, temperature and token cap. A successful batch is cached before the next batch begins, preventing repeat charges for already completed batches when a later batch fails.

Successful local cache hits require no Bedrock call. When the explicit `persist_evidence=True` option is used, private S3 objects store selected supporting frames and a JSON result. The same option enables S3 result-cache lookup across hosts. Default analysis performs no S3 calls. S3 storage incurs request and data-storage charges. Bedrock inference charges depend on the selected model, input image resolution/tokenization and generated output. Check the live [Amazon Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/) before any approved smoke test. No prices are embedded here because rates can vary and change.

A 30-frame pass bounds image inputs to 30 selected frames rather than dense video frames. It does not establish a fixed monetary saving because Converse image tokenization, request batching, text tokens and any later targeted evidence attempts affect cost. Track `request_count`, `input_tokens`, and `output_tokens` returned by the service. No live cost or AWS behavior was verified during implementation.
The current live access blocker, `ValidationException: Operation not allowed`, was reported by the operator. No model fallback or alternate region is attempted automatically. The implementation continuation uses mocked responses only and incurs no AWS inference or STS charges. Cross-account STS configuration is tested with a fake client and does not establish real trust or permissions.
## RecipeAlign resource use

RecipeAlign performs local interval and vocabulary comparisons. It makes no AWS or model requests and stores no extra media. Its time window limits comparisons on long videos. Recommendations are data only. The adaptive evidence module decides whether to use either of the two allowed additional attempts. Uncertain quantity claims require clarification instead of a model call or invented measurement. Bedrock live access remains blocked.

## Adaptive retrieval cost bounds

The retrieval loop adds no cloud request by itself. When invoked with a live VisionService, targeted windows may cause Bedrock inference. Defaults cap the whole analysis at 30 frames and 10 inference requests, including the initial vision result, and at eight new frames per attempt across at most two attempts. Batches reserve their full configured retry allowance before invocation; a failed call retains that allowance when actual usage is unknown. Duplicate frames and timestamps are excluded and sufficient evidence stops the loop early. Local sampling and cached VisionService responses can avoid further model calls. These are usage ceilings, not a currency cost estimate or a guarantee of reduced billing. Model pricing, image tokenization, cache misses, and any initial work outside the reported result determine actual cost. No live paid inference was run for Prompt 9.

## Strands extraction cost controls

The extraction stage sends only collected speech/vision/alignment evidence to one Bedrock-backed Strands Agent. It has no tools and makes no extra frame or vision request. Defaults limit it to two model turns, one failed structured-output attempt, 1,200 output tokens per turn, 6,000 total tokens, and a 40,000-character evidence input. Successful drafts are cached by evidence, model, prompt and schema identity. The configured model and region do not switch automatically. Strands' aggregate token cap is soft at a model-turn boundary; a single oversized response can incur usage before the service detects and rejects it. Check Bedrock model pricing and AWS Budget alerts before any separately authorized live run. No paid extraction call was made for Prompt 10; all tests used fake Bedrock clients. The live access blocker remains `ValidationException: Operation not allowed`.


## CookGraph local processing

CookGraph construction, cycle checks, transition assessment, evidence lookup, and bounded context extraction run locally through the existing Python and NetworkX dependencies. They make no AWS calls and incur no inference cost. The graph queries are not a permission system, online session database, or GraphRAG answer generator. Future hosted GraphRAG/vision stages must enforce per-session model and evidence budgets and authorize recipe/evidence access before retrieval. No cost or performance claim for those pending services is established by CookGraph tests.

## Expert clarification and revisions

Question generation, answer-history updates, structured correction validation, reviewer approvals, revision copying, CookGraph rebuild, and TacitVerify revalidation are local deterministic operations. They make no AWS, Strands, or model calls. Costs are local CPU and memory. A session retains complete draft/graph/verification snapshots for each revision, so local or future hosted storage grows with revision count. Future DynamoDB/S3/API deployment may incur charges, authorization work, retention costs, and access auditing. No persistence resource was provisioned for this workflow.

## Processing orchestration

The orchestrator adds no cloud stage beyond the already implemented Transcribe, Bedrock vision, and Strands extraction modules. It reuses each module's cache and configuration. Initial sampling is reduced to reserve the configured cumulative frame and inference allowance for up to two adaptive retrieval attempts. `ProcessingUsage` records actual frame counts, inference request counts, token usage, extraction invocations, source duration and cache-hit flags. The retrieval module remains the source of truth for cumulative frame/request accounting, including request allowance reserved on failures. A retry does not clear result checkpoints or usage. Only explicit retries are allowed, with at most two total job attempts by default.

Each enabled Transcribe/Bedrock/Strands call may incur AWS charges. Local FFmpeg/OpenCV work uses CPU, memory, temporary disk and network bandwidth for the original S3 download. Temporary local workspaces are cleaned after a call. Artifact paths in the serializable result can then be stale. The future durable repository must privately persist any needed WAV/frame/evidence artifacts before cleanup, which can incur S3 storage and transfer charges. The test repository stores JSON in process memory only and is not durable. No paid calls or AWS resources were used for Prompt 14 tests. `ValidationException: Operation not allowed` remains a live Bedrock access blocker. A blocked result fails the job and is never replaced by a mock.

## DynamoDB and durable S3 persistence

Prompt 15 uses one configurable DynamoDB table and the existing private S3 bucket. It creates no resources and adds no AWS service. DynamoDB usage is limited to strongly consistent point reads, paginated owner-partition queries, conditional transactions, and small job/recipe metadata records. On-demand table capacity avoids provisioned idle throughput but charges per request and stored data. Transactions can cost more than single-item operations. No secondary indexes or table scans are used.

Processing snapshots, WAV/frame files, clarification ledgers, and immutable recipe revisions add S3 PUT/GET requests and storage. Content-addressed keys reuse exact content. Each job checkpoint snapshot is immutable, so repeated processing stages can create additional JSON objects even when binary audio/frame artifacts deduplicate. The code does not delete unreferenced staged artifacts after a failed DynamoDB commit. S3 storage, transfer, retrieval, and lifecycle cleanup therefore need account monitoring. Lifecycle deletion was not configured.

The optional manual OIDC smoke uses at most one S3 PUT/GET/DELETE and one DynamoDB PUT/GET/DELETE for run-specific sentinels. It may incur request charges and temporary storage. It is not part of CI and was not run. It invokes neither Transcribe nor Bedrock. The OIDC role's delete access is scoped only to its `artifacts/smoke/` test prefix. Normal persistence code does not delete original media or require delete permissions.

No live S3/DynamoDB calls were made during Prompt 15 implementation. Fake-client tests verify operation bounds, conditional conflict handling, checksum verification, process restart restoration, and cleanup logic. These tests do not validate live IAM, bucket policies, KMS, AWS quotas, latency, or billing. The live Bedrock blocker remains `ValidationException: Operation not allowed`; persistence does not invoke it.

## Optional free Gemini check and bounded Transcribe smoke

Routine CI runs only mocked AWS/Gemini code. `.github/workflows/gemini-free-smoke.yml` is manual, branch-restricted to `vineet`, requires separate authorization and free-tier/quota confirmations, uses one synthetic PNG and at most 128 output tokens, and configures both application and Google SDK attempts to one. This is a maximum of one request, no retries, no paid fallback, and no uploaded artifact. Google currently lists a Free tier for `gemini-3.5-flash-lite`, but actual account limits can differ. Verify the model's current AI Studio quota immediately before dispatch. If the account requires billing or a paid tier, stop. Unpaid Google terms permit submitted contents to be used for product improvement and human review, so the smoke deliberately excludes family footage. See [AI provider setup](AI_PROVIDERS.md) and the linked official terms.

`.github/workflows/transcribe-smoke.yml` is a distinct, manual action. It requires OIDC, one existing private S3 source, a maximum 60-second video/audio guard, and a paid AWS Transcribe approval checkbox. It may incur Transcribe, S3 request/storage/transfer, and GitHub runner costs. Its deterministic audio/result keys and job name avoid a duplicate job for the same audio hash and settings. The full report can contain transcript text, so the workflow keeps it on the ephemeral runner, suppresses script output, prints only a short summary, and does not upload artifacts. A failed job is not silently retried by a new job name. Do not dispatch without recording owner authorization, checking AWS prices/quota, and reviewing the exact input key. Neither hosted workflow has been executed, and neither account's quota is verified.

The two hosted service checks do not exercise a full family-recipe publication. The first end-to-end video must be submitted through the deployed owner-authenticated application, which writes private owner-scoped records and requires separate Gemini consent and expert/owner actions. No deployed app URL is configured in this repository, so a full run is blocked pending deployment and runtime identity setup. See [First authorized real-video validation](REAL_VIDEO_VALIDATION.md). Do not pass family media through GitHub Actions as a substitute.
