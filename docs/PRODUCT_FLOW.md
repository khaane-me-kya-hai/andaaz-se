# TacitAI / Andaaz Se product flow

## Product purpose and architecture lock

Andaaz Se preserves a family's cooking knowledge and guides a person while they reproduce a dish. A video becomes a validated living recipe with evidence, expert clarification, and a path to future improvements. The backend in [architecture.png](../architecture.png) and [the architecture reference](ARCHITECTURE.md) remains in place. This document defines the final user experience and requirements for future implementation; the features below are not all implemented.

The application has five main views: **Home**, **Recipe Studio**, **Recipe Overview**, **CookSync**, and **Recipe Relay**. A family recording is private by default. Sharing requires a separate opt-in.

## End-to-end journey

| Step | View | Experience and required behavior |
|---|---|---|
| 1. Welcome and cookbook | Home | Show the family's private recipes, drafts, and cooking sessions, with clear entry points to create, review, or cook. |
| 2. Capture | Recipe Studio | Upload or record a family cooking video and retain the original media and voice as reference evidence. |
| 3. Extract knowledge | Recipe Studio | Use FFmpeg, Transcribe, adaptive frame sampling, the explicitly configured Bedrock or Gemini vision provider, RecipeAlign, bounded adaptive evidence retrieval, Strands, and CookGraph to build an evidence-linked draft. Do not infer measurements without support. |
| 4. Resolve gaps | Recipe Studio | TacitVerify identifies unsupported or contradictory claims. The local clarification service prepares targeted questions with source excerpts and timestamps, retains the expert’s answer history, and accepts explicitly typed corrections. A reviewer approves or rejects each proposal. The approved values receive distinct human evidence provenance before a new draft revision is rebuilt and revalidated. |
| 5. Publish | Recipe Overview | Publish a validated living recipe to the private family cookbook after verification. Show steps, evidence, uncertainty, and version history. |
| 6. Adapt | Recipe Overview | Andaaz Translator adapts confirmed quantities and maps the recipe to a user's utensils. Show the confirmed source quantity alongside the adapted amount and its utensil mapping. Preserve uncertainty and leave unconfirmed quantities unconverted. |
| 7. Prepare camera | CookSync | Offer a local framing preview and request camera permission with video only. Explain what is observed, allow pause or stop, and offer manual progress when camera access is denied or unavailable. |
| 8. Cook along | CookSync | Track procedural state online using selective camera observations and bounded inference from the explicitly configured provider. Adapt playback to the current action and synchronize video and original voice. Let the cook pause, replay, confirm, or correct progress. |
| 9. Guide | CookSync | Compare observable checkpoints and ingredient state transitions against permitted graph transitions. Flag possible deviations contextually and ask for confirmation when evidence is weak. Do not claim cooking safety or infer taste from images. |
| 10. Ask | CookSync and Recipe Overview | Answer cooking questions through evidence-grounded GraphRAG over the validated recipe, CookGraph, original timestamps, and expert clarifications. Cite the source clip or expert clarification and say when the authorized evidence cannot answer. |
| 11. Finish | CookSync | Record session completion and a reproduction summary that distinguishes observed progress, user confirmations or corrections, deviations, and unresolved points. |
| 12. Share and improve | Recipe Relay | Let the owner separately opt in to sharing. Accept proposed knowledge improvements with evidence; require expert approval and TacitVerify revalidation before publishing a new recipe version. |

## View responsibilities

- **Home:** Private family cookbook, welcome, drafts, and recent sessions.
- **Recipe Studio:** Capture, extraction progress, evidence review, gap detection, and expert clarification.
- **Recipe Overview:** Published living recipe, evidence, version history, confirmed quantity and utensil adaptation, and start-cooking entry point.
- **CookSync:** Camera setup, procedural guidance, synchronized reference playback with original voice, deviation review, GraphRAG questions, and session summary.
- **Recipe Relay:** Explicit sharing consent, invited access, improvement proposals, expert approval, revalidation, and version publication.

## CookGraph and CookSync requirements

CookGraph must connect observable checkpoints, ingredient states and transitions, action preconditions, permitted transitions, conditional branches, and actions that can run in parallel. Attach timestamped reference evidence to the relevant checkpoint or transition. Represent uncertain or unobservable conditions explicitly so that a missing camera view and evidence of a deviation have different meanings. The graph must support online procedural state tracking for each session against its selected validated recipe version.

