"""Trusted upload and background processing using existing private repositories."""

from datetime import datetime, timezone
from functools import lru_cache
from logging import getLogger
from threading import BoundedSemaphore
from typing import Annotated
from uuid import uuid4

from fastapi import Depends

from app.agents.extraction import ExtractionService
from app.agents.contracts import ExtractionConfig
from app.agents.procedure_recovery import supplement_actions
from app.core.config import Settings, settings
from app.processing.clarification import ClarificationService
from app.processing.orchestration import ProcessingOrchestrator, ProcessingOutcome
from app.processing.verification import TacitVerifyStatus
from app.schemas import ContractModel, ProcessingJob, ProcessingJobStatus as Status, ProcessingStage as Stage
from app.storage.artifacts import OwnerStorage, token
from app.storage.drafts import DynamoClarificationRepository
from app.storage.dynamodb import DynamoTable, PersistenceConflict, PersistenceError
from app.storage.jobs import DynamoProcessingJobRepository, StoredProcessingJob
from app.storage.keys import generate_original_video_key
from app.storage.s3 import (
    InvalidVideoUpload, S3ObjectMetadata, S3Storage, S3StorageError, VideoTooLargeError, get_s3_storage,
)

logger = getLogger(__name__)
MAX_JOB_ATTEMPTS = 2


class WorkflowConflict(ValueError):
    pass


class WorkerBusy(RuntimeError):
    pass


class ExternalConsentRequired(RuntimeError):
    pass


class UploadIntent(ContractModel):
    staging_key: str
    original_key: str
    content_type: str
    size_bytes: int
    sha256: str | None = None

    def verify(self, source_id: str, metadata: S3ObjectMetadata) -> None:
        if (
            metadata.size_bytes != self.size_bytes or metadata.content_type != self.content_type
            or metadata.metadata.get("source-video-id") != source_id
            or (self.sha256 is not None and metadata.metadata.get("sha256") != self.sha256)
        ):
            raise InvalidVideoUpload("The uploaded object does not match its issued size, media type or metadata")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _evidence_failure(outcome: ProcessingOutcome) -> tuple[str, str, bool] | None:
    kinds = {failure.error_type for failure in outcome.failures}
    if "VisionAccessBlockedError" in kinds:
        return ("bedrock_blocked", "Bedrock vision is unavailable: ValidationException: Operation not allowed", False)
    if kinds & {"MediaBinaryNotFoundError", "VisionConfigurationError", "S3ConfigurationError"}:
        return ("processing_configuration", "A required processing service is not configured", False)
    if kinds & {"VisionQuotaExhaustedError", "ExternalConsentRequired"}:
        return ("provider_quota_exhausted" if "VisionQuotaExhaustedError" in kinds else "external_consent_required",
                "The selected inference provider is unavailable or was not authorized. No paid fallback was attempted.", False)
    if kinds & {"AudioInputError", "AudioDurationLimitError", "MediaProcessingError", "VisionInputError", "ValueError"}:
        return ("invalid_media", "The video could not provide supported cooking evidence", False)
    if outcome.failures:
        return ("evidence_processing_failed", "Speech or visual evidence processing failed", True)
    return None


