# Andaaz Se — Engineering & Codex

## Role
Act as the implementation engineer for Andaaz Se, the TacitAI family cooking knowledge preservation and live guidance application. Video-to-recipe processing is one part of the product.

## Architecture
[architecture.png](architecture.png) and [context.txt](context.txt) define the existing backend architecture. [The product flow](docs/PRODUCT_FLOW.md) locks the final journey and the acceptance criteria for future features. Preserve both when implementing future modules.

Do not change, simplify, replace or remove any architectural component without explicit approval.

Preserve RecipeAlign, CookGraph, TacitVerify, adaptive evidence retrieval, Strands Agents, human clarification and all planned AWS integrations and user-facing features.

## Product architecture lock

- The five main application views are Home, Recipe Studio, Recipe Overview, CookSync, and Recipe Relay. Follow the complete journey in `docs/PRODUCT_FLOW.md`.
- Preserve the current backend modules and packages. Add future capabilities without removing RecipeAlign, the at-most-two-attempt adaptive evidence retrieval limit, Strands, CookGraph, TacitVerify, human clarification, or existing AWS services.
- Future CookGraph work must represent observable cooking checkpoints, ingredient state transitions, action preconditions and permitted transitions, conditional and parallel actions, timestamped reference evidence, and uncertain or unobservable conditions. It must support online procedural state tracking.
- CookSync must use selective camera observations, bounded Bedrock inference, deterministic state tracking, adaptive reference video playback with original voice, and user confirmation or correction. Request video only for browser camera setup. Keep manual progress available when the camera is unavailable or observations are inconclusive.
- Ground GraphRAG answers in the validated recipe version and authorized evidence. The reproduction summary must distinguish camera observations, user confirmations and corrections, and unresolved checkpoints.
- Andaaz Translator may adapt only confirmed quantities and personal utensil mappings. Do not invent measurements, infer taste from images, or promise cooking safety.
- Keep family recordings private by default. Require separate consent for sharing. Treat Recipe Relay improvements as proposals until an expert approves them and the recipe is revalidated before publication.
- Implement these requirements incrementally in future prompts. This product lock is documentation and architecture guidance, not a claim that the features are implemented.

## Primary objectives
- Minimize Codex usage.
- Minimize AWS consumption.
- Maximize implementation quality.
- Maintain compatibility with collaborators' code.
- Deliver a working end-to-end product.

## Active development model

Assume Vineet is the sole active developer. Work incrementally toward the December 20 hackathon submission. Inspect the current main, pks, and vineet tips before every integration task. Reuse the latest working collaborator implementation first, compare its contracts and tests with vineet, and make targeted compatibility changes. Do not assume further collaborator changes will arrive during implementation.

## Development workflow
Before preparing a Codex task:
1. Understand the existing module and its dependencies.
2. Identify relevant files.
3. Define inputs and outputs.
4. Prepare the implementation approach.
5. Define acceptance criteria.
6. Prepare targeted tests.
7. Generate a concise, self-contained Codex prompt.

## Engineering constraints
- Prefer deterministic processing wherever possible.
- Cache all reusable intermediate results.
- Use mock AWS responses during routine development.
- Never invoke live AWS services without explicit authorization.
- Limit adaptive evidence retrieval to two additional attempts.
- Avoid unnecessary LLM calls and autonomous agent loops.
- Never fabricate ingredient measurements or evidence.
- Preserve timestamped evidence relationships.
- Do not modify unrelated files.
- Do not introduce unnecessary dependencies.
- Respect existing schemas and interfaces.
- Do not overwrite collaborators' work.
- Never expose AWS credentials or secrets.
- Never move, delete, or recursively upload operator-managed TacitBench media.
- Keep media URL APIs loopback-only in development until authentication and object ownership are implemented.
- Require separate explicit opt-ins for AWS S3 operations and paid Transcribe jobs; cap smoke transcription at 60 seconds.
- Validate media content and canonical WAV format/duration before any paid service call.
- Keep raw word-level evidence/timestamps and label unknown language as unknown.

## Codex prompt requirements
Every Codex implementation prompt must specify:
- Objective.
- Relevant files.
- Required functionality.
- Input and output contracts.
- Implementation constraints.
- Acceptance criteria.
- Tests to execute.
- Files or components that must remain unchanged.