CookSync takes sparse observations at useful checkpoints or when checking a possible deviation. Send only selected frames to Bedrock under configured per-session frame, request, and retry limits. Bedrock supplies observations for the deterministic tracker, which checks preconditions and allowed transitions before advancing. When a cue is unclear, invisible, or the inference budget is exhausted, keep unresolved state visible and let the cook confirm or correct it. Record the source of the decision separately from camera evidence.

For example, if a graph permits stirring while the sauce simmers, CookSync should track both actions without treating their overlap as a deviation. An occluded pan leaves the simmer checkpoint unresolved. A visible cue that conflicts with the expected state can trigger a contextual prompt and a replay of the timestamped reference clip, with its original voice. Let the cook pause or replay the reference without advancing their cooking state. Session guidance does not establish taste or cooking safety.

## Trust and publication boundaries

- Preserve original recording, speech, frame timestamps, evidence IDs, expert answers, and recipe version provenance.
- Keep recordings and recipes private by default. Recording, uploading, publishing to the family cookbook, and granting camera access do not imply consent to share. Share only the recipe and media the owner explicitly selects, with access checks for both the recipe and referenced evidence.
- Never fabricate quantities, temperatures, ingredients, taste, or safety conclusions.
- A Recipe Relay contribution is a proposal tied to the recipe version and supporting evidence. The published version stays in use until an expert approves the proposal and TacitVerify revalidation passes. If either step fails, preserve the current version and show the proposal as unresolved or rejected.
- Existing AWS integrations and architecture remain; future implementation must add authorization and ownership checks before public access to media or shared recipes.

## Implementation status

The selected production application is the connected PKS stack from main plus the pks manual CookSync change. It is integrated into vineet through the merge of the pks tip. Authenticated FastAPI routes, private upload confirmation and source sealing, owner-scoped processing, recipe and clarification APIs, exact-revision private publication, Home, Recipe Studio, Recipe Overview, Andaaz Translator, personal utensil calibration, manual CookSync, durable sessions, and the browser-facing player are present. The processing contract is the PKS Strands extraction, CookGraph, TacitVerify, clarification, orchestration, and repository stack. No parallel Vineet production pipeline is maintained.

The pipeline uses FFmpeg/FFprobe, sparse OpenCV frame sampling, Transcribe, configurable Bedrock/Gemini vision and Strands extraction, RecipeAlign, bounded adaptive evidence retrieval, deterministic CookGraph and TacitVerify, expert clarification, durable S3/DynamoDB artifacts, and private publication. Bedrock remains the default. Gemini requires per-job explicit consent before external processing. Google AI Studio unpaid-service terms allow provider use of submitted content for product improvement and possible human review. Automated tests use synthetic media and mocks. Bedrock live access remains blocked by ValidationException: Operation not allowed. Gemini account access is unverified. No live AWS calls or external inference were run for this integration.

The CookSync view includes optional local camera preview and sparse, consented camera-frame perception. Prompt 18R adds read-only deterministic assessments tied to active graph checkpoints and cautious prerequisite warnings for explicit visible action findings. Assessments retain original evidence references and can seek the existing reference player. They remain proposals. The API marks findings uncertain, and only the cook's existing manual controls change progress. The assessment uses graph wording and current-session findings, not direct image-to-image comparison. Prompt 19R adds action-aware reference playback and confirmed-quantity scaling. Camera recognition needs live evaluation. Automatic advancement and direct image comparison remain optional future work. See the 20.1R and 21R sections below for question answering and Relay.

## Reuse-first roadmap and extension points

