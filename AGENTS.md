# Andaaz Se — Engineering Instructions

- Read only files relevant to the current task.
- Do not scan the entire repository unnecessarily.
- Do not modify unrelated files.
- Prefer deterministic Python over LLM inference.
- Do not introduce new dependencies unless necessary.
- Reuse existing Pydantic schemas and interfaces.
- Do not call live AWS services during development or testing.
- Use cached responses and mock fixtures.
- Preserve the existing architecture.
- Avoid unnecessary abstractions and infrastructure.
- Implement only the requested functionality.
- Run targeted tests before running the entire test suite.
- Never fabricate cooking measurements or evidence.
- Keep explanations concise.
- Report modified files, test results and unresolved issues.

## Project context

Before implementing a task:

- Read INSTRUCTIONS.md for project requirements and constraints.
- Refer to architecture.png for the finalized architecture when relevant.
- Treat the existing architecture as locked.
- Do not redesign, remove or replace architectural components.
- Read only the source files relevant to the current task.
- Avoid unnecessary repository exploration.
- Never make live AWS calls without explicit approval.
- Use mock responses and cached results during development.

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

### Duplicate prevention and authoritative modules

- Before creating a module, class, route, or frontend client, search the current source tree and production imports for an existing implementation and inspect its contracts and tests.
- Treat integration commit `0b33748` and the connected PKS production stack as preserved. For CookGraph, the authoritative package is `backend/app/processing/graph/{builder.py,contracts.py,queries.py,__init__.py}`, selected from commit `59491a5`. Do not recreate the superseded `backend/app/processing/graph/cookgraph.py` implementation from commit `328a7b2`.
- Keep one production path through `app.agents.extraction`, `app.processing.graph`, `app.processing.verification`, `app.processing.clarification`, `app.processing.orchestration`, and `app.storage`. Reuse `app.api.workflow.Workflow` and the existing authenticated routes. Retain the explicitly selected Bedrock/Gemini adapter in `app.processing.model_providers` and the existing VisionService/Strands contracts.
- Audit API routes, frontend clients, DynamoDB/S3 repositories, publication, and CookSync together when a contract changes. Verify imports and end-to-end callers before removing code. Preserve unique supported behavior from either branch by porting it into the selected module with regression coverage.
- Remove code only when the current production tree demonstrates it is unreachable or redundant. Historical commits and ignored bytecode are not production modules. Update stale documentation that references superseded module paths or contracts.
- Add import/contract regression checks when reconciliation identifies a duplicate or compatibility risk. Never delete or weaken existing tests to conceal a mismatch.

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