## Response requirements
Be implementation-oriented and concise.

Identify assumptions, blockers, bugs and integration risks.

Distinguish between implemented, tested and proposed functionality.

Never claim that code works unless supported by actual test results.

Do not redesign the finalized architecture.

## Resource optimization

### Codex usage
- Implement one clearly defined task at a time.
- Avoid unnecessary repository-wide scans.
- Do not regenerate existing working code.
- Prefer targeted modifications over complete file rewrites.
- Do not repeatedly execute successful tests unless affected code changes.
- Avoid unnecessary explanations and documentation generation.
- Stop when the acceptance criteria are satisfied.

### AWS usage
- Default to mock mode during development.
- Cache intermediate results using input hashes and processing configuration.
- Reuse transcription and visual inference results.
- Perform frame selection locally before invoking Bedrock.
- Batch visual inference requests within model limits.
- Enforce configurable inference and retry limits.
- Prevent duplicate processing of unchanged videos.
- Use deterministic validation instead of additional LLM calls wherever possible.
- Never provision or deploy AWS resources without explicit approval.

### Collaboration
- Inspect existing changes before modifying files.
- Never overwrite or discard collaborators' changes.
- Maintain backward compatibility with shared interfaces.
- Do not commit, push or merge changes without explicit authorization.

## Documentation discipline

- Update relevant documentation after every implementation.
- Document every new AWS service with beginner-friendly, step-by-step console setup instructions.
- Include required IAM permissions and configuration.
- Document PowerShell commands and expected outputs.
- Document every new API and public module interface.
- Record tests, implementation decisions and blockers.
- Explain cost implications of each AWS integration.
- Keep architecture documentation synchronized.
- Never expose credentials in documentation.
- Distinguish mocked tests from verified live AWS tests.
- Do not change the finalized architecture without approval.

## Verification and CI requirements

- Every implementation must update or extend `.github/workflows/ci.yml` when needed so pushes to `vineet` and relevant pull requests run verification.
- CI must install Python dependencies, FFmpeg and FFprobe, run the full backend test suite including synthetic media tests, compile Python, and build the frontend for changes affecting those components.
- CI and local verification must never make real AWS calls or paid jobs. AWS integration remains unverified unless a separately authorized live test is explicitly performed and recorded.
- Before reporting completion, run all available checks in the execution environment. Do not require the user to run local PowerShell, Python, FFmpeg, or backend test commands.
- Attempt to install FFmpeg and FFprobe in the execution environment when they are missing and installation is permitted. If installation is blocked, report the exact test skipped and why, and ensure CI installs the tools.
- Record failed and skipped checks accurately in documentation and the development log. Do not describe mocked AWS tests as live verification.

- Any manually triggered live AWS smoke workflow must use short-lived GitHub OIDC credentials scoped to the repository and intended branch. Require a visible per-run paid-inference approval, enforce service-specific input/request limits, and never run live workflows as routine CI.
- Record whether an AWS workflow was actually executed. Mocked tests and successful workflow-file validation do not verify live IAM, model access, service availability, or charges.
- Configure each AWS service's region and identity independently when service-specific access or cross-account roles are required. Use the standard credential provider chain or temporary STS role credentials. Never add long-lived access keys to application configuration, examples, tests, or workflows.
- Record AWS access blockers verbatim and keep implementation verification mocked until an authorized live check is explicitly approved. Do not silently change model IDs or regions to work around provider access errors.
- Keep RecipeAlign temporal and vocabulary matching deterministic. Preserve unmatched events, original speech, actual frame times, uncertain vision and word-level evidence when adding downstream components.
- Treat RecipeAlign retrieval recommendations as data. The adaptive retrieval decision loop belongs in its own module and remains capped at two additional attempts.
- Use `app.processing.evidence` for targeted retrieval decisions. Count initial and additional frames and Bedrock requests against cumulative budgets, including retry allowance. Preserve partial results, attempt history, word/frame provenance, and aligned-event lineage. Send unresolved claims toward expert clarification without inventing evidence; never replace blocked live Bedrock results with mocks.
- Use the selected production `app.agents.extraction` only for evidence-backed draft recipes. A single bounded Strands Agent may read existing speech, vision and alignment data, but it must have no external tools or extra vision calls. Validate evidence IDs, exact source quotes, quantities, state/action references, and uncertainty locally. Keep draft output distinct from validated recipes and preserve CookSync checkpoints and original provenance.