| Prompt | Reuse-first extension point | Scope |
|---|---|---|
| 17R | `backend/app/api/routes/cooksync.py`, existing `VisionService`, CookSync session contracts and `frontend/components/cooksync-camera.tsx` | Implemented opt-in video-only preview and sparse JPEG perception with owner authorization, provider consent, per-session atomic caps, ephemeral images and unconfirmed findings. Mocked browser and backend tests only. |
| 18R | Tracker in backend/app/processing/cooksync/tracker.py, pinned CookGraph queries, session event history, and the existing CookSync camera/player components | Implemented as read-only, graph-grounded checkpoint assessment and cautious prerequisite warnings. No camera-driven state advancement. Remaining work is recognition validation, authorized reference-image comparison, and any separately approved auto-advance mode. |
| 19R | Existing CookSync action references in `frontend/app/cooksync/[sessionId]/page.tsx` and `frontend/components/evidence.tsx`, plus `backend/app/processing/translation.py` | Implemented. Playback focus follows an active confirmed action and then the next available action, with manual previews and optional original-audio playback for bounded references. A display scale of 0.5×, 1×, 2×, 3× or 4× applies only to confirmed numeric quantities and preserves source wording and original audio. |
| 20R | Bounded graph/evidence queries in backend/app/processing/graph/queries.py, validated recipe and clarification artifacts, existing authorized recipe routes | Add evidence-grounded GraphRAG retrieval with citations and abstention when authorized evidence is insufficient. |
| 21R | Durable event history in backend/app/storage/cooking_sessions.py, CookSync UI and the locked Recipe Relay view | Implemented as inline panels with separate consent, independent review and revalidation in Recipe Studio. |
| 22R | Existing .github/workflows/ci.yml, current private storage/auth boundaries and deployment documentation | Final deployment and evaluation. Check cost, privacy, access control, recovery, and the full 12-stage journey. |

All future work must reuse existing contracts and tests before adding modules. Provider selection must be explicit and configurable. Keep Bedrock and Strands in the architecture, do not switch providers automatically, and do not send private family media to any external provider without explicit authorization. The AI_PROVIDER setting selects one provider for vision and extraction. Gemini account free-tier eligibility is not guaranteed and no paid fallback is allowed. Do not provision AWS resources or execute inference as routine verification.


## Prompt 20R recipe questions

From Recipe Overview and an active CookSync session, the user can ask a bounded natural-language question. The API binds the question to an authorized published graph revision. Session context is optional and owner-scoped, and must pin the same revision. Answers use supported claim text and cite graph-linked source evidence. Original video timestamps use the existing seek interaction. If evidence is missing, uncertain, or ambiguous, the answer abstains or asks which detail the user means. Camera suggestions never establish cooking progress. Questions do not mutate sessions or persist as chat history.

## Contextual recipe questions

The recipe page and active CookSync page share the existing RecipeQuestion component and authenticated ask route. The user can select a response language and, for quantities, a scale from one to four. Confirmed personal utensil calibrations are offered through the existing calibration service. A question about a cited fact can provide one graph-bound claim as follow-up context. Citation controls seek to source evidence in the existing video player.

CookSync answers use the session’s pinned publication and revision and summarize only read-only, recorded progress. The answer does not claim an unconfirmed action was skipped. Invalid context, unsupported details, and missing evidence produce clarification or abstention. Questions are transient and are not stored. Answers are deterministic and do not call a model provider.

## 21R · Reproduction summary and Recipe Relay

Finish or end a CookSync session to see a private summary derived from the
pinned session and replayed events. It separates manual progress and corrections,
excluded records, open checks and tentative camera findings. The selected
utensil comes from the session snapshot. The display multiplier is transient,
so it cannot establish what the cook used.

In Recipe Overview, open Recipe Relay and allow suggestions for the current
publication. The owner and reviewers already invited through recipe grants
can use it. This opt-in grants no additional media rights. Closing suggestions
blocks future submissions and leaves submitted reviews intact. Every new
publication starts closed.

In the summary, select a sourced detail, enter replacement wording and an
observation, then explicitly consent to sharing. The review team sees the
author, outcome category, original evidence, proposed text and reason.
The session log, camera frames and personal utensil are not shared.
Original references describe the earlier recipe. They do not verify the
proposed change.

Use Recipe Studio for independent review. A rejection closes the proposal.
The owner applies approved corrections to a new draft, which rebuilds the graph
and runs TacitVerify. Resolve any outstanding issues before separate owner
approval and private publication. The earlier publication remains usable,
including by sessions pinned to it.

### Authenticated recipe routes

Under `/api/recipes/{recipe_id}/relay`, GET returns the current publication,
versioned invitation state and eligible claim choices. POST to `/invitation`
with publication_id, version and enabled as the owner. POST to `/proposals`
with publication_id, session_id, claim_id, text, reason and consent set to true.
Only the latest published revision matching the current draft accepts proposals.
Updates conditionally check the invitation in the same DynamoDB transaction as
the draft write. Repeating the same proposal returns the existing case while
that revision remains current and open. Refresh after a conflict.
