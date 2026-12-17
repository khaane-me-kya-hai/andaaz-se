# TacitAI / Andaaz Se product flow

## Product purpose and architecture lock

Andaaz Se preserves a family's cooking knowledge and guides a person while they reproduce a dish. A video becomes a validated living recipe with evidence, expert clarification, and a path to future improvements. The existing backend architecture in `context.txt` and `docs/ARCHITECTURE.md` remains in place. This document defines the final user experience and requirements for future implementation; the features below are not all implemented.

The application has five main views: **Home**, **Recipe Studio**, **Recipe Overview**, **CookSync**, and **Recipe Relay**. A family recording is private by default. Sharing requires a separate opt-in.

## End-to-end journey

| Step | View | Experience and required behavior |
|---|---|---|
| 1. Welcome and cookbook | Home | Show the family's private recipes, drafts, and cooking sessions, with clear entry points to create, review, or cook. |
| 2. Capture | Recipe Studio | Upload or record a family cooking video and retain the original media and voice as reference evidence. |
| 3. Extract knowledge | Recipe Studio | Use FFmpeg, Transcribe, adaptive frame sampling, Bedrock vision, RecipeAlign, bounded adaptive evidence retrieval, Strands, and CookGraph to build an evidence-linked draft. Do not infer measurements without support. |
| 4. Resolve gaps | Recipe Studio | TacitVerify identifies unsupported or contradictory claims. Ask an expert targeted questions and preserve answers with provenance. |
| 5. Publish | Recipe Overview | Publish a validated living recipe with steps, evidence, uncertainty, and version history after verification. |
| 6. Adapt | Recipe Overview | Andaaz Translator adapts confirmed quantities and maps the recipe to a user's utensils. Unknown or approximate quantities remain labeled; adaptation cannot create a missing measurement. |
| 7. Prepare camera | CookSync | Offer browser camera setup and explicit camera permission. A microphone is not required. Explain what is observed and allow the user to pause or stop observations. |
| 8. Cook along | CookSync | Track procedural state online using selective camera observations and bounded Bedrock inference. Synchronize the reference video and original voice to the current action, with user controls and confirmation or correction. |
| 9. Guide | CookSync | Compare observable checkpoints and ingredient state transitions against permitted graph transitions. Flag possible deviations contextually and ask for confirmation when evidence is weak. Do not claim cooking safety or infer taste from images. |
| 10. Ask | CookSync and Recipe Overview | Answer cooking questions through evidence-grounded GraphRAG over the validated recipe, CookGraph, original timestamps, and expert clarifications. Surface uncertainty and source links. |
| 11. Finish | CookSync | Record session completion and a reproduction summary that distinguishes observed progress, user-confirmed steps, and unresolved points. |
| 12. Share and improve | Recipe Relay | Let the owner separately opt in to sharing. Accept proposed knowledge improvements with evidence; require expert approval and TacitVerify revalidation before publishing a new recipe version. |

## View responsibilities

- **Home:** Private family cookbook, welcome, drafts, and recent sessions.
- **Recipe Studio:** Capture, extraction progress, evidence review, gap detection, and expert clarification.
- **Recipe Overview:** Published living recipe, evidence, version history, confirmed quantity and utensil adaptation, and start-cooking entry point.
- **CookSync:** Camera setup, procedural guidance, synchronized reference playback with original voice, deviation review, GraphRAG questions, and session summary.
- **Recipe Relay:** Explicit sharing consent, invited access, improvement proposals, expert approval, revalidation, and version publication.

## CookGraph and CookSync requirements

CookGraph must connect observable checkpoints, ingredient state transitions, action preconditions, permitted transitions, conditional and parallel actions, timestamped reference evidence, and uncertain or unobservable conditions. Its graph must support deterministic online procedural state tracking. An image can support an observable change; it cannot establish taste or an invisible condition. The user can confirm or correct a state, and that correction must remain distinct from machine observation.

CookSync should request sparse, purposeful browser camera observations only when needed to assess a checkpoint or possible deviation. Bound Bedrock calls by configurable request and frame limits. Keep the reference video and original voice tied to evidence timestamps and the tracked cooking step. Handle uncertain observations by asking the user, not by forcing a transition. A microphone is optional and is not a setup requirement.

## Trust and publication boundaries

- Preserve original recording, speech, frame timestamps, evidence IDs, expert answers, and recipe version provenance.
- Keep recordings and recipes private unless the owner separately opts in to sharing; camera access is separately permissioned for a CookSync session.
- Never fabricate quantities, temperatures, ingredients, taste, or safety conclusions.
- A Recipe Relay contribution is a proposal. Expert approval and revalidation are required before a new validated recipe version is published.
- Existing AWS integrations and architecture remain; future implementation must add authorization and ownership checks before public access to media or shared recipes.

## Implementation status

Shared contracts, local media preprocessing and sampling, S3, Transcribe, Bedrock vision, RecipeAlign, and bounded adaptive evidence retrieval have implementations with local or mocked verification as described in `docs/ARCHITECTURE.md`. The retrieval module emits clarification candidates but does not run an expert workflow. Bedrock live access remains blocked by `ValidationException: Operation not allowed`. The five-view experience, clarification workflow, Strands extraction, CookGraph algorithms and online tracking, TacitVerify algorithms, Andaaz Translator, CookSync, GraphRAG, session summaries, and Recipe Relay are future work. This document does not authorize paid AWS calls or resource provisioning.
