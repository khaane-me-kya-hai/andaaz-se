"""Repository boundary for future durable job and artifact persistence."""

from __future__ import annotations

from hashlib import sha256
from threading import RLock
from typing import Protocol

from app.schemas import ProcessingJob

from .models import ProcessingRun


class ProcessingRepository(Protocol):
    def create(self, run: ProcessingRun) -> tuple[ProcessingRun, bool]: ...
    def get(self, job_id: str, *, owner_id: str | None = None) -> ProcessingRun | None: ...
    def get_by_idempotency_key(self, key: str, *, owner_id: str | None = None) -> ProcessingRun | None: ...
    def save(self, run: ProcessingRun, *, expected_updated_at=None) -> ProcessingRun: ...


def make_idempotency_key(owner_id: str, source_key: str, config_fingerprint: str) -> str:
    payload = "\0".join((owner_id, source_key, config_fingerprint)).encode("utf-8")
    return sha256(payload).hexdigest()


class InMemoryProcessingRepository:
    """Thread-safe deterministic test repository. Data is lost when the process exits."""

    durable = False

    def __init__(self) -> None:
        self._lock = RLock()
        self._by_job: dict[str, ProcessingRun] = {}
        self._by_key: dict[str, str] = {}

    @staticmethod
    def _copy(run: ProcessingRun) -> ProcessingRun:
        return ProcessingRun.model_validate_json(run.model_dump_json())

    def create(self, run: ProcessingRun) -> tuple[ProcessingRun, bool]:
        with self._lock:
            current_id = self._by_key.get(run.idempotency_key)
            if current_id is not None:
                current = self._by_job[current_id]
                if current.owner_id != run.owner_id or current.config_fingerprint != run.config_fingerprint:
                    raise ValueError("Idempotency key collision")
                return self._copy(current), False
            stored = self._copy(run)
            stored.repository_version = 1
            self._by_job[run.job.id] = stored
            self._by_key[run.idempotency_key] = run.job.id
            return self._copy(stored), True

    def get(self, job_id: str, *, owner_id: str | None = None) -> ProcessingRun | None:
        with self._lock:
            value = self._by_job.get(job_id)
            if value is not None and owner_id is not None and value.owner_id != owner_id:
                raise PermissionError("Processing job is not available to this owner")
            return self._copy(value) if value is not None else None

    def get_by_idempotency_key(self, key: str, *, owner_id: str | None = None) -> ProcessingRun | None:
        with self._lock:
            job_id = self._by_key.get(key)
            value = self._by_job.get(job_id) if job_id is not None else None
            if value is not None and owner_id is not None and value.owner_id != owner_id:
                raise PermissionError("Processing job is not available to this owner")
            return self._copy(value) if value is not None else None

    def save(self, run: ProcessingRun, *, expected_updated_at=None) -> ProcessingRun:
        with self._lock:
            current = self._by_job.get(run.job.id)
            if current is None:
                raise KeyError("Processing job does not exist")
            if current.owner_id != run.owner_id or current.idempotency_key != run.idempotency_key:
                raise ValueError("A processing job cannot change its owner or idempotency key")
            if run.repository_version != current.repository_version:
                raise RuntimeError("Processing job changed while saving a checkpoint")
            if expected_updated_at is not None and current.job.updated_at != expected_updated_at:
                raise RuntimeError("Processing job changed while saving a checkpoint")
            stored = self._copy(run)
            stored.repository_version = current.repository_version + 1
            self._by_job[run.job.id] = stored
            return self._copy(stored)

