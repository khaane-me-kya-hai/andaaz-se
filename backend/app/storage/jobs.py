"""Durable processing job checkpoints and typed evidence outcomes."""

from collections.abc import Sequence
from itertools import islice
from typing import Any

from pydantic import Field, RootModel

from app.agents.contracts import ExtractionOutcome
from app.processing.orchestration import ProcessingOutcome
from app.schemas import ContractModel, ProcessingJob, ProcessingStage
from app.storage.artifacts import ArtifactReference, OwnerStorage, json_bytes, token
from app.storage.dynamodb import ABSENT, PersistenceConflict, PersistenceError
from app.storage.keys import validate_s3_key


class StoredProcessingJob(ContractModel):
    job: ProcessingJob
    version: int = Field(ge=1)
    stages: list[ProcessingStage]
    outcome_artifact: ArtifactReference | None = None
    evidence_job: ProcessingJob | None = None
    extraction_artifact: ArtifactReference | None = None


def _history(previous: list[ProcessingStage], incoming: Sequence[ProcessingStage]) -> list[ProcessingStage]:
    current = list(incoming)
    if current[:len(previous)] == previous:
        return current
    overlap = next((n for n in range(min(len(previous), len(current)), 0, -1)
                    if previous[-n:] == current[:n]), 0)
    return previous + current[overlap:]


