# Private cookbook API

The HTTP routes are under `/api`. FastAPI serves the typed contract at `/openapi.json` and the explorer at `/docs`. `GET /api/health` is public. The media, jobs, and recipes routes require `Authorization: Bearer <opaque-token>`.

## Identity and configuration

Set `API_TOKEN_HASHES` to a JSON object mapping server-assigned identity IDs to lowercase SHA-256 digests of unique random bearer tokens. Generate each token with at least 32 random bytes, deliver it privately to the authorized person, and put only its hash in the server configuration. An empty registry denies authenticated access in every environment. Use HTTPS for network traffic. Keep credentials out of `NEXT_PUBLIC_*` variables, URLs, logs, and source control.

The signed-in owner can access their uploads and jobs, read and manage their drafts, serve as the family expert, and approve and publish eligible revisions. To grant a collaborator expert and reviewer access to one recipe, configure `API_REVIEWER_GRANTS` as `{"expert-id":{"<recipe-id>":"owner-id"}}`. This enables reading the recipe and its private evidence, answering its questions, and reviewing answers. Applying edits and publication approval and publication remain owner operations. The grant does not expose the owner's job list or unrelated media. Reviewer grants and token rotations are managed in server configuration. The API never derives ownership from a request body, header claim, or S3 key supplied by the browser.

Use the existing AWS settings from [PERSISTENCE.md](PERSISTENCE.md). For a browser client, use a same-origin proxy for FastAPI and allow the app's origin for S3 POST and GET in the existing bucket's CORS settings. Send the API bearer token only to FastAPI. The signature embedded in an S3 URL or POST is sufficient for S3.

## Routes

| Method and path under `/api` | Contract |
|---|---|
| `POST /videos/upload-url` | `201` for a private, size-limited multipart S3 POST and an owned upload intent. |
| `POST /videos/{source_video_id}/confirm` | No body required. Verifies the issued S3 object, seals and registers the original, and returns the queued job. Repeats return the existing job. |
| `GET /jobs?limit=50` | Up to 100 owner job summaries, without stage history or processing artifacts. Pass the last job ID as `after` for the next page. |
| `POST /jobs/{job_id}/start` | `202` with the current job. Optional `{"retry":true}` retries an explicitly retryable failure. |
| `GET /jobs/{job_id}` | Status, progress, attempt, ordered stage history, failure information, and draft and extraction availability. |
| `GET /jobs/{job_id}/extraction` | Latest extraction checkpoint, including partial claims or an explicit extraction failure. Owner access only. |
| `GET /recipes` | Owned and explicitly granted recipe summaries with current revision IDs and private published summaries when available. |
| `GET /recipes/{recipe_id}/draft` | Extraction, graph, validation, and correction provenance for the current draft or `?revision_id=...`. |
| `GET /recipes/{recipe_id}/validation` | Structured TacitVerify report for the current draft or `?revision_id=...`. |
| `GET /recipes/{recipe_id}/clarifications` | Pending cases. Use `?pending_only=false` for answers, reviews, and historical cases. |
| `POST /recipes/{recipe_id}/revisions/{revision_id}/clarifications/{case_id}/answer` | Submit a typed expert answer with a reason. |
| `POST /recipes/{recipe_id}/revisions/{revision_id}/clarifications/{case_id}/review` | Explicitly approve or reject a submitted answer. Rejection opens another pending case. |
| `POST /recipes/{recipe_id}/revisions/{revision_id}/corrections` | Apply approved cases and return a new draft revision with revalidation. |
| `GET /recipes/{recipe_id}/published` | Current private published recipe summary. Its revision is independent of later draft edits. |
| `GET /recipes/{recipe_id}/instructions` | Published actions with their source claims, prerequisites, checkpoints, parallel actions and transitions. Use `?include_reader=true` for the publication summary, claim nodes, quantity links and unresolved candidates from the same revision. The existing graph and evidence endpoints retain full detail. |
| `POST /recipes/{recipe_id}/quantity-suggestions` | Owner-only request for one batch of missing quantities on the current published revision. See below. |
| `GET /recipes/{recipe_id}/graph` | CookGraph for the published revision by default. An explicit `?revision_id=...` can select an authorized draft revision. |
| `GET /recipes/{recipe_id}/evidence` | Timestamped references and media availability for the published revision or an explicit authorized revision. |
| `POST /media/download-url` | Short-lived private S3 GET for a registered original or authorized recipe evidence. |
| `POST /recipes/{recipe_id}/revisions/{revision_id}/publication-approval` | Explicit approval for the current eligible revision and title. |
| `POST /recipes/{recipe_id}/revisions/{revision_id}/publish` | Publish privately using the exact revision's explicit approval ID. Repeating the same publication returns the committed receipt. |
| `GET /utensils` · `POST /utensils` | List the authenticated cook's calibrations or create a personal utensil. |
| `GET /utensils/{utensil_id}` · `PUT /utensils/{utensil_id}` · `DELETE /utensils/{utensil_id}?version=1` | Read, replace, or remove one owned mapping. Replacement and deletion require its current version. |
| `POST /recipes/{recipe_id}/adapt-measurements` | Adapt the exact published revision for its owner or a cook with an existing recipe grant. |
| `POST /cooking-sessions` | Start a private CookSync session on the exact current published revision. |
| `GET /cooking-sessions/{session_id}` | Retrieve the authenticated cook's session and replayed procedural state. Optional `quantity_scale=0.5` or `1..4` scales confirmed numeric amounts. |
| `POST /cooking-sessions/{session_id}/observations` | Record a manual observation, correction, or lifecycle event. |
| `POST /cooking-sessions/{session_id}/camera-observations` | With feature enabled and explicit camera/provider consent, analyze one bounded JPEG and append unconfirmed perception findings. |

