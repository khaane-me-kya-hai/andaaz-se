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
| 4. Resolve gaps | Recipe Studio | TacitVerify identifies unsupported or contradictory claims. Ask an expert targeted questions and preserve answers with provenance. |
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

Shared contracts, local media preprocessing and sampling, S3, Transcribe, Bedrock vision, RecipeAlign, and bounded adaptive evidence retrieval have implementations with local or mocked verification. Prompt 9 covers the bounded retrieval module and its clarification candidates. Prompt 11 connects an uploaded S3 original to the evidence handoff. Prompt 12 turns that handoff into a Strands extraction draft with grounded claims and unresolved gaps. Prompt 13 constructs the unvalidated CookGraph and exposes procedural queries for future CookSync work. Prompt 14 adds deterministic TacitVerify findings and pending expert questions. Prompt 15 implements revision-bound expert answers, review, corrections, and revalidation in the backend. Prompt 16 adds durable repositories and private cookbook publication behind explicit approval and validation gates. Prompt 17 connects authenticated FastAPI upload, background processing, expert review, revalidation, and private publication. Prompt 18 connects Home, Recipe Studio, and Recipe Overview to that API. Bedrock live access remains blocked by `ValidationException: Operation not allowed`. [API contract](API.md) · [Implementation status](IMPLEMENTATION_STATUS.md) · [Architecture reference](ARCHITECTURE.md)

Andaaz Translator adapts confirmed published measurements to metric units or to a cook's confirmed personal utensil. Recipe Overview retains the original wording, calibration provenance, and timestamped evidence. Manual CookSync uses the pinned published procedure and the cook's confirmations. Camera observation, evidence-grounded GraphRAG, and Recipe Relay remain future work. [Implementation status](IMPLEMENTATION_STATUS.md#cooksync-manual-cooking)