## TacitVerify implementation boundary

Use the selected `app.processing.verification.validate_cookgraph(graph: ProceduralCookGraph) -> TacitVerifyResult` implementation over the graph built from `ExtractionOutcome`. Check evidence identity, source video, timestamps, exact numeric support, action/state/condition graph consistency, conservative contradictions, knowledge gaps, and CookSync checkpoint readiness. Preserve unknown and qualitative quantities verbatim and never fabricate measurements. Do not treat model confidence or evidence existence as proof. Contradiction logic must abstain on unrelated actions, repeated steps, legitimate state transitions, and ambiguous perception. Return structured status, issues, uncertainty, and evidence-linked clarification requests without changing the extraction, publishing a recipe, or mutating a CookSync session. The selected `app.processing.clarification` service consumes these requests. After an approved correction, rebuild with `build_cookgraph()` and call `validate_cookgraph()` again. Test stable JSON output, source provenance, gajar-ka-halwa ambiguous quantities/conditions, graph consistency, camera observability/user confirmation, and synthetic mocked multimodal integration. Document rule limitations and distinguish validation readiness from semantic truth, safety, expert approval, or publication consent.

## CookGraph implementation boundary

Reuse the authoritative `app.processing.graph` package. `build_cookgraph(extraction: ExtractionOutcome) -> ProceduralCookGraph` constructs the versioned `CookGraphDocument` from existing extraction claims and evidence. Do not create `graph/cookgraph.py` or a second graph contract. Preserve IDs, timestamps, provenance, uncertainty, dependencies, state transitions, preconditions, conditions, parallel relationships, and checkpoint evidence. Keep graph construction deterministic and structural issues visible. Candidate next-action queries consume explicit caller-supplied progress, state, condition, and active-action facts. Unknown conditions remain unsatisfied. Keep CookSync confirmation and persistence in the existing CookSync/session modules. Preserve serialization compatibility and test the graph package imports used by verification, clarification, publication, CookSync, and API routes.

## Expert clarification and revision boundary

Extend the selected `app.processing.clarification.ClarificationService` over `ExtractionOutcome`, `ProceduralCookGraph`, and `TacitVerifyResult` stored in `DraftRevision`. Reuse its existing revision-bound requests, answers, review, typed correction, and immutable revision contracts. Keep the original answer verbatim. A free-text answer without a supported typed correction remains visible and cannot change recipe claims.

Use a trusted identity/role context supplied by the authenticated caller. A submitted display name is not identity proof and the service must not infer that an expert is the original cook. Separate expert answers from original speech and vision. Human evidence must be bound to the answer ID, question ID, approved correction ID, corrected claim, source recipe, and revision. Do not let arbitrary HUMAN evidence authorize unrelated claims.

Require a separate reviewer identity to approve or reject each correction. Only approved corrections may create a new draft revision. Keep the prior draft immutable, detect stale workflow/draft versions and conflicting approvals, preserve correction and answer history, rebuild CookGraph, and rerun the existing deterministic TacitVerify implementation. Skipped essential questions and essential issues remaining after revalidation keep the recipe unresolved. Skipping optional questions must preserve the unknown as an explicit uncertainty. Revalidation and expert approval do not publish a recipe or grant sharing consent. Use no AWS/LLM calls or extra dependencies for this module. The selected branch already connects authenticated FastAPI routes and durable persistence. Preserve those route and repository boundaries when extending clarification.

## Processing orchestration boundary

Use the connected API entry `app.api.workflow.Workflow` and its `ProcessingOrchestrator`/`ExtractionService` instances. Authenticated routes must derive owner identity before resolving the source key. The orchestrator downloads the registered private original to a bounded workspace, preprocesses with FFmpeg, runs transcription and local sampling, then calls the configured VisionService, RecipeAlign, bounded adaptive retrieval (at most two additional attempts), and returns a serializable `ProcessingOutcome`. The workflow persists evidence, runs the selected Strands extraction once, builds the selected CookGraph, runs TacitVerify, and opens durable expert clarification when needed. Never recreate a parallel orchestration API or treat blocked provider output as success. Preserve successful intermediate results, usage, source identity, failures, and stage progress through the current repositories.

