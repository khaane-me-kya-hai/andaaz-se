"""Coordinate existing media, evidence, extraction, graph and validation modules."""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Callable

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import Field

from app.core.config import settings
from app.processing.alignment import align_results
from app.processing.clarification import (
    ClarificationSession, TrustedIdentityContext, apply_approved_corrections,
    create_clarification_session,
)
from app.processing.evidence import EvidenceRetrievalConfig, run_adaptive_retrieval
from app.processing.extraction import ExtractionConfig, StrandsExtractionService
from app.processing.graph import build_cookgraph
from app.processing.media import MediaProcessingError, PreprocessingResult, preprocess_video
from app.processing.sampling import SamplingConfig, SamplingResult, sample_video
from app.processing.transcription import (
    AudioInputError, TranscriptionService, TranscriptionTimeoutError, TranscriptionJobFailedError,
)
from app.processing.verification import verify_draft
from app.processing.vision import VisionAccessBlockedError, VisionService
from app.schemas import (
    ContractModel, ProcessingJob, ProcessingJobStatus, ProcessingStage,
    RecipeValidationStatus,
)
from app.storage.keys import VIDEO_EXTENSIONS, validate_s3_key
from app.storage.dynamodb import PersistenceConflict
from app.storage.s3 import S3Storage

from .models import (
    ProcessingArtifacts, ProcessingError, ProcessingRun, ProcessingStageEvent, ProcessingUsage,
)
from .repository import InMemoryProcessingRepository, ProcessingRepository, make_idempotency_key


class OrchestrationConfig(ContractModel):
    transcription_language: str = "auto"
    sampling: SamplingConfig = SamplingConfig()
    retrieval: EvidenceRetrievalConfig = EvidenceRetrievalConfig()
    extraction: ExtractionConfig = ExtractionConfig()
    max_job_attempts: int = Field(default=2, ge=1, le=2)

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()


class ProcessingServiceError(RuntimeError):
    """A requested job operation cannot be performed in its current state."""


class IdempotencyConflictError(ProcessingServiceError):
    """A deterministic job key is already associated with another input."""


class ProcessingWorkerBusyError(ProcessingServiceError):
    """The configured worker limit has been reached."""


class _RecordedStageFailure(ProcessingServiceError):
    def __init__(self, failure: ProcessingError) -> None:
        super().__init__(failure.message)
        self.failure = failure