class DynamoProcessingJobRepository:
    def __init__(self, owner: OwnerStorage) -> None:
        self._owner = owner

    def get(self, job_id: str, *, version: int | None = None) -> StoredProcessingJob | None:
        sk = self._head(job_id) if version is None else self._archive(job_id, version)
        item = self._owner.table.get(self._owner.pk, sk)
        return StoredProcessingJob.model_validate_json(item["snapshot"]) if item else None

    def list_jobs(self, *, limit: int, after: str | None = None) -> list[StoredProcessingJob]:
        cursor = self._head(after) if after is not None else None
        items = islice(self._owner.table.query(self._owner.pk, "JOB#", start_after=cursor), limit)
        return [StoredProcessingJob.model_validate_json(item["snapshot"]) for item in items]

    def save(
        self, job: ProcessingJob, *, stages: Sequence[ProcessingStage] = (), expected_version: int | None = None,
    ) -> StoredProcessingJob:
        return self._save(job, stages or [job.stage], expected_version)

    def save_outcome(
        self, outcome: ProcessingOutcome, *, expected_version: int | None = None,
    ) -> StoredProcessingJob:
        return self._save(outcome.job, outcome.stages or [outcome.job.stage], expected_version, outcome)

    def record_evidence(
        self, outcome: ProcessingOutcome, checkpoint: ProcessingJob, *, expected_version: int,
    ) -> StoredProcessingJob:
        """Keep evidence completion separate from completion of the full workflow."""
        return self._save(checkpoint, [checkpoint.stage], expected_version, outcome)

    def save_extraction(
        self, job: ProcessingJob, extraction: ExtractionOutcome, *, expected_version: int,
    ) -> StoredProcessingJob:
        return self._save(job, [job.stage], expected_version, extraction=extraction)

    def get_extraction(self, job_id: str) -> ExtractionOutcome | None:
        stored = self.get(job_id)
        if stored is None or stored.extraction_artifact is None:
            return None
        return self._owner.read(self._extraction_scope(job_id), stored.extraction_artifact, ExtractionOutcome)

    def get_outcome(self, job_id: str, *, version: int | None = None) -> ProcessingOutcome | None:
        stored = self.get(job_id, version=version)
        if stored is None or stored.outcome_artifact is None:
            return None
        payload = self._owner.read(self._scope(job_id), stored.outcome_artifact, RootModel[dict[str, Any]]).root
        return ProcessingOutcome.model_validate({**payload, "job": stored.evidence_job or stored.job})

    @staticmethod
    def _head(job_id: str) -> str:
        return f"JOB#{token(job_id)}"

    @staticmethod
    def _archive(job_id: str, version: int) -> str:
        return f"JOBHISTORY#{token(job_id)}#{version:020d}"

    @staticmethod
    def _scope(job_id: str) -> str:
        return f"jobs/{token(job_id)}/processing-outcome"

    @staticmethod
    def _extraction_scope(job_id: str) -> str:
        return f"jobs/{token(job_id)}/extraction"

    def _save(
        self, job: ProcessingJob, stages: Sequence[ProcessingStage], expected: int | None,
        outcome: ProcessingOutcome | None = None, extraction: ExtractionOutcome | None = None,
    ) -> StoredProcessingJob:
        source_key = self._owner.original_key(job.source_video_id)
        current = self.get(job.id)
        version = (expected or 0) + 1
        current_version = current.version if current else None
        if current_version not in {expected, version}:
            raise PersistenceConflict("The processing job changed. Reload before retrying.")
        previous = current if current_version == expected else self.get(job.id, version=expected) if expected else None
        if previous and (previous.job.source_video_id != job.source_video_id or previous.job.updated_at > job.updated_at):
            raise PersistenceConflict("A job cannot change source or move backwards in time")
        if stages[-1] != job.stage:
            raise ValueError("Stage history must end at the job's current stage")

        ref = payload = None
        if outcome is not None:
            if (outcome.job.id, outcome.job.source_video_id) != (job.id, job.source_video_id):
                raise PermissionError("The evidence outcome does not belong to the processing job")
            if outcome.source_key != source_key:
                raise PermissionError("The outcome does not reference the registered original")
            self._owner.check_evidence(job.source_video_id, source_key, outcome)
            for result in (outcome.transcription, outcome.vision, outcome.alignment, outcome.retrieval):
                if result is not None and result.source_video_id != job.source_video_id:
                    raise PermissionError("The outcome contains a different source video")
            if outcome.transcription is not None:
                audio = validate_s3_key(outcome.transcription.audio_s3_key)
                if audio.split("/")[:2] != ["audio", job.source_video_id]:
                    raise PermissionError("Transcription audio is outside the source namespace")
                result_key = validate_s3_key(outcome.transcription.result_s3_key)
                if not result_key.startswith("transcriptions/") or any(c in result_key for c in "?#"):
                    raise PermissionError("The transcription result is not a private object key")
            payload = json_bytes(outcome.model_dump(mode="json", exclude={"job"}))
            ref = self._owner.reference(self._scope(job.id), payload)
        extraction_ref = previous.extraction_artifact if previous and outcome is None else None
        extraction_payload = None
        if extraction is not None:
            if extraction.job_id != job.id or extraction.source_video_id != job.source_video_id:
                raise PermissionError("The extraction does not belong to the processing job")
            self._owner.check_evidence(job.source_video_id, source_key, extraction)
            extraction_payload = json_bytes(extraction.model_dump(mode="json"))
            extraction_ref = self._owner.reference(self._extraction_scope(job.id), extraction_payload)
        record = StoredProcessingJob(
            job=job, version=version, stages=_history(previous.stages if previous else [], stages),
            outcome_artifact=ref if outcome is not None else previous.outcome_artifact if previous else None,
            evidence_job=outcome.job if outcome is not None else previous.evidence_job if previous else None,
            extraction_artifact=extraction_ref,
        )
        if current_version == version:
            if current == record:
                return record
            raise PersistenceConflict("The processing job version already has different content")
        if ref is not None and payload is not None:
            self._owner.write(ref, payload)

        if extraction_ref is not None and extraction_payload is not None:
            self._owner.write(extraction_ref, extraction_payload)

        table = self._owner.table
        item = {"PK": self._owner.pk, "SK": self._head(job.id), "write_version": version,
                "snapshot": record.model_dump_json(), "source_id": job.source_video_id,
                "job_status": job.status.value, "stage": job.stage.value}
        try:
            table.commit(
                table.put(item, ABSENT if expected is None else "write_version = :previous",
                          None if expected is None else {":previous": expected}),
                table.put({**item, "SK": self._archive(job.id, version)}),
            )
        except PersistenceError:
            if self.get(job.id) != record:
                raise
        return record