## CookSync manual sessions

Start with `{"session_id":"<uuid>","recipe_id":"<recipe-id>","revision_id":"<published-revision>","target":null}`. Supply `{"utensil_id":"<uuid>","version":1}` as the target to pin a confirmed personal calibration. The cook can retry the same start with the same ID and parameters. The response includes the exact publication and revision, adapted measurements, active and available actions, blockers, branch conditions, ingredient states, checkpoint guidance, and original video evidence. A saved session remains on its original published revision. Reads also check current recipe access. The optional `quantity_scale` query accepts 0.5 or integers from 1 to 4 and defaults to 1. It scales only confirmed numeric values in the returned measurement adaptations. Original source wording and unresolved or qualitative amounts remain unchanged. The scale is a display choice and does not alter the pinned recipe or session record.

Submit `{"event_id":"<uuid>","version":1,"observation":{"source":"manual_confirmation","value":{"kind":"start_action","action_id":"stir"}}}`. The returned action run ID is the start event ID. Repeating an identical event ID returns current state without applying it again. Use the latest session version for each new event. Stale updates and invalid transitions return `409`. Session history uses server timestamps and keeps each observation's source.

| Observation kind | Fields in `value` |
| --- | --- |
| `start_action` | `action_id` |
| `checkpoint` | `action_id`, `run_id`, `checkpoint_id` |
| `complete_action` | `action_id`, `run_id`, and `transition_ids` with one explicitly confirmed outcome per applicable ingredient |
| `ingredient_state` | `state_id` for an initially unknown ingredient |
| `condition` | `condition_id` and `value` of `met`, `not_met`, or `unknown` |
| `pause`, `resume`, `complete`, `abandon` | Lifecycle commands without additional fields |
| `correct` | `event_id` to retract and a `reason`. Use observation source `manual_correction`. |

Manual confirmations can attach an optional `evidence_id` from the pinned graph. Corrections retain their target in history and replay later observations, returning reasons for invalidated progress. Record corrected progress as a new observation. Finish requires completed active and required actions. Unselected conditional branches stay optional, with unknown conditions still visible. Closed sessions reject new changes. The API sanitizes evidence references and uses the existing short-lived original media endpoint with the pinned revision.

### CookSync focus and original playback

