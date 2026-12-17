"""Private draft storage with a compare-and-swap boundary for future persistence."""

from threading import Lock
from typing import Protocol

from .contracts import ClarificationDraft


class ConcurrentDraftUpdate(RuntimeError):
    """The stored draft changed while this operation was running."""


class ClarificationRepository(Protocol):
    def load(self, draft_id: str) -> ClarificationDraft | None:
        """Return a detached draft snapshot, if present."""
        ...

    def save(self, draft: ClarificationDraft, *, expected_version: int | None) -> None:
        """Atomically save the snapshot if the stored version matches. None means absent."""
        ...


class InMemoryClarificationRepository:
    def __init__(self) -> None:
        self._drafts: dict[str, ClarificationDraft] = {}
        self._lock = Lock()

    def load(self, draft_id: str) -> ClarificationDraft | None:
        with self._lock:
            draft = self._drafts.get(draft_id)
            return draft.model_copy(deep=True) if draft is not None else None

    def save(self, draft: ClarificationDraft, *, expected_version: int | None) -> None:
        with self._lock:
            current = self._drafts.get(draft.id)
            version = current.version if current is not None else None
            if version != expected_version or draft.version != (version or 0) + 1:
                raise ConcurrentDraftUpdate("The draft changed. Reload before trying again.")
            self._drafts[draft.id] = draft.model_copy(deep=True)