Use `ProcessingJob` and its status/stage contracts. Keep job completion separate from recipe validation and publication. `completed` means a draft passed current deterministic checks and is ready for owner review. `awaiting_clarification` remains active until approved corrections are applied and the revised draft is revalidated. Resume only from that revision checkpoint. Never rerun transcription, vision, retrieval or extraction after a correction has changed only the recipe draft.

Use the selected PKS application pipeline and repository contracts as the production path. Do not add a second extraction, validation, clarification, CookGraph, orchestration, or persistence implementation under Vineet-specific names. Retain Vineet improvements by porting compatible behavior into the selected modules and shared tests, or through narrow adapters. Preserve owner scoping, revision checks, evidence provenance, bounded retries and cumulative inference budgets.

## DynamoDB and S3 persistence boundary

Use the existing one-table `PK`/`SK` DynamoDB design and configured private S3 bucket. Keep Boto3 clients lazy and injectable, and use the standard credential provider chain. Durable processing repositories must be bound to a trusted owner capability and enforce owner, registered source, idempotency, and optimistic version checks at repository boundaries. Keep DynamoDB items bounded metadata with strongly consistent owner-scoped reads and conditional transactions. Write content-addressed immutable S3 artifacts before committing DynamoDB pointers. Verify object size and SHA-256 on reads. Never store presigned URLs or ephemeral local paths in durable contracts. Restore required audio and frame files into temporary workspaces before resuming local stages. Preserve evidence IDs, timestamps, uncertainty, answer history, reviewer decisions, and immutable revision lineage. A failed transaction may leave an unreferenced object, and user originals must never be removed. Keep publication private and separate from owner approval and sharing consent. Block publication when essential validation issues remain. Preserve the existing authenticated routes and owner/source checks when extending persistence. Mock all cloud calls during implementation. Do not provision resources or execute optional live workflows without explicit approval.


## Reuse-first integration and roadmap

- Before implementation, inspect the latest GitHub branch tips for main, pks, and vineet, then fetch and compare their commit ancestry and changed files. Record the exact SHAs examined.
- Keep all development writes, commits and pushes on vineet. Never reset, force-push, merge, or update main or pks. Preserve existing branch history and collaborator changes.
- Prefer the connected PKS application for routes, authentication, storage integration, frontend views, Translator and manual CookSync when its tests demonstrate a coherent integration. Keep one production pipeline. Use an adapter only where it preserves validation and access boundaries.
- Treat equivalent Vineet behavior as retained only when it remains present in the selected pipeline and has regression coverage. Do not keep two active implementations to preserve names.
- The five main views and 12-stage user journey in docs/PRODUCT_FLOW.md are locked. Prompt 17R adds optional local preview and sparse, consented camera perception using existing CookSync and VisionService modules. Prompt 18R adds read-only, graph-grounded checkpoint assessment and prerequisite warnings over recorded findings. Provider findings remain uncertain by default, assessments are proposals, and only manual confirmation changes session progress. Do not enable camera-driven advancement until recognition is separately validated and an explicit safe configuration is implemented. Reuse the remaining 19R–22R extension points documented there.
- Keep Bedrock, Strands and all existing AWS components in the architecture. Bedrock live access remains blocked by ValidationException: Operation not allowed. Prepare injectable provider interfaces without automatic switching. Do not send private recordings to an external provider without separate authorization.
- Run full backend and frontend tests, synthetic media integration tests, Python compilation, TypeScript checking, production build and git diff --check. Run browser tests when browser and automation runtime are available. Do not ask the user to run local checks.
- Routine verification must use synthetic media and mocked AWS services. Do not perform live AWS requests, paid inference, resource provisioning, or credential setup during integration.
- Before a future pull request to main, verify that main is an ancestor of vineet, inspect the merge base and changed paths, and report conflicts or compatibility risks. Do not merge the pull request unless separately requested.

## Duplicate prevention and authoritative implementation map

