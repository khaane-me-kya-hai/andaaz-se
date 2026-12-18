# TacitAI / Andaaz Se product flow

## Product purpose and architecture lock

Andaaz Se preserves a family's cooking knowledge and guides a person while they reproduce a dish. A video becomes a validated living recipe with evidence, expert clarification, and a path to future improvements. The backend in [architecture.png](../architecture.png) and [the architecture reference](ARCHITECTURE.md) remains in place. This document defines the final user experience and requirements for future implementation; the features below are not all implemented.

The application has five main views: **Home**, **Recipe Studio**, **Recipe Overview**, **CookSync**, and **Recipe Relay**. A family recording is private by default. Sharing requires a separate opt-in.

## End-to-end journey

| Step | View | Experience and required behavior |
|---|---|---|
| 1. Welcome and cookbook | Home | Show the family's private recipes, drafts, and cooking sessions, with clear entry points to create, review, or cook. |
| 2. Capture | Recipe Studio | Upload or record a family cooking video and retain the original media and voice as reference evidence. |
| 3. Extract knowledge | Recipe Studio | Use FFmpeg, Transcribe, adaptive frame sampling, Bedrock vision, RecipeAlign, bounded adaptive evidence retrieval, Strands, and CookGraph to build an evidence-linked draft. Do not infer measurements without support. |
| 4. Resolve gaps | Recipe Studio | TacitVerify identifies unsupported or contradictory claims. The local clarification service prepares targeted questions with source excerpts and timestamps, retains the expert’s answer history, and accepts explicitly typed corrections. A reviewer approves or rejects each proposal. The approved values receive distinct human evidence provenance before a new draft revision is rebuilt and revalidated. |
| 5. Publish | Recipe Overview | Publish a validated living recipe to the private family cookbook after verification. Show steps, evidence, uncertainty, and version history. |
| 6. Adapt | Recipe Overview | Andaaz Translator adapts confirmed quantities and maps the recipe to a user's utensils. Show the confirmed source quantity alongside the adapted amount and its utensil mapping. Preserve uncertainty and leave unconfirmed quantities unconverted. |
| 7. Prepare camera | CookSync | Offer a local framing preview and request camera permission with video only. Explain what is observed, allow pause or stop, and offer manual progress when camera access is denied or unavailable. |
| 8. Cook along | CookSync | Track procedural state online using selective camera observations and bounded Bedrock inference. Adapt playback to the current action and synchronize video and original voice. Let the cook pause, replay, confirm, or correct progress. |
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

Shared contracts, local media preprocessing and sampling, S3, Transcribe, Bedrock vision, RecipeAlign, bounded adaptive evidence retrieval, Strands draft extraction, CookGraph, deterministic TacitVerify, local expert clarification, and checkpointed orchestration have implementations with local or mocked verification. The orchestrator preserves intermediate results and resumes approved corrections without repeating upstream inference. Its default repository remains in-memory. An injectable owner-bound DynamoDB repository now persists processing snapshots and restores local audio/frame artifacts, while a recipe repository persists clarification ledgers and immutable revisions in S3. A separate publication service supports exact-revision owner approval and private publication. Authenticated FastAPI integration remains future work, so the durable repositories are not yet connected to public user routes. The extraction output includes CookSync checkpoints and clarification candidates but is not automatically published or shared. See the [architecture reference](ARCHITECTURE.md) for component status. Bedrock live access remains blocked by `ValidationException: Operation not allowed`.

CookGraph builds and validates the draft procedural graph, represents state transitions, conditions, parallel and dependent actions, observable checkpoints and evidence, and exposes deterministic bounded queries for CookSync and GraphRAG integration. TacitVerify now produces deterministic evidence, quantity, graph, contradiction, gap, validation-status, and CookSync-readiness results. Neither module runs an online cooking session. The local expert clarification workflow derives questions from TacitVerify, records verbatim expert answers and edits, supports optional skips, requires typed corrections and separate reviewer approval, creates immutable recipe revisions, rebuilds CookGraph, and reruns TacitVerify. The orchestrator exposes service methods for owner-scoped job creation, processing, status, artifact retrieval, clarification resume, and bounded retry. Durable DynamoDB/S3 repositories preserve job snapshots, workspace media artifacts, clarification ledgers, and immutable revisions. The owner approval and private publication service is implemented at the Python boundary. Authentication and durable API integration remain future work. No public persistence endpoints have been added. Future work includes authenticated APIs and source ownership wiring, the CookSync live session tracker and persistence, and implementation of the five views, including Andaaz Translator, CookSync camera/playback and session summary, evidence-grounded GraphRAG answer generation, and Recipe Relay. This document does not authorize paid AWS calls or resource provisioning.
