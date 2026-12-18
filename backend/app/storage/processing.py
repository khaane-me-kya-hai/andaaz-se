"""DynamoDB processing repository with S3-backed immutable checkpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field

from app.processing.orchestration.models import ProcessingRun
from app.processing.orchestration.repository import ProcessingRepository
from app.schemas import ContractModel, ProcessingJob, ProcessingStage
from app.storage.artifacts import (
    ArtifactReference, OwnerStorage, ProcessingSnapshot, json_bytes, token,
)
from app.storage.dynamodb import ABSENT, PersistenceConflict, PersistenceError


class StoredProcessingCheckpoint(ContractModel):
    job: ProcessingJob
    repository_version: int = Field(ge=1)
    source_video_id: str
    idempotency_key_hash: str
    artifact: ArtifactReference


class ProcessingCheckpointPage(ContractModel):
    items: list[StoredProcessingCheckpoint]
    next_cursor: str | None = None


class DynamoProcessingRepository(ProcessingRepository):
    """A repository capability restricted to the owner bound to ``OwnerStorage``."""

    durable = True

    def __init__(self, owner: OwnerStorage) -> None:
        self.owner = owner
        self.table = owner.table
        self._snapshots: dict[tuple[str, int], ProcessingSnapshot] = {}

    @staticmethod
    def _job_key(job_id: str) -> str:
        return f"JOB#{token(job_id)}"

    @staticmethod
    def _history_key(job_id: str, version: int) -> str:
        return f"JOBHISTORY#{token(job_id)}#{version:020d}"

    @staticmethod
    def _idempotency_key(value: str) -> str:
        return f"IDEMP#{token(value)}"

    def _validate_run(self, run: ProcessingRun) -> str:
        self.owner.require_owner(run.owner_id)
        original_key = self.owner.original_key(run.job.source_video_id)
        if run.artifacts.source_key != original_key:
            raise PermissionError("The processing job does not use this owner's registered original")
        expected_idempotency = token("\0".join((run.owner_id, original_key, run.config_fingerprint)))
        if run.idempotency_key != expected_idempotency:
            raise PermissionError("The processing job idempotency key is not bound to its owner and configuration")
        if run.job.id != "job-" + expected_idempotency[:32]:
            raise PermissionError("The processing job ID is not bound to the idempotency key")
        return original_key

    def _snapshot(self, run: ProcessingRun) -> tuple[ArtifactReference, ProcessingSnapshot]:
        snapshot = self.owner.prepare_processing_snapshot(run)
        payload = json_bytes(snapshot)
        scope = f"jobs/{token(run.job.id)}/snapshots"
        ref = self.owner.reference(scope, payload)
        self.owner.write(ref, payload)
        return ref, snapshot

    @staticmethod
    def _stored_job(job: ProcessingJob) -> ProcessingJob:
        # Stage history remains in the S3 run snapshot to keep DynamoDB metadata bounded.
        return job.model_copy(update={"stage_history": []})

    def _record(
        self, run: ProcessingRun, version: int, artifact: ArtifactReference,
    ) -> StoredProcessingCheckpoint:
        return StoredProcessingCheckpoint(
            job=self._stored_job(run.job), repository_version=version,
            source_video_id=run.job.source_video_id,
            idempotency_key_hash=token(run.idempotency_key), artifact=artifact,
        )

    def _dynamo_item(self, run: ProcessingRun, record: StoredProcessingCheckpoint, sk: str) -> dict[str, Any]:
        return {
            "PK": self.owner.pk,
            "SK": sk,
            "job_id": run.job.id,
            "owner_id": self.owner.owner_token,
            "source_video_id": run.job.source_video_id,
            "status": run.job.status.value,
            "stage": run.job.stage.value,
            "repository_version": record.repository_version,
            "idempotency_key_hash": record.idempotency_key_hash,
            "updated_at": run.job.updated_at.isoformat(),
            "checkpoint": record.model_dump_json(),
        }

    def create(self, run: ProcessingRun) -> tuple[ProcessingRun, bool]:
        original = self._validate_run(run)
        existing = self.get_by_idempotency_key(run.idempotency_key, owner_id=run.owner_id)
        if existing is not None:
            if (existing.owner_id, existing.artifacts.source_key, existing.config_fingerprint) != (
                run.owner_id, original, run.config_fingerprint,
            ):
                raise PersistenceConflict("The idempotency key is already bound to another processing job")
            return existing, False
        run_to_save = run.model_copy(update={"repository_version": 1})
        ref, snapshot = self._snapshot(run_to_save)
        record = self._record(run_to_save, 1, ref)
        job_key = self._job_key(run.job.id)
        idem_key = self._idempotency_key(run.idempotency_key)
        idem_item = {
            "PK": self.owner.pk, "SK": idem_key, "job_id": run.job.id,
            "source_video_id": run.job.source_video_id,
            "idempotency_key_hash": token(run.idempotency_key),
        }
        try:
            self.table.commit(
                self.table.put(self._dynamo_item(run_to_save, record, job_key)),
                self.table.put(self._dynamo_item(run_to_save, record, self._history_key(run.job.id, 1))),
                self.table.put(idem_item),
            )
        except PersistenceConflict:
            created = self.get_by_idempotency_key(run.idempotency_key, owner_id=run.owner_id)
            if created is not None:
                return created, False
            raise PersistenceConflict("A job with this ID or idempotency key already exists") from None
        except PersistenceError:
            # Resolve a lost response only when the committed owner-scoped item matches this write.
            created = self.get_by_idempotency_key(run.idempotency_key, owner_id=run.owner_id)
            if created is not None:
                return created, False
            raise
        self._snapshots[(run.job.id, 1)] = snapshot
        return run_to_save, True

    def _load_checkpoint(self, item: dict[str, Any]) -> ProcessingRun:
        try:
            record = StoredProcessingCheckpoint.model_validate_json(item["checkpoint"])
        except (KeyError, ValueError) as exc:
            raise PersistenceError("The DynamoDB processing checkpoint metadata is invalid") from exc
        if item.get("owner_id") != self.owner.owner_token:
            raise PermissionError("Processing job is not available to this owner")
        snapshot = self.owner.read_model(record.artifact, ProcessingSnapshot)
        try:
            run = ProcessingRun.model_validate(snapshot.run)
        except ValueError as exc:
            raise PersistenceError("The S3 processing snapshot does not match the current contract") from exc
        if (
            run.owner_id != self.owner.owner_id
            or run.job.id != item.get("job_id")
            or run.job.source_video_id != record.source_video_id
            or run.repository_version != record.repository_version
            or token(run.idempotency_key) != record.idempotency_key_hash
        ):
            raise PersistenceError("The processing snapshot identity does not match DynamoDB metadata")
        # Job status is duplicated only as small metadata. Detect corruption or a stale pointer.
        if run.job.status.value != item.get("status") or run.job.stage.value != item.get("stage"):
            raise PersistenceError("Processing status metadata does not match the committed snapshot")
        self.owner.check_evidence(
            run.job.source_video_id, self.owner.original_key(run.job.source_video_id), run,
        )
        self._snapshots[(run.job.id, record.repository_version)] = snapshot
        return run

    def get(self, job_id: str, *, owner_id: str | None = None) -> ProcessingRun | None:
        if owner_id is not None:
            self.owner.require_owner(owner_id)
        else:
            # A durable repository instance is itself an owner-scoped capability.
            owner_id = self.owner.owner_id
        item = self.table.get(self.owner.pk, self._job_key(job_id))
        return self._load_checkpoint(item) if item else None

    def get_by_idempotency_key(
        self, key: str, *, owner_id: str | None = None,
    ) -> ProcessingRun | None:
        if owner_id is not None:
            self.owner.require_owner(owner_id)
        item = self.table.get(self.owner.pk, self._idempotency_key(key))
        if item is None:
            return None
        if item.get("idempotency_key_hash") != token(key):
            raise PersistenceError("The idempotency index does not match its requested key")
        return self.get(item["job_id"], owner_id=self.owner.owner_id)

    def save(self, run: ProcessingRun, *, expected_updated_at=None) -> ProcessingRun:
        self._validate_run(run)
        current = self.table.get(self.owner.pk, self._job_key(run.job.id))
        if current is None:
            raise KeyError("Processing job does not exist")
        try:
            current_record = StoredProcessingCheckpoint.model_validate_json(current["checkpoint"])
        except (KeyError, ValueError) as exc:
            raise PersistenceError("The DynamoDB processing checkpoint metadata is invalid") from exc
        if current_record.repository_version != run.repository_version:
            raise PersistenceConflict("Processing checkpoint changed. Reload before saving.")
        if (current_record.source_video_id != run.job.source_video_id
                or current_record.idempotency_key_hash != token(run.idempotency_key)):
            raise PermissionError("A processing job cannot change source or idempotency identity")
        if expected_updated_at is not None:
            if current_record.job.updated_at != expected_updated_at:
                raise PersistenceConflict("Processing job changed since the expected checkpoint")
        if run.job.updated_at < current_record.job.updated_at:
            raise PersistenceConflict("Processing job timestamp moved backwards")
        version = run.repository_version + 1
        committed_run = run.model_copy(update={"repository_version": version})
        ref, snapshot = self._snapshot(committed_run)
        record = self._record(committed_run, version, ref)
        head = self._dynamo_item(committed_run, record, self._job_key(run.job.id))
        history = self._dynamo_item(committed_run, record, self._history_key(run.job.id, version))
        try:
            self.table.commit(
                self.table.put(head, "repository_version = :expected",
                               {":expected": run.repository_version}),
                self.table.put(history),
            )
        except PersistenceConflict:
            latest = self.get(run.job.id, owner_id=run.owner_id)
            if latest is not None and latest.repository_version == version and latest.job == committed_run.job:
                return latest
            raise
        except PersistenceError:
            latest = self.get(run.job.id, owner_id=run.owner_id)
            if latest is not None and latest.repository_version == version and latest.job == committed_run.job:
                return latest
            raise
        self._snapshots[(run.job.id, version)] = snapshot
        return committed_run

    def list_jobs(
        self, *, owner_id: str | None = None, limit: int = 50, after: str | None = None,
    ) -> ProcessingCheckpointPage:
        if owner_id is not None:
            self.owner.require_owner(owner_id)
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        rows, cursor = self.table.query_page(self.owner.pk, "JOB#", start_after=after, limit=limit)
        return ProcessingCheckpointPage(
            items=[StoredProcessingCheckpoint.model_validate_json(row["checkpoint"]) for row in rows],
            next_cursor=cursor,
        )

    def get_history(self, job_id: str, *, owner_id: str | None = None, limit: int = 100) -> list[ProcessingJob]:
        if owner_id is not None:
            self.owner.require_owner(owner_id)
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        prefix = f"JOBHISTORY#{token(job_id)}#"
        output: list[ProcessingJob] = []
        for item in self.table.query(self.owner.pk, prefix):
            output.append(self._load_checkpoint(item).job)
            if len(output) >= limit:
                break
        return output

    def restore_for_workspace(
        self, run: ProcessingRun, workspace: str | Path, *, original_video_path: str | Path,
    ) -> ProcessingRun:
        self.owner.require_owner(run.owner_id)
        snapshot = self._snapshots.get((run.job.id, run.repository_version))
        if snapshot is None:
            self.get(run.job.id, owner_id=run.owner_id)
            snapshot = self._snapshots.get((run.job.id, run.repository_version))
        if snapshot is None:
            raise PersistenceError("The committed processing snapshot is unavailable for restoration")
        mapping = self.owner.restore_processing_snapshot(
            snapshot, workspace, original_video_path=original_video_path,
        )

        def restore(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: restore(child) for key, child in value.items()}
            if isinstance(value, list):
                return [restore(child) for child in value]
            if isinstance(value, str):
                return mapping.get(value, value)
            return value

        return ProcessingRun.model_validate(restore(snapshot.run))