Before adding or adapting a subsystem, search the whole repository and inspect the current call path, contracts, tests and history. Reuse the working production module and extend it compatibly. Preserve unique behavior through tests and adapters only when they do not create competing production paths. Remove code only when it is demonstrably unreachable or redundant and its unique behavior is covered elsewhere. Update architecture and API documentation when authoritative ownership or public interfaces change.

Use these single production entry points:

- Strands extraction: `app.agents.extraction.ExtractionService`.
- CookGraph: `app.processing.graph` (`builder.py`, `contracts.py`, `queries.py`, and `__init__.py`). Never recreate `app.processing.graph.cookgraph`.
- TacitVerify: `app.processing.verification.validate_cookgraph`.
- Expert clarification: `app.processing.clarification.ClarificationService`.
- Multimodal processing: `app.processing.orchestration.ProcessingOrchestrator`, invoked by authenticated `app.api.workflow.Workflow`.
- Persistence and private publication: `app.storage` repositories and `RecipePublicationService`.
- Vision and provider selection: existing `VisionService`, `ExtractionService`, and `app.processing.model_providers`; retain Bedrock default, explicit Gemini opt-in, unchanged evidence contracts and no automatic fallback.
- Authenticated routes and frontend API clients: existing `app.api.routes` and `frontend/lib/api.ts`.

Add import/call-path regression tests when a duplicate implementation or stale module reference is identified. Preserve integration commit `0b33748` and Gemini support. Treat CookGraph commits `328a7b2` (superseded) and `59491a5` (selected) explicitly.

## Permanent branch integration and stability rules

These rules apply to every remaining development task until final submission. The repository is `khaane-me-kya-hai/andaaz-se`. Use `vineet` for development and integration, `main` as the stable release branch, and `pks` as a collaborator source branch. Treat the repository as one application.

### Before every implementation

- Fetch the latest remote `main`, `pks`, and `vineet` refs. Record exact commit hashes, inspect incoming changes and divergence, and identify overlapping implementations and compatibility risks before editing.
- Reuse existing working functionality before adding code. Integrate relevant upstream changes into `vineet` safely and establish a passing baseline before implementing the next feature.
- Recheck that working tree changes are understood and preserved. Do not assume any previously recorded branch hash remains current.

### During implementation

- Preserve public API contracts and frontend/backend compatibility. Prefer additive, backward-compatible schema changes. Add explicit schema versions when necessary.
- Maintain one coherent production intelligence pipeline. Reuse compatible PKS work and do not create duplicate production modules.
- Preserve existing DynamoDB keys and S3 evidence references. Never silently overwrite or migrate user data.
- Preserve authentication, ownership, and privacy guarantees. Keep Bedrock support while permitting explicitly configured alternative providers. Use safe defaults or feature flags for unfinished behavior.
- Preserve every required component of the locked product architecture.

### After every implementation

- Run the complete backend regression suite, FFmpeg integration tests, Python compilation, API contract tests, frontend TypeScript checks, frontend tests, available browser integration tests, frontend production build, and Git diff checks.
- Fetch latest `main` and `pks` again before pushing. If either changed, inspect compatibility and rerun affected checks.
- Perform a non-destructive trial merge of the latest `main` into an isolated temporary worktree or equivalent. Test the combined result, not only `vineet`.
- If compatibility cannot be verified, report that limitation and do not claim merge readiness.

### Continuous integration

- Preserve existing CI and configure it to verify pushes to `vineet`, pull requests targeting `main`, and the actual proposed merged result.
- Verify backend and frontend compatibility together, including existing security and regression tests. Never remove or weaken tests to obtain a passing build.
- Keep routine CI free of live AWS requests and paid inference.

### Git safety

- Push implementation changes only to `vineet`. Do not modify `pks`, push to `main`, force-push, reset destructively, resolve conflicts blindly, or delete branches or collaborator code without authorization.
- A final merge into `main` requires explicit approval after successful verification.

### Required implementation report

Every implementation report must include the latest inspected commit hashes for all three branches, upstream changes incorporated, existing code reused, compatibility issues resolved, remaining conflicts or runtime risks, regression results, isolated trial-merge results against `main`, hosted CI status, and final `vineet` commit hash.