`SessionView.actions` is ordered topologically by declared action dependencies, then original action start time (falling back to that action's evidence time or its owned checkpoint citations), with stable IDs as the final tie-breaker. Eligibility, conditions, parallel actions, repeated runs and ingredient transitions still depend exclusively on recorded manual commands. Presentation order introduces no new prerequisites.

References use the action's own citations, with its graph-owned checkpoints as a fallback; prerequisite evidence is never borrowed to create a clip. Action references retain authoritative `start_seconds`, `end_seconds` and exact evidence records. Adjacent speech citations from the same action/source/track can form one phrase; meaningful intervals take precedence over still-frame points. Optional `playback_start_seconds` and `playback_end_seconds` add at most 0.5 seconds before and 2 seconds after a bounded citation, limited by nearby cited action boundaries. The browser also clamps to media duration. Start-only references stay unbounded; absent timestamps do not acquire invented clips.

The session UI focuses a selected active run, another active run, then an eligible action in source order. Native playback can follow focused references with original audio, pause at boundaries and wait for manual confirmation. Camera observations and display scaling do not restart or reload playback. Full-recording browsing, citation seeking, private-link recovery and local unverified playback remain available.

Camera requests may additionally supply `focus_action_id` for an active or available action in the pinned graph. A stale or unavailable selection returns 409 before reservation/inference. Saved perceptions optionally include `focus_action_id` and `focus_run_id`; older callers and records remain supported. This selection changes inference context only. Feedback is selected by focused run/checkpoint, evidence support and advisory status; equally supported contradictory comparisons are shown as uncertain. Parallel focus can recover its latest matching camera observation, while later manual progress marks prior feedback stale.

### Optional camera perception

Camera perception is disabled by default with `COOKSYNC_CAMERA_ENABLED=false`. A deployment may enable it after reviewing its selected Bedrock or Gemini provider and relevant privacy terms. The browser asks for video only, prefers the rear camera, keeps preview local and selects sparse frames. Each request requires `camera_processing_consent: true` and `provider_consent: true`, plus the expected session `version` and unique `request_id`.

```json
{"request_id":"<uuid>","version":1,"content_type":"image/jpeg","image_base64":"<bounded JPEG bytes encoded as base64>","camera_processing_consent":true,"provider_consent":true}
```

The response is the updated `SessionView`. Its event history may include an unconfirmed camera perception with frame hash/ID, provider/model, confidence, uncertainty and candidate checkpoint IDs. It carries no reference-video timestamp. Camera results do not advance session state. Per-session and image constraints are set by `COOKSYNC_CAMERA_*`. Manual CookSync remains available when the feature is disabled or a provider fails. Local preview requires no external processing consent and performs no inference. Check Progress explicitly sends one frame after a second consent/lifecycle check following encoding. Optional automatic checks default off and require an active, unresolved checkpoint. Frames are resized proportionally within both dimension bounds; raw images remain ephemeral.

Camera findings retain uncertain provenance and confidence capped at 0.49. An optional additive `camera_comparison` carries `checkpoint_id`, `status`, independent `confidence` and `reason` from the same bounded inference request. Positive or deviation comparisons require at least 0.75 comparison confidence, a supported static visual attribute, active graph ownership, reference evidence and pinned visual observability. Comparisons use model semantic interpretation across recipe languages, never English token overlap in the production camera path. All six existing assessment statuses remain advisory. Without visual checkpoints the response preserves useful observations and the original instruction while requiring manual checking. Descriptions support the vision contract's existing 1,000-character bound.

Provider outages return 503, invalid provider observations 502, and internal mapping failures 500, with sanitized category/type diagnostics. Reservations are settled atomically, retaining conservative usage for unknown failures. Clients refresh the authoritative session after any failed camera request or conflict before retrying. Old camera feedback is marked stale after subsequent manual progress; event history is retained.

Owner checks, current publication pinning and version compare-and-swap apply before inference. See [API_REFERENCE.md](API_REFERENCE.md) for the module interfaces.

## Andaaz Translator

Create a calibration with `{"name":"Mum's katori","aliases":["Mum's katoris"],"capacity":"180","unit":"ml","method":"Measured in a marked jug","confirmed":true}`. Capacities use decimal strings in `ml` or `l`. The server supplies the ID, version, and confirmation time. A PUT accepts the same fields plus the current `version`. A successful DELETE returns `204`. Missing or other owners' mappings return `404`. An obsolete version returns `409`. Only a confirmed mapping can participate in a conversion.

The owner can attach a source calibration when approving an eligible revision with `{"title":"Family onions","source_utensils":[{"claim_id":"qty","utensil_id":"<uuid>","version":1}]}`. Each selection must match the complete unit wording of a confirmed quantity against the calibration's name or an explicit alias. Approval freezes the selected capacity and provenance. Publication carries that snapshot, so a later change or deletion of the personal utensil preserves earlier recipe confirmations.

Post `{"revision_id":"<published-revision>","target":{"utensil_id":"<cook-owned-uuid>","version":1}}` to adapt to the signed-in cook's confirmed utensil. Pass `"target":null` for standard metric units. The response returns the original text, original numeric bounds where confirmed, standard amount, optional personal amount, precision and rounding flags, calibration provenance, and evidence. It returns a reason when it cannot translate an expression or use the requested volume measure. A stale published revision returns `409`.

Recipe grants allow the adaptation and referenced evidence. Each user manages only their own utensil registry. Other cooks see the source calibration details explicitly saved with the recipe approval.

## Frontend sequence and examples

1. Initialize upload with `{"filename":"cooking.mp4","content_type":"video/mp4","file_size_bytes":123456}`. The response contains `source_video_id`, `object_key`, `url`, `fields`, and `expires_in_seconds`. Send every returned field and the `file` field in a multipart POST directly to S3. The optional `sha256` is a declaration bound to S3 metadata. Size, MIME type, and source metadata are verified at confirmation. FFmpeg subsequently probes the media contents.
2. Confirm using the source ID. Treat the returned `id` as the job ID. This workflow uses the source ID for the job and recipe IDs as well. Start it and poll the job detail endpoint. For example, an accepted job reports `"status":"running"`, `"stage":"preprocessing"`, `"attempt":1`, and `"stages":["queued","preprocessing"]`.
3. Open the draft when `draft_available` is true. Show the current revision's validation and pending questions. An example answer is `{"answer":{"kind":"quantity","text":"1 cup"},"reason":"Confirmed by the family cook"}`. A review uses `{"approved":true,"reason":"Checked with the cook"}`. The owner submits `{"case_ids":["<approved-case>"]}` and reads the new revision ID and validation from the response. Use the latest revision for subsequent decisions.
4. For a passing revision, the owner separately submits `{"title":"Family onion recipe"}` to approve it and `{"approval_id":"<returned-id>"}` to publish it. Use the returned private recipe summary and published instructions to render Recipe Overview.
5. For playback, submit `{"source_video_id":"<id>"}` for an owned original or `{"recipe_id":"<id>"}` for a recipe's original. Add `"evidence_id":"<id>"` to select an existing evidence media object such as an audio track or frame. With a recipe ID, the default is the published revision. Pass `revision_id` to select an authorized draft or historical revision. The response has `url` and `expires_in_seconds` (up to 300). Use the evidence's start and end seconds in the player. Human evidence has no media URL.

## Job lifecycle and errors

- `queued` follows upload confirmation. A transactional claim moves it to `running`, progressing through preprocessing, transcription, parallel vision, alignment, optional bounded retrieval, extraction, and validation. FFmpeg and the existing AWS services run after the HTTP response in FastAPI `BackgroundTasks`. The process has one worker slot by default. `API_PROCESSING_SLOTS` adjusts the per-process cap. DynamoDB prevents multiple active claims of the same job across processes.
- `awaiting_clarification` records the job's original handoff to the expert workflow. Use the current draft's validation to follow later clarification and revalidation. `completed` means the job durably created a draft that passed TacitVerify. Publication is always explicit.
- `failed` provides `error_code`, `error_message`, and `retryable`. A retryable job allows one explicit retry and reuses successful durable evidence and extraction checkpoints when available. Partial evidence and failures are retained. Terminal outcomes can expose a blocked draft for inspection. The known Bedrock permission error remains a failure and blocks publication.
- Job state, artifacts, and revisions survive process restart. A process that stops after claiming a job or before starting its in-process task can leave it in `running`. There is no automatic takeover or replay. An operator must verify the previous worker stopped before reconciling that job. Upload confirmation is also safe to repeat if a sealed copy exists and the job write did not finish.
- Errors return `{"detail":"<message>"}`. Invalid input can return a `detail` array of field locations, messages, and types. `401` means credentials are missing or invalid. `403` means an identified actor lacks permission for a visible resource. `404` covers private or absent resources. `409` covers missing upload completion, invalid workflow state, or stale writes. `413` covers configured upload limits. `422` covers invalid requests, media metadata, or corrections. `502` and `503` cover unavailable storage or capacity. Respect `Retry-After` on worker-capacity errors.


## Evidence-grounded recipe questions

Authenticated clients may submit `POST /api/recipes/{recipe_id}/ask`. Requests are no-store and are evaluated against the actor-authorized published revision. Optional session context is owner-scoped and must match the same recipe, publication revision and graph.

```json
{"question":"How much salt did she add?","revision_id":"published-revision-id","session_id":null,"language":"en"}
```

The optional `language` accepts `en`, `hi`, or `hinglish`. The answer path is deterministic and makes no model/provider calls. Responses contain `status` (`answered`, `insufficient_evidence`, or `clarification_required`), intent, bounded answer, revision, related claim IDs, uncertainty notes and citations. Citation evidence preserves source kind, source ID, excerpt and timestamps. Raw media URIs are removed by the private response projection.

```json
{"status":"insufficient_evidence","intent":"quantity","answer":"The published evidence does not establish this detail.","recipe_id":"recipe-id","revision_id":"published-revision-id","session_id":null,"citations":[],"related_claim_ids":[],"uncertainties":["No supported answer was established from authorized evidence."]}
```

Clients can seek the existing original video player using a citation timestamp. Camera observations are not treated as confirmations. A session answer describes recorded confirmations and unconfirmed work without claiming that unrecorded work was physically missed. Questions are limited to 500 characters and are not persisted.

## Graph-grounded recipe questions

The authenticated recipe-question route accepts a question, optional language (en, hi, hinglish, or auto), quantity scale (1–4), revision, session, and a bounded related claim ID. A session pins its publication, revision, graph, and confirmed target utensil. When a session is supplied without a revision, the route resolves the pinned revision. Every request verifies the immutable publication and its passed validation against the exact graph before answering.

Answers are composed deterministically from supported CookGraph claims. Citations identify claim-level speech, visual, or expert-clarification evidence and preserve source-video timestamps for playback. Uncertain or unsupported details return an abstention or clarification. Session context is read-only and reports recorded confirmations without treating missing confirmation as a missed action. Questions and answers are not stored as conversation history. User-confirmed session event IDs are returned separately from graph citations.

Quantity scaling reuses the Translator output and existing confirmed source and target utensil calibrations. A scale is applied once. Time, temperature, and qualitative answers are not scaled. A missing compatible calibration leaves the published wording intact and explains the limitation. The optional language-model synthesis path is disabled. This implementation makes no inference-provider calls.


### Reviewing ingredients from steps

Draft and instruction responses include `step_ingredients`. Each entry has a recognized ingredient name, an `action_id` and optional literal measurement `wording`. These are review hints derived from stated or observed actions where a standalone ingredient was missing. The vocabulary is limited. A missing entry does not establish that the list is complete. The reader never scales these hints, adds them to CookGraph or changes publication approval. No additional inference is requested.

### AI quantity suggestions

Read `reader.suggestions` from `GET /recipes/{recipe_id}/instructions?include_reader=true`. Opening a recipe never invokes a model. A null state indicates no eligible missing amounts or no permission to generate. The owner can use **Suggest missing amounts** when the status is `available` or `failed`. The client submits the published `revision_id`, the displayed `provider` and `model_id`, and `consent: true`. Gemini requires explicit permission to send the text to Google. The server checks ownership and revision, derives targets from CookGraph and recognized action mentions, and sends only recipe text and indexed targets. The client cannot supply a prompt or select arbitrary models.

The existing Strands adapter gets a single bounded turn for the whole batch. A successful `ready` state contains `batch.servings` and `batch.estimates` with a positive numeric `amount`, a permitted `unit` and an `index` into `missing`. A model can omit uncertain items. The server rejects duplicate and unrequested indices. The UI displays estimates separately from verified evidence. A failed call requires an explicit retry. The optional `failure` field contains a safe message. Older failures may have no recorded reason. After a failed Bedrock attempt, the owner can select Gemini only if the server offers `gemini_retry_model`. This requires fresh consent, `provider: "gemini"` and the exact offered model ID. No automatic fallback occurs. The selection applies to this attempt only.

The existing owner partition stores a separate `QUANTITY_TIPS#1#<recipe hash>#<revision hash>` row. Conditional writes reserve the batch before inference. A concurrent request sees `pending` and can reload to check progress. Interrupted reservations expire after 15 minutes. Ready batches, including empty results, persist across restarts and are reused by authorized readers. A new revision starts fresh. Inference can incur provider charges once per uncached attempt, plus ordinary DynamoDB reads and conditional writes. No new infrastructure or changes to existing records are required.