class ProcessingOrchestrator:
    """Synchronous, checkpointed orchestration with bounded parallel stages."""

    def __init__(
        self,
        storage: S3Storage,
        *,
        repository: ProcessingRepository | None = None,
        config: OrchestrationConfig | None = None,
        transcriber_factory: Callable[[], TranscriptionService] | None = None,
        vision_factory: Callable[[], VisionService] | None = None,
        extractor_factory: Callable[[], StrandsExtractionService] | None = None,
        preprocess: Callable[..., PreprocessingResult] = preprocess_video,
        sampler: Callable[..., SamplingResult] = sample_video,
        workspace_root: str | Path | None = None,
        worker_concurrency: int = 2,
    ) -> None:
        if worker_concurrency < 1:
            raise ValueError("worker_concurrency must be positive")
        self.storage = storage
        self.repository = repository or InMemoryProcessingRepository()
        self.config = config or OrchestrationConfig()
        self._transcriber_factory = transcriber_factory or (
            lambda: TranscriptionService(storage=storage, config=settings)
        )
        self._vision_factory = vision_factory or (lambda: VisionService(storage=storage, config=settings))
        self._extractor_factory = extractor_factory or (
            lambda: StrandsExtractionService(config=settings, limits=self.config.extraction)
        )
        self._preprocess = preprocess
        self._sampler = sampler
        self._workspace_root = Path(workspace_root) if workspace_root is not None else None
        self._workers = BoundedSemaphore(worker_concurrency)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _validate_source(source_video_id: str, source_key: str) -> str:
        key = validate_s3_key(source_key)
        path = PurePosixPath(key)
        if (
            len(path.parts) != 4
            or path.parts[0] != "videos"
            or path.parts[1] != source_video_id
            or path.stem != "original"
            or path.suffix.lower() not in VIDEO_EXTENSIONS
        ):
            raise ValueError("source_key must identify this video's private original object")
        return key

    def create_processing_job(
        self, source_video_id: str, source_key: str, *, owner_id: str,
    ) -> ProcessingJob:
        """Create or return the owner-scoped idempotent queued job."""
        key = self._validate_source(source_video_id, source_key)
        fingerprint = self.config.fingerprint()
        idem = make_idempotency_key(owner_id, key, fingerprint)
        job_id = "job-" + idem[:32]
        now = self._now()
        run = ProcessingRun(
            job=ProcessingJob(
                id=job_id, source_video_id=source_video_id, created_at=now, updated_at=now,
            ),
            owner_id=owner_id,
            idempotency_key=idem,
            config_fingerprint=fingerprint,
            artifacts=ProcessingArtifacts(source_video_id=source_video_id, source_key=key),
            usage=ProcessingUsage(
                transcription_duration_limit_seconds=settings.aws_transcribe_max_audio_duration_seconds,
                frame_budget=self.config.retrieval.total_frame_budget,
                inference_request_budget=self.config.retrieval.total_inference_request_budget,
                retrieval_attempt_limit=self.config.retrieval.max_attempts,
                extraction_turn_limit=self.config.extraction.max_invocations,
                extraction_token_budget=self.config.extraction.max_total_tokens,
            ),
        )
        try:
            stored, _ = self.repository.create(run)
        except ValueError as exc:
            raise IdempotencyConflictError("The idempotency key is bound to a different processing request") from exc
        return stored.job

    def get_job_status(self, job_id: str, *, owner_id: str) -> ProcessingJob:
        run = self._get_owned(job_id, owner_id)
        return run.job

    def get_processing_artifacts(self, job_id: str, *, owner_id: str) -> ProcessingRun:
        """Return job outputs only to their owner-scoped caller."""
        return self._get_owned(job_id, owner_id)

    def _get_owned(self, job_id: str, owner_id: str) -> ProcessingRun:
        run = self.repository.get(job_id, owner_id=owner_id)
        if run is None:
            raise KeyError("Processing job not found")
        if run.owner_id != owner_id:
            raise PermissionError("Processing job is not available to this owner")
        return run

    def start_processing(
        self, job_id: str, *, identity: TrustedIdentityContext,
    ) -> ProcessingJob:
        """Start a queued job. Identity must come from a future authenticated API caller."""
        run = self._get_owned(job_id, identity.actor_id)
        if identity.role.value != "owner":
            raise PermissionError("Only the authorized owner can start processing")
        if run.job.status not in {ProcessingJobStatus.QUEUED, ProcessingJobStatus.FAILED}:
            return run.job
        if run.job.status == ProcessingJobStatus.FAILED:
            raise ProcessingServiceError("Use retry_failed_job for a failed job")
        if not self._workers.acquire(blocking=False):
            raise ProcessingWorkerBusyError("Processing worker capacity is full")
        try:
            run.job = run.job.model_copy(update={
                "status": ProcessingJobStatus.RUNNING,
                "stage": ProcessingStage.QUEUED,
                "progress_percent": 0,
                "attempt": run.job.attempt + 1,
                "retryable": False,
                "error_code": None,
                "error_message": None,
                "updated_at": self._now(),
            })
            run = self.repository.save(run)
            return self._execute(run, identity)
        finally:
            self._workers.release()

    def retry_failed_job(
        self, job_id: str, *, identity: TrustedIdentityContext,
    ) -> ProcessingJob:
        run = self._get_owned(job_id, identity.actor_id)
        if identity.role.value != "owner":
            raise PermissionError("Only the authorized owner can retry processing")
        if run.job.status != ProcessingJobStatus.FAILED or not run.job.retryable:
            raise ProcessingServiceError("This processing failure is not retryable")
        if run.job.attempt >= self.config.max_job_attempts:
            raise ProcessingServiceError("The bounded job retry limit has been reached")
        if not self._workers.acquire(blocking=False):
            raise ProcessingWorkerBusyError("Processing worker capacity is full")
        try:
            run.job = run.job.model_copy(update={
                "status": ProcessingJobStatus.RUNNING,
                "stage": ProcessingStage.QUEUED,
                "progress_percent": 0,
                "attempt": run.job.attempt + 1,
                "retryable": False,
                "error_code": None,
                "error_message": None,
                "updated_at": self._now(),
            })
            run = self.repository.save(run)
            return self._execute(run, identity)
        finally:
            self._workers.release()

    def _persist(self, run: ProcessingRun) -> ProcessingRun:
        run.job = run.job.model_copy(update={
            "updated_at": max(run.job.updated_at, self._now()),
            "stage_history": list(run.stage_history),
        })
        return self.repository.save(run)

    def _stage(self, run: ProcessingRun, stage: ProcessingStage, progress: int) -> ProcessingRun:
        now = self._now()
        if run.stage_history and run.stage_history[-1].status == "running":
            run.stage_history[-1] = run.stage_history[-1].model_copy(
                update={"status": "completed", "completed_at": now}
            )
        run.stage_history.append(ProcessingStageEvent(
            stage=stage, status="running", started_at=now, progress_percent=progress,
        ))
        run.job = run.job.model_copy(update={
            "stage": stage, "progress_percent": progress, "status": ProcessingJobStatus.RUNNING,
            "updated_at": now,
        })
        return self._persist(run)

    def _stage_done(self, run: ProcessingRun, stage: ProcessingStage) -> ProcessingRun:
        now = self._now()
        if run.stage_history and run.stage_history[-1].stage == stage:
            run.stage_history[-1] = run.stage_history[-1].model_copy(
                update={"status": "completed", "completed_at": now}
            )
        return self._persist(run)

    def _execute(self, run: ProcessingRun, identity: TrustedIdentityContext) -> ProcessingJob:
        try:
            run = self._stage(run, ProcessingStage.PREPROCESSING, 5)
            with TemporaryDirectory(prefix="andaaz-processing-", dir=self._workspace_root) as temp:
                workspace = Path(temp)
                source_name = PurePosixPath(run.artifacts.source_key).name
                video_path = self.storage.download_file(run.artifacts.source_key, workspace / source_name)
                video_path = Path(video_path)
                if not video_path.is_file() or video_path.stat().st_size == 0:
                    raise MediaProcessingError("The original video download is missing or empty")
                if video_path.stat().st_size > settings.aws_s3_max_video_upload_bytes:
                    raise MediaProcessingError("The original video exceeds the configured upload-size limit")
                restore = getattr(self.repository, "restore_for_workspace", None)
                if callable(restore):
                    run = restore(run, workspace, original_video_path=video_path)
                preprocessed = self._preprocess(
                    run.job.source_video_id, video_path, workspace / "media",
                )
                if (preprocessed.source_video_id != run.job.source_video_id
                        or preprocessed.video_metadata.duration_seconds <= 0):
                    raise ValueError("Preprocessing returned invalid source identity or duration")
                run.artifacts = run.artifacts.model_copy(update={"preprocessing": preprocessed})
                run.usage = run.usage.model_copy(update={
                    "source_duration_seconds": preprocessed.video_metadata.duration_seconds,
                })
                run = self._stage_done(self._persist(run), ProcessingStage.PREPROCESSING)
                run = self._parallel_speech_and_sampling(run, video_path, workspace)

                if run.artifacts.vision is None:
                    run = self._stage(run, ProcessingStage.ANALYZING_VISUALS, 45)
                    vision_service = self._vision_factory()
                    sampling = run.artifacts.sampling
                    if sampling is None:
                        raise ProcessingServiceError("Sampling result is missing")
                    vision_result = vision_service.analyze_sampling_result(sampling, persist_evidence=True)
                    if vision_result.source_video_id != run.job.source_video_id:
                        raise ValueError("Vision result belongs to a different source video")
                    run.artifacts = run.artifacts.model_copy(update={"vision": vision_result})
                    run.usage = run.usage.model_copy(update={
                        "visual_inference_requests": vision_result.request_count,
                        "visual_input_tokens": vision_result.input_tokens or 0,
                        "visual_output_tokens": vision_result.output_tokens or 0,
                        "vision_cache_hit": vision_result.cache_hit,
                    })
                    run = self._stage_done(self._persist(run), ProcessingStage.ANALYZING_VISUALS)
                else:
                    vision_service = self._vision_factory()

                if run.artifacts.alignment is None:
                    run = self._stage(run, ProcessingStage.ALIGNING, 60)
                    if run.artifacts.transcription is None or run.artifacts.vision is None:
                        raise ProcessingServiceError("Transcription and vision are required for RecipeAlign")
                    aligned = align_results(run.artifacts.transcription, run.artifacts.vision)
                    run.artifacts = run.artifacts.model_copy(update={"alignment": aligned})
                    run = self._stage_done(self._persist(run), ProcessingStage.ALIGNING)

                if run.artifacts.retrieval is None:
                    run = self._stage(run, ProcessingStage.RETRIEVING_EVIDENCE, 70)
                    assert run.artifacts.sampling and run.artifacts.transcription
                    assert run.artifacts.vision and run.artifacts.alignment
                    retrieved = run_adaptive_retrieval(
                        video_path, workspace / "frames", preprocessed.video_metadata.duration_seconds,
                        run.artifacts.transcription, run.artifacts.sampling, run.artifacts.vision,
                        vision_service, alignment=run.artifacts.alignment,
                        config=self.config.retrieval,
                    )
                    run.artifacts = run.artifacts.model_copy(update={
                        "retrieval": retrieved, "alignment": retrieved.alignment,
                        "vision": retrieved.vision,
                    })
                    initial_frames = len(run.artifacts.sampling.frames)
                    total_frames = retrieved.frames_used
                    run.usage = run.usage.model_copy(update={
                        "initial_frames": initial_frames,
                        "additional_retrieval_frames": max(0, total_frames - initial_frames),
                        "total_frames": total_frames,
                        "visual_inference_requests": retrieved.inference_requests_used,
                        "visual_input_tokens": retrieved.vision.input_tokens or 0,
                        "visual_output_tokens": retrieved.vision.output_tokens or 0,
                    })
                    run = self._stage_done(self._persist(run), ProcessingStage.RETRIEVING_EVIDENCE)
                    if retrieved.status == "bedrock_blocked":
                        raise VisionAccessBlockedError("ValidationException: Operation not allowed")
                else:
                    vision_service = self._vision_factory()

                if run.artifacts.extraction is None:
                    run = self._stage(run, ProcessingStage.EXTRACTING, 82)
                    assert run.artifacts.transcription and run.artifacts.vision and run.artifacts.alignment
                    extracted = self._extractor_factory().extract(
                        run.artifacts.transcription, run.artifacts.vision, run.artifacts.alignment,
                        retrieval=run.artifacts.retrieval,
                    )
                    run.artifacts = run.artifacts.model_copy(update={"extraction": extracted})
                    run.usage = run.usage.model_copy(update={
                        "extraction_invocations": extracted.model_invocations,
                        "extraction_input_tokens": extracted.input_tokens,
                        "extraction_output_tokens": extracted.output_tokens,
                        "extraction_cache_hit": extracted.cache_hit,
                    })
                    run = self._stage_done(self._persist(run), ProcessingStage.EXTRACTING)

                if run.artifacts.graph is None:
                    run = self._stage(run, ProcessingStage.BUILDING_GRAPH, 89)
                    assert run.artifacts.extraction
                    graph = build_cookgraph(run.artifacts.extraction.draft)
                    run.artifacts = run.artifacts.model_copy(update={"graph": graph})
                    run = self._stage_done(self._persist(run), ProcessingStage.BUILDING_GRAPH)

                if run.artifacts.verification is None:
                    run = self._stage(run, ProcessingStage.VALIDATING, 94)
                    assert run.artifacts.extraction and run.artifacts.graph
                    verification = verify_draft(
                        run.artifacts.extraction.draft, run.artifacts.graph,
                        video_duration_seconds=preprocessed.video_metadata.duration_seconds,
                    )
                    run.artifacts = run.artifacts.model_copy(update={"verification": verification})
                    run = self._stage_done(self._persist(run), ProcessingStage.VALIDATING)

                if run.artifacts.verification.status == RecipeValidationStatus.VALIDATED:
                    run.job = run.job.model_copy(update={
                        "status": ProcessingJobStatus.COMPLETED, "stage": ProcessingStage.COMPLETED,
                        "progress_percent": 100, "validation_status": run.artifacts.verification.status.value,
                        "retryable": False, "error_code": None, "error_message": None,
                    })
                    self._append_terminal(run, ProcessingStage.COMPLETED, "completed", 100)
                elif run.artifacts.verification.status == RecipeValidationStatus.REJECTED:
                    return self._fail(run, ProcessingStage.VALIDATING, "validation_rejected",
                                      "TacitVerify rejected evidence integrity", False)
                else:
                    run = self._stage(run, ProcessingStage.AWAITING_CLARIFICATION, 96)
                    clarification = create_clarification_session(
                        run.artifacts.extraction.draft, run.artifacts.verification,
                        run.artifacts.graph, identity=identity,
                    )
                    run.artifacts = run.artifacts.model_copy(update={"clarification": clarification})
                    run.job = run.job.model_copy(update={
                        "status": ProcessingJobStatus.AWAITING_CLARIFICATION,
                        "stage": ProcessingStage.AWAITING_CLARIFICATION,
                        "progress_percent": 96,
                        "validation_status": run.artifacts.verification.status.value,
                        "retryable": False,
                    })
                    self._append_terminal(run, ProcessingStage.AWAITING_CLARIFICATION, "awaiting_clarification", 96)
            return self._persist(run).job
        except Exception as exc:
            latest = self.repository.get(run.job.id, owner_id=run.owner_id)
            if isinstance(exc, PersistenceConflict) and latest is not None:
                return latest.job
            if latest is not None:
                run = latest
            if isinstance(exc, _RecordedStageFailure):
                failure = exc.failure
                return self._fail(run, failure.stage, failure.code, failure.message, failure.retryable)
            code, message, retryable = self._failure(run.job.stage, exc)
            return self._fail(run, run.job.stage, code, message, retryable)

    def _parallel_speech_and_sampling(self, run: ProcessingRun, video_path: Path, workspace: Path) -> ProcessingRun:
        preprocessed = run.artifacts.preprocessing
        if preprocessed is None:
            raise ProcessingServiceError("Media preprocessing result is missing")
        sampling = run.artifacts.sampling
        transcription = run.artifacts.transcription
        sample_is_usable = sampling is not None and all(Path(frame.frame_path).is_file() for frame in sampling.frames)
        if not sample_is_usable:
            sampling = None
        errors_before = len(run.errors)
        if transcription is None:
            run = self._parallel_stage_start(run, ProcessingStage.TRANSCRIBING, 30)
        if sampling is None:
            run = self._parallel_stage_start(run, ProcessingStage.SAMPLING, 36)
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="andaaz-preprocess") as pool:
            speech_future = None
            sample_future = None
            if transcription is None:
                if preprocessed.audio_path is None:
                    raise AudioInputError("The source video has no audio stream to transcribe")
                speech_future = pool.submit(
                    self._transcriber_factory().transcribe_audio,
                    preprocessed.audio_path, run.job.source_video_id,
                    language=self.config.transcription_language,
                )
            if sampling is None:
                vision_service = self._vision_factory()
                sample_config = self._sampling_budget(vision_service)
                sample_future = pool.submit(
                    self._sampler, video_path, run.job.source_video_id, workspace / "frames",
                    config=sample_config,
                )
            if speech_future is not None:
                try:
                    value = speech_future.result()
                    if value.source_video_id != run.job.source_video_id:
                        raise ValueError("Transcription returned a different source video ID")
                    run.artifacts = run.artifacts.model_copy(update={"transcription": value})
                    run.usage = run.usage.model_copy(update={"transcription_cache_hit": value.cache_hit})
                    run = self._parallel_stage_done(self._persist(run), ProcessingStage.TRANSCRIBING)
                except Exception as exc:
                    run = self._record_error(run, ProcessingStage.TRANSCRIBING, exc)
            if sample_future is not None:
                try:
                    value = sample_future.result()
                    if value.source_video_id != run.job.source_video_id:
                        raise ValueError("Sampling returned a different source video ID")
                    run.artifacts = run.artifacts.model_copy(update={"sampling": value})
                    run.usage = run.usage.model_copy(update={
                        "initial_frames": len(value.frames), "total_frames": len(value.frames),
                        "sampling_cache_hit": value.statistics.cache_hit,
                    })
                    run = self._parallel_stage_done(self._persist(run), ProcessingStage.SAMPLING)
                except Exception as exc:
                    run = self._record_error(run, ProcessingStage.SAMPLING, exc)
        if len(run.errors) > errors_before:
            raise _RecordedStageFailure(run.errors[-1])
        return run

    def _parallel_stage_start(self, run: ProcessingRun, stage: ProcessingStage, progress: int) -> ProcessingRun:
        now = self._now()
        run.stage_history.append(ProcessingStageEvent(
            stage=stage, status="running", started_at=now, progress_percent=progress,
        ))
        run.job = run.job.model_copy(update={"stage": stage, "progress_percent": progress, "updated_at": now})
        return self._persist(run)

    def _parallel_stage_done(self, run: ProcessingRun, stage: ProcessingStage) -> ProcessingRun:
        now = self._now()
        for index in range(len(run.stage_history) - 1, -1, -1):
            event = run.stage_history[index]
            if event.stage == stage and event.status == "running":
                run.stage_history[index] = event.model_copy(update={"status": "completed", "completed_at": now})
                break
        return self._persist(run)

    def _sampling_budget(self, vision: VisionService) -> SamplingConfig:
        request_ceiling = min(self.config.retrieval.total_inference_request_budget, vision.max_requests)
        batches = request_ceiling // max(1, vision.max_retries + 1)
        initial_batches = max(1, batches - self.config.retrieval.max_attempts)
        available_frames = min(self.config.retrieval.total_frame_budget, vision.max_frames)
        initial_frames = min(
            self.config.sampling.frame_budget,
            max(1, available_frames - self.config.retrieval.max_attempts),
            initial_batches * vision.batch_size,
        )
        return self.config.sampling.model_copy(update={"frame_budget": initial_frames})

    def _record_error(self, run: ProcessingRun, stage: ProcessingStage, exc: Exception) -> ProcessingRun:
        code, message, retryable = self._failure(stage, exc)
        run.errors.append(ProcessingError(stage=stage, code=code, message=message, retryable=retryable))
        return self._persist(run)

    @staticmethod
    def _failure(stage: ProcessingStage, exc: Exception) -> tuple[str, str, bool]:
        if isinstance(exc, _RecordedStageFailure):
            return exc.failure.code, exc.failure.message, exc.failure.retryable
        kind = type(exc).__name__
        message = str(exc).strip() or kind
        if kind in {"VisionAccessBlockedError", "ExtractionAccessBlockedError"} or "Operation not allowed" in message:
            return "bedrock_blocked", "ValidationException: Operation not allowed", False
        if isinstance(exc, (AudioInputError, MediaProcessingError, ValueError)):
            return "invalid_media", message[:500], False
        if isinstance(exc, (TranscriptionTimeoutError, TranscriptionJobFailedError)):
            return "transcription_unavailable", message[:500], True
        if isinstance(exc, ClientError):
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"Throttling", "ThrottlingException", "RequestTimeout", "RequestTimeoutException",
                        "ServiceUnavailable", "InternalFailure", "SlowDown", "500", "503"}:
                return f"{stage.value}_temporarily_unavailable", message[:500], True
        if isinstance(exc, BotoCoreError):
            return f"{stage.value}_temporarily_unavailable", message[:500], True
        return f"{stage.value}_failed", message[:500], False

    def _append_terminal(
        self, run: ProcessingRun, stage: ProcessingStage, status: str, progress: int,
        *, error_code: str | None = None, error_message: str | None = None,
    ) -> None:
        now = self._now()
        if run.stage_history and run.stage_history[-1].status == "running":
            run.stage_history[-1] = run.stage_history[-1].model_copy(update={
                "status": "failed" if status == "failed" else "completed",
                "completed_at": now,
                "error_code": error_code,
                "error_message": error_message,
            })
        run.stage_history.append(ProcessingStageEvent(
            stage=stage, status=status, started_at=now, completed_at=now, progress_percent=progress,
            error_code=error_code, error_message=error_message,
        ))

    def _fail(self, run: ProcessingRun, stage: ProcessingStage, code: str, message: str, retryable: bool) -> ProcessingJob:
        retryable = retryable and run.job.attempt < self.config.max_job_attempts
        now = self._now()
        if not run.errors or (
            run.errors[-1].stage != stage or run.errors[-1].code != code or run.errors[-1].message != message[:500]
        ):
            run.errors.append(ProcessingError(stage=stage, code=code, message=message[:500], retryable=retryable))
        run.job = run.job.model_copy(update={
            "status": ProcessingJobStatus.FAILED, "stage": ProcessingStage.FAILED,
            "error_code": code, "error_message": message[:500], "retryable": retryable,
            "updated_at": now,
        })
        self._append_terminal(
            run, ProcessingStage.FAILED, "failed", run.job.progress_percent,
            error_code=code, error_message=message[:500],
        )
        self._persist(run)
        return run.job

    def resume_after_clarification(
        self,
        job_id: str,
        session: ClarificationSession,
        *,
        identity: TrustedIdentityContext,
        expected_session_version: int,
    ) -> ProcessingJob:
        """Apply separately approved answers and revalidate without rerunning inference."""
        run = self._get_owned(job_id, identity.actor_id)
        if identity.role.value != "owner":
            raise PermissionError("The authorized recipe owner must apply approved corrections")
        if run.job.status != ProcessingJobStatus.AWAITING_CLARIFICATION:
            raise ProcessingServiceError("The job is not awaiting clarification")
        if run.artifacts.clarification is None or run.artifacts.verification is None:
            raise ProcessingServiceError("Clarification checkpoint is missing")
        stored_session = run.artifacts.clarification
        if session.id != stored_session.id:
            raise PermissionError("Clarification session does not belong to this processing job")
        if session.workflow_version != expected_session_version:
            raise ProcessingServiceError("Clarification session version is stale")
        if (
            session.source_video_id != run.job.source_video_id
            or session.recipe_id != stored_session.recipe_id
            or session.current_revision_id != stored_session.current_revision_id
            or session.current_draft != stored_session.current_draft
            or session.current_draft.source_video_id != run.job.source_video_id
            or session.current_graph != stored_session.current_graph
            or session.current_verification != stored_session.current_verification
            or session.revisions != stored_session.revisions
            or session.workflow_version < stored_session.workflow_version
        ):
            raise PermissionError("Clarification edits must retain the current source and draft revision")
        # Persist the approved answer/reviewer history before applying changes, so a
        # validation failure cannot discard the expert's response or review decision.
        run.artifacts = run.artifacts.model_copy(update={"clarification": session})
        run = self._persist(run)
        resumed = apply_approved_corrections(
            session, identity=identity, expected_session_version=expected_session_version,
            expected_revision_id=session.current_revision_id,
        )
        run.artifacts = run.artifacts.model_copy(update={
            "clarification": resumed,
            "extraction": run.artifacts.extraction.model_copy(update={"draft": resumed.current_draft}),
            "graph": resumed.current_graph,
            "verification": resumed.current_verification,
        })
        if resumed.current_verification.status == RecipeValidationStatus.VALIDATED:
            run.job = run.job.model_copy(update={
                "status": ProcessingJobStatus.COMPLETED, "stage": ProcessingStage.COMPLETED,
                "progress_percent": 100, "validation_status": resumed.current_verification.status.value,
                "retryable": False, "error_code": None, "error_message": None,
                "updated_at": self._now(),
            })
            self._append_terminal(run, ProcessingStage.COMPLETED, "completed", 100)
        else:
            run.job = run.job.model_copy(update={
                "status": ProcessingJobStatus.AWAITING_CLARIFICATION,
                "stage": ProcessingStage.AWAITING_CLARIFICATION,
                "validation_status": resumed.current_verification.status.value,
                "progress_percent": 96, "updated_at": self._now(),
            })
            self._append_terminal(run, ProcessingStage.AWAITING_CLARIFICATION, "awaiting_clarification", 96)
        self._persist(run)
        return run.job