class Workflow:
    def __init__(
        self, storage: S3Storage, table: DynamoTable, orchestrator: ProcessingOrchestrator,
        extractor: ExtractionService, *, slots: int = 1, config: Settings | None = None,
    ) -> None:
        self.storage = storage
        self.table = table
        self.orchestrator = orchestrator
        self.extractor = extractor
        self.config = config or settings
        self._slots = BoundedSemaphore(slots)

    def owner(self, identity: str) -> OwnerStorage:
        return OwnerStorage(identity, table=self.table, s3=self.storage)

    def initialize_upload(
        self, actor: str, filename: str, content_type: str, size_bytes: int, *, sha256: str | None,
    ) -> dict:
        if size_bytes > 5_000_000_000:
            raise VideoTooLargeError("Video exceeds the 5 GB upload confirmation limit")
        source_id = str(uuid4())
        upload = self.storage.generate_presigned_video_post(source_id, filename, content_type, size_bytes, sha256=sha256)
        intent = UploadIntent(
            staging_key=upload["fields"]["key"], original_key=generate_original_video_key(source_id, filename),
            content_type=content_type, size_bytes=size_bytes, sha256=sha256.lower() if sha256 else None,
        )
        owner = self.owner(actor)
        self.table.commit(self.table.put({
            "PK": owner.pk, "SK": f"UPLOAD#{token(source_id)}", "intent": intent.model_dump_json(),
        }))
        return {
            "source_video_id": source_id, "object_key": intent.staging_key, "url": upload["url"],
            "fields": upload["fields"], "expires_in_seconds": self.storage.url_expiration_seconds,
        }

    def confirm_upload(self, actor: str, source_id: str) -> StoredProcessingJob:
        owner = self.owner(actor)
        jobs = DynamoProcessingJobRepository(owner)
        existing = jobs.get(source_id)
        if existing is not None:
            return existing
        item = self.table.get(owner.pk, f"UPLOAD#{token(source_id)}")
        if item is None:
            raise KeyError("Upload not found")
        intent = UploadIntent.model_validate_json(item["intent"])
        sealed = self.storage.head_object(intent.original_key)
        if sealed is None:
            staging = self.storage.head_object(intent.staging_key)
            if staging is None:
                raise WorkflowConflict("Upload the video to S3 before confirming it")
            intent.verify(source_id, staging)
            if not staging.etag:
                raise S3StorageError("The upload has no S3 entity tag")
            try:
                self.storage.copy_uploaded_video(intent.staging_key, intent.original_key, etag=staging.etag)
            except InvalidVideoUpload:
                # A concurrent confirmation may already have sealed the same intent.
                sealed = self.storage.head_object(intent.original_key)
                if sealed is None:
                    raise
            else:
                sealed = self.storage.head_object(intent.original_key)
                if sealed is None:
                    raise S3StorageError("The sealed upload could not be verified")
        intent.verify(source_id, sealed)
        owner.register_source(source_id, intent.original_key)
        when = _now()
        try:
            return jobs.save(ProcessingJob(id=source_id, source_video_id=source_id, created_at=when, updated_at=when))
        except PersistenceConflict:
            existing = jobs.get(source_id)
            if existing is None:
                raise
            return existing

    @staticmethod
    def _extraction_retry_candidate(current: StoredProcessingJob) -> bool:
        job = current.job
        return (job.status == Status.FAILED and job.error_code in {"partial", "invalid_output", "validation_blocked"}
                and job.attempt < MAX_JOB_ATTEMPTS and current.outcome_artifact is not None
                and current.extraction_artifact is not None and current.evidence_job is not None
                and current.evidence_job.status == Status.COMPLETED)

    def extraction_retry_available(self, current: StoredProcessingJob, owner: OwnerStorage) -> bool:
        if not self._extraction_retry_candidate(current):
            return False
        drafts = DynamoClarificationRepository(owner)
        draft = drafts.load(current.job.id)
        if not drafts.can_recover_extraction(draft):
            return False
        outcome = DynamoProcessingJobRepository(owner).get_outcome(current.job.id)
        return bool(outcome and not outcome.failures and outcome.job.status == Status.COMPLETED)

    def retry_view(self, current: StoredProcessingJob, owner: OwnerStorage) -> StoredProcessingJob:
        # Legacy failed partial/actionless jobs were persisted with retryable=False. Project
        # eligibility without mutating their history or starting any inference.
        if current.job.status == Status.FAILED and current.job.error_code in {"partial", "invalid_output", "validation_blocked"}:
            return current.model_copy(update={"job": current.job.model_copy(update={
                "retryable": self.extraction_retry_available(current, owner),
            })})
        return current

    def claim(
        self, jobs: DynamoProcessingJobRepository, job_id: str, *, retry: bool,
        external_ai_consent: bool = False,
    ) -> tuple[StoredProcessingJob, bool]:
        current = jobs.get(job_id)
        if current is None:
            raise KeyError("Processing job not found")
        job = current.job
        extraction_only = self.extraction_retry_available(current, jobs._owner)
        can_retry = extraction_only if job.error_code in {"partial", "invalid_output", "validation_blocked"} else job.retryable
        if job.status == Status.FAILED and (not retry or not can_retry):
            raise WorkflowConflict("This job requires an explicit retry or has no retries available")
        if job.status not in {Status.QUEUED, Status.FAILED}:
            return current, False
        if self.config.ai_provider == "gemini" and not external_ai_consent:
            raise WorkflowConflict("Explicit Google Gemini processing consent is required before this job can start")
        if not self._slots.acquire(blocking=False):
            # The first request may have claimed the same job just before this one acquired its snapshot.
            latest = jobs.get(job_id)
            if latest is not None and latest.version != current.version:
                return latest, False
            raise WorkerBusy("Processing is busy. Try starting the job again shortly.")
        try:
            claimed = self._checkpoint(
                jobs, current, Stage.EXTRACTING if extraction_only else Stage.PREPROCESSING,
                85 if extraction_only else 0, status=Status.RUNNING,
                attempt=job.attempt + 1, claim_id=str(uuid4()), retryable=False, error_code=None, error_message=None,
                **({
                    "external_ai_consent": True,
                    "external_ai_consent_provider": "gemini",
                    "external_ai_consent_model": self.config.gemini_model,
                    "external_ai_consent_at": _now(),
                } if self.config.ai_provider == "gemini" else {}),
            )
        except PersistenceConflict:
            self._slots.release()
            winner = jobs.get(job_id)
            if winner is None or winner.version == current.version:
                raise
            return winner, False
        except Exception:
            self._slots.release()
            raise
        return claimed, True

    @staticmethod
    def _job(current: StoredProcessingJob, stage: Stage, progress: int, **updates) -> ProcessingJob:
        values = current.job.model_dump()
        values.update(stage=stage, progress_percent=progress, updated_at=max(current.job.updated_at, _now()), **updates)
        return ProcessingJob.model_validate(values)

    @classmethod
    def _checkpoint(
        cls, jobs: DynamoProcessingJobRepository, current: StoredProcessingJob, stage: Stage, progress: int, **updates,
    ) -> StoredProcessingJob:
        return jobs.save(cls._job(current, stage, progress, **updates), expected_version=current.version)

    def run_claimed(self, actor: str, current: StoredProcessingJob) -> None:
        """Run after the HTTP response has been sent. Only the CAS winner reaches this method."""
        owner = self.owner(actor)
        jobs = DynamoProcessingJobRepository(owner)
        job_id = current.job.id
        extraction_only = current.job.stage == Stage.EXTRACTING and current.job.attempt > 1
        external_ai_consent = (
            self.config.ai_provider == "gemini"
            and current.job.external_ai_consent
            and current.job.external_ai_consent_provider == "gemini"
            and current.job.external_ai_consent_model == self.config.gemini_model
            and current.job.external_ai_consent_at is not None
        )

        def track(job: ProcessingJob) -> None:
            nonlocal current
            if job.stage == current.job.stage and job.progress_percent == current.job.progress_percent:
                return
            current = self._checkpoint(jobs, current, job.stage, job.progress_percent)

        try:
            original = owner.original_key(current.job.source_video_id)
            evidence = jobs.get_outcome(job_id)
            if extraction_only and (evidence is None or evidence.failures or evidence.job.status != Status.COMPLETED):
                self._fail(jobs, current, "saved_evidence_unavailable", "Saved evidence is incomplete; extraction-only recovery was stopped.", False)
                return
            if evidence is None or evidence.failures:
                seed = self._job(current, Stage.QUEUED, 0, status=Status.QUEUED)
                evidence = self.orchestrator.run(seed, original, on_stage=track, external_ai_consent=external_ai_consent)
                current = jobs.record_evidence(evidence, current.job, expected_version=current.version)

            upstream = _evidence_failure(evidence)
            extraction = jobs.get_extraction(job_id)
            if extraction_only or extraction is None or extraction.processing_failures != evidence.failures or extraction.status not in {"draft", "insufficient_evidence"}:
                current = self._checkpoint(jobs, current, Stage.EXTRACTING, 85)
                prior = extraction if extraction_only else None
                extraction = self.extractor.extract(
                    evidence, external_ai_consent=external_ai_consent,
                    **({"prior_extraction": prior} if prior is not None else {}),
                )
                if (prior is not None and extraction.status == "draft" and extraction.claims
                        and not any(claim.kind == "action" for claim in extraction.claims)):
                    try:
                        extraction = supplement_actions(evidence, extraction, prior)
                    except ValueError:
                        pass  # Leave actionless output blocked by TacitVerify.
                current = jobs.save_extraction(current.job, extraction, expected_version=current.version)

            failure = upstream
            if failure is None and extraction.status != "draft":
                if extraction.status == "bedrock_blocked":
                    failure = ("bedrock_blocked", "Bedrock extraction is unavailable: ValidationException: Operation not allowed", False)
                elif extraction.status == "quota_exhausted":
                    failure = ("provider_quota_exhausted", "The selected inference provider quota is exhausted. No paid fallback was attempted.", False)
                elif extraction.status == "external_consent_required":
                    failure = ("external_consent_required", "Explicit consent is required before evidence is sent to an external provider.", False)
                else:
                    failure = (
                        extraction.status, extraction.issue or "Extraction did not return usable evidence",
                        extraction.status == "model_unavailable" or (
                            extraction.status in {"partial", "invalid_output"} and evidence.job.status == Status.COMPLETED
                            and not evidence.failures),
                    )

            retryable = failure is not None and failure[2] and current.job.attempt < MAX_JOB_ATTEMPTS
            if failure is None or not retryable or extraction.status in {"partial", "invalid_output"}:
                current = self._checkpoint(jobs, current, Stage.VALIDATING, 95)
                drafts = DynamoClarificationRepository(owner)
                draft = drafts.get_current_revision(job_id)
                if draft is None:
                    service = ClarificationService(
                        drafts, authorize=lambda who, recipe, operation: who == actor and recipe == job_id and operation == "create",
                    )
                    draft = service.create_draft(job_id, extraction, actor_id=actor).current_revision
                elif extraction_only and failure is None:
                    recovered = drafts.recover_extraction(current)
                    if recovered is None:
                        failure = ("validation_blocked", "Recovery still has blocking validation issues; the previous draft was preserved.", False)
                    else:
                        draft = recovered
                if failure is None and draft.validation.status not in {TacitVerifyStatus.PASSED, TacitVerifyStatus.REQUIRES_CLARIFICATION}:
                    failure = ("validation_blocked", "The draft has blocking validation issues", False)
            if failure:
                self._fail(jobs, current, *failure)
            elif draft.ready_for_publication_review:
                self._checkpoint(jobs, current, Stage.COMPLETED, 100, status=Status.COMPLETED)
            else:
                self._checkpoint(jobs, current, Stage.AWAITING_CLARIFICATION, 100, status=Status.AWAITING_CLARIFICATION)
        except Exception as exc:
            logger.error("Recipe processing stopped for %s (%s)", job_id, type(exc).__name__)
            try:
                self._fail(jobs, current, "pipeline_interrupted", "Processing stopped before finalizing the draft",
                           isinstance(exc, (PersistenceError, S3StorageError)))
            except (PersistenceError, S3StorageError, PermissionError):
                logger.error("Could not record processing failure for %s", job_id)
        finally:
            self._slots.release()

    def _fail(
        self, jobs: DynamoProcessingJobRepository, current: StoredProcessingJob, code: str, message: str, retryable: bool,
    ) -> None:
        self._checkpoint(
            jobs, current, Stage.FAILED, current.job.progress_percent, status=Status.FAILED,
            error_code=code, error_message=message, retryable=retryable and current.job.attempt < MAX_JOB_ATTEMPTS,
        )


@lru_cache
def get_workflow() -> Workflow:
    storage = get_s3_storage()
    return Workflow(storage, DynamoTable(), ProcessingOrchestrator(storage=storage, config=settings), ExtractionService(config=ExtractionConfig(require_actions=True)),
                    slots=settings.api_processing_slots, config=settings)


Pipeline = Annotated[Workflow, Depends(get_workflow)]
