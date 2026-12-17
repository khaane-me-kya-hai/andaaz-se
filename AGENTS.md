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