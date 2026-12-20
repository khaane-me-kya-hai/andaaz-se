"""Run an uploaded video through the multimodal evidence pipeline."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from threading import Lock

from pydantic import Field

from app.core.config import Settings, settings
from app.processing.alignment import AlignmentResult, align_results
from app.processing.evidence import (
    ClarificationCandidate,
    EvidenceRetrievalConfig,
    EvidenceRetrievalOutcome,
    run_adaptive_retrieval,
)
from app.processing.media import PreprocessingResult, VideoMetadata, preprocess_video
from app.processing.sampling import SamplingConfig, SamplingResult, sample_timestamp_window, sample_video
from app.processing.transcription import AudioInputError, TranscriptionResult, TranscriptionService
from app.processing.vision import VisionAccessBlockedError, VisionAnalysisResult, VisionService
from app.schemas import ContractModel, ProcessingJob, ProcessingJobStatus, ProcessingStage
from app.storage.keys import VIDEO_EXTENSIONS, validate_s3_key
from app.storage.s3 import S3Storage


class ProcessingFailure(ContractModel):
    stage: ProcessingStage
    error_type: str
    message: str


class ExternalConsentRequired(RuntimeError):
    """The selected external inference provider has no owner consent."""


class ProcessingOutcome(ContractModel):
    """The evidence job result, including any usable partial evidence."""

    job: ProcessingJob
    source_key: str
    stages: list[ProcessingStage] = Field(default_factory=list)
    failures: list[ProcessingFailure] = Field(default_factory=list)
    video_metadata: VideoMetadata | None = None
    transcription: TranscriptionResult | None = None
    transcription_skipped_reason: str | None = None
    vision: VisionAnalysisResult | None = None
    alignment: AlignmentResult | None = None
    retrieval: EvidenceRetrievalOutcome | None = None
    unresolved: list[ClarificationCandidate] = Field(default_factory=list)


def _advance(
    outcome: ProcessingOutcome, stage: ProcessingStage, progress: int,
    on_stage: Callable[[ProcessingJob], None] | None = None,
) -> None:
    status = ProcessingJobStatus.RUNNING
    error = None
    if stage == ProcessingStage.COMPLETED:
        status = ProcessingJobStatus.COMPLETED
    elif stage == ProcessingStage.FAILED:
        status = ProcessingJobStatus.FAILED
        error = " | ".join(f"{failure.stage.value}: {failure.message}" for failure in outcome.failures)
    outcome.job = ProcessingJob(
        **{
            **outcome.job.model_dump(),
            "stage": stage,
            "status": status,
            "progress_percent": progress,
            "updated_at": max(outcome.job.updated_at, datetime.now(outcome.job.updated_at.tzinfo)),
            "error_message": error,
        }
    )
    outcome.stages.append(stage)
    if on_stage is not None:
        on_stage(outcome.job)


def _record_failure(outcome: ProcessingOutcome, stage: ProcessingStage, error: Exception) -> None:
    outcome.failures.append(ProcessingFailure(
        stage=stage, error_type=type(error).__name__, message=str(error).strip() or type(error).__name__,
    ))


class ProcessingOrchestrator:
    """Run the evidence job synchronously, with independent speech and vision workers."""

    def __init__(
        self,
        *,
        storage: S3Storage | None = None,
        transcription: TranscriptionService | None = None,
        vision_factory: Callable[[], VisionService] | None = None,
        preprocess: Callable[..., PreprocessingResult] = preprocess_video,
        sampler: Callable[..., SamplingResult] = sample_video,
        window_sampler: Callable[..., SamplingResult] = sample_timestamp_window,
        sampling_config: SamplingConfig | None = None,
        retrieval_config: EvidenceRetrievalConfig | None = None,
        workspace_root: str | Path | None = None,
        config: Settings | None = None,
    ) -> None:
        self._storage = storage if storage is not None else S3Storage()
        self._transcription = transcription
        self._vision_factory = vision_factory
        self._preprocess = preprocess
        self._sampler = sampler
        self._window_sampler = window_sampler
        self._sampling_config = sampling_config or SamplingConfig()
        self._retrieval_config = retrieval_config or EvidenceRetrievalConfig()
        self._workspace_root = workspace_root
        self._config = config or settings
        self._in_flight: set[str] = set()
        self._lock = Lock()

    def run(
        self, job: ProcessingJob, source_key: str, *, on_stage: Callable[[ProcessingJob], None] | None = None,
        external_ai_consent: bool = False,
    ) -> ProcessingOutcome:
        """Process a queued or failed evidence job and its private original S3 key."""
        if job.status not in {ProcessingJobStatus.QUEUED, ProcessingJobStatus.FAILED}:
            raise ValueError("Only queued or failed evidence jobs can be processed")
        source = PurePosixPath(validate_s3_key(source_key))
        if (
            len(source.parts) != 4
            or source.parts[:2] != ("videos", job.source_video_id)
            or source.stem != "original"
            or source.suffix not in VIDEO_EXTENSIONS
        ):
            raise ValueError("The source key must be the original upload for this source video ID")

        if self._config.ai_provider == "gemini" and not external_ai_consent:
            outcome = ProcessingOutcome(job=job, source_key=source_key)
            _record_failure(outcome, ProcessingStage.ANALYZING_VISUALS,
                            ExternalConsentRequired("Explicit Google Gemini processing consent is required"))
            _advance(outcome, ProcessingStage.FAILED, 0)
            return outcome

        with self._lock:
            if job.source_video_id in self._in_flight:
                raise ValueError("This source video already has an evidence job in progress")
            self._in_flight.add(job.source_video_id)

        outcome = ProcessingOutcome(job=job, source_key=source_key)
        try:
            _advance(outcome, ProcessingStage.PREPROCESSING, 10, on_stage)
            with TemporaryDirectory(prefix="andaaz-evidence-", dir=self._workspace_root) as workspace:
                path = Path(workspace)
                video = self._storage.download_file(source_key, path / source.name)
                self._process(outcome, video, path, on_stage, external_ai_consent)
        except Exception as error:
            _record_failure(outcome, outcome.job.stage, error)
        finally:
            with self._lock:
                self._in_flight.remove(job.source_video_id)

        if outcome.failures:
            _advance(outcome, ProcessingStage.FAILED, outcome.job.progress_percent)
        else:
            _advance(outcome, ProcessingStage.COMPLETED, 100)
        return outcome

    def _initial_sampling_config(self, vision: VisionService, *, duration_seconds: float | None = None) -> SamplingConfig:
        cfg = self._retrieval_config
        request_limit = min(cfg.total_inference_request_budget, vision.max_requests)
        batches = request_limit // (vision.max_retries + 1)
        if batches < 1:
            raise ValueError("The inference budget cannot cover an initial batch and its configured retries")
        # Leave room for a batch in each retrieval attempt where the cumulative budgets allow.
        available_frames = min(cfg.total_frame_budget, vision.max_frames)
        initial_batches = max(1, batches - cfg.max_attempts)
        initial_frames = max(1, available_frames - cfg.max_attempts)
        short_visual = self._config.ai_provider == "gemini" and duration_seconds is not None and 10 <= duration_seconds <= 90
        if short_visual:
            # Fast edited clips benefit more from up-front coverage. Reserve
            # one whole additional batch where possible; never exceed the same
            # configured request, retry, frame and candidate bounds.
            initial_batches = max(initial_batches, batches - min(1, cfg.max_attempts))
        return self._sampling_config.model_copy(update={
            "frame_budget": min(self._sampling_config.frame_budget, initial_frames, initial_batches * vision.batch_size),
            "interval_seconds": min(1.0, self._sampling_config.interval_seconds) if short_visual else self._sampling_config.interval_seconds,
        })

    def _analyze_visuals(
        self, video: Path, source_id: str, frames_dir: Path, vision: VisionService, config: SamplingConfig,
    ) -> tuple[SamplingResult, VisionAnalysisResult]:
        sampling = self._sampler(video, source_id, frames_dir, config=config)
        if sampling.source_video_id != source_id:
            raise ValueError("Initial sampling returned a different source video ID")
        if not sampling.frames or len(sampling.frames) > config.frame_budget:
            raise ValueError("Initial sampling returned no frames or exceeded its frame budget")
        result = vision.analyze_sampling_result(sampling, persist_evidence=True)
        if result.source_video_id != source_id or result.frames_analyzed != len(sampling.frames):
            raise ValueError("Initial vision result does not match the sampled source frames")
        return sampling, result

    def _process(
        self, outcome: ProcessingOutcome, video: Path, workspace: Path,
        on_stage: Callable[[ProcessingJob], None] | None,
        external_ai_consent: bool,
    ) -> None:
        source_id = outcome.job.source_video_id
        media = self._preprocess(source_id, video, workspace / "media")
        if media.source_video_id != source_id or media.video_metadata.duration_seconds <= 0:
            raise ValueError("Preprocessing must return metadata for the source with a positive duration")
        outcome.video_metadata = media.video_metadata

        _advance(outcome, ProcessingStage.TRANSCRIBING, 30, on_stage)
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="andaaz-evidence") as workers:
            speech = None
            try:
                if media.audio_path is None and not media.video_metadata.has_audio:
                    outcome.transcription_skipped_reason = "The source video has no audio stream."
                else:
                    if media.audio_path is None:
                        raise AudioInputError("The audio stream could not be extracted")
                    service = self._transcription if self._transcription is not None else TranscriptionService(storage=self._storage)
                    speech = workers.submit(service.transcribe_audio, media.audio_path, source_id)
            except Exception as error:
                _record_failure(outcome, ProcessingStage.TRANSCRIBING, error)

            _advance(outcome, ProcessingStage.ANALYZING_VISUALS, 45, on_stage)
            try:
                vision = self._vision_factory() if self._vision_factory is not None else VisionService(
                    storage=self._storage, config=self._config, external_ai_consent=external_ai_consent,
                )
                if hasattr(vision, "external_ai_consent"):
                    vision.external_ai_consent = external_ai_consent
                config = self._initial_sampling_config(vision, duration_seconds=media.video_metadata.duration_seconds)
                visual = workers.submit(self._analyze_visuals, video, source_id, workspace / "frames", vision, config)
                sampling, outcome.vision = visual.result()
            except Exception as error:
                _record_failure(outcome, ProcessingStage.ANALYZING_VISUALS, error)
            if speech is not None:
                try:
                    transcription = speech.result()
                    if transcription.source_video_id != source_id:
                        raise ValueError("Transcription returned a different source video ID")
                    outcome.transcription = transcription
                except Exception as error:
                    _record_failure(outcome, ProcessingStage.TRANSCRIBING, error)

        if outcome.failures:
            return

        assert outcome.vision is not None
        # Alignment accepts an empty speech collection. This local adapter is
        # never persisted as a real AWS Transcribe job or asserted as speech.
        transcription = outcome.transcription
        if transcription is None:
            assert outcome.transcription_skipped_reason is not None
            transcription = TranscriptionResult(source_video_id=source_id, audio_sha256="", language=None,
                                                job_name="", audio_s3_key="", result_s3_key="", cache_hit=False)
        _advance(outcome, ProcessingStage.ALIGNING, 65, on_stage)
        outcome.alignment = align_results(transcription, outcome.vision)
        if not outcome.alignment.aligned_events:
            raise ValueError("The source yielded no speech or visual events to align")
        outcome.unresolved = [
            ClarificationCandidate(aligned_event_id=event.id, reason=assessment.rationale, evidence=assessment.evidence)
            for event, assessment in zip(outcome.alignment.aligned_events, outcome.alignment.sufficiency, strict=True)
            if not assessment.sufficient
        ]
        if not outcome.unresolved:
            return

        _advance(outcome, ProcessingStage.RETRIEVING_EVIDENCE, 80, on_stage)
        result = run_adaptive_retrieval(
            video, workspace / "frames", media.video_metadata.duration_seconds,
            transcription, sampling, outcome.vision, vision, alignment=outcome.alignment,
            config=self._retrieval_config, sample_window=self._window_sampler, persist_evidence=True,
        )
        outcome.retrieval = result
        outcome.alignment = result.alignment
        outcome.vision = result.vision
        outcome.unresolved = result.clarification_candidates
        if result.status == "bedrock_blocked":
            assert result.attempts[-1].error is not None
            _record_failure(outcome, ProcessingStage.RETRIEVING_EVIDENCE, VisionAccessBlockedError(result.attempts[-1].error))
