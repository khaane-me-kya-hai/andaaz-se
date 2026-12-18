"""End-to-end orchestration with synthetic FFmpeg input and mocked cloud/model edges."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from strands.models import BedrockModel

from app.core.config import Settings
from app.processing.clarification import (
    ClarificationActorRole, ProceduralDependencyCorrection, TrustedIdentityContext,
    review_correction, submit_expert_answer,
)
from app.processing.extraction import StrandsExtractionService
from app.processing.orchestration import (
    InMemoryProcessingRepository, OrchestrationConfig, ProcessingOrchestrator,
)
from app.processing.sampling import SamplingConfig
from app.processing.transcription import TranscriptionResult, TranscriptionTimeoutError
from app.processing.vision import VisionAccessBlockedError
from app.processing.vision.models import VisionAnalysisResult
from app.schemas import CookingAction, EvidenceReference, RecipeValidationStatus, SpeechEvent, VisualEvent


VIDEO_ID = "video-orch"
OWNER = "owner-1"
OWNER_CONTEXT = TrustedIdentityContext(actor_id=OWNER, role=ClarificationActorRole.OWNER)


def _make_video(path: Path) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg is unavailable")
    subprocess.run([
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=96x64:rate=5:duration=2",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
        "-shortest", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac", "-y", str(path),
    ], check=True, capture_output=True, timeout=30)
    return path


class LocalObjectStorage:
    def __init__(self, source: Path):
        self.source = source

    def download_file(self, key: str, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.source, destination)
        return destination


class FakeTranscriber:
    def __init__(self, *, fail_once: bool = False):
        self.calls = 0
        self.fail_once = fail_once

    def transcribe_audio(self, audio_path, source_video_id, *, language="auto"):
        self.calls += 1
        if self.fail_once and self.calls == 1:
            raise TranscriptionTimeoutError("mock Transcribe timeout")
        text = "The dish is onion bhaji. Add onion and stir until soft."
        event = SpeechEvent(
            id="speech-1", start_seconds=0.2, end_seconds=1.7, original_text=text, language="en-IN",
            evidence=[EvidenceReference(
                id="audio-1", source_kind="speech", source_id=source_video_id,
                start_seconds=0.2, end_seconds=1.7, excerpt=text,
            )],
        )
        return TranscriptionResult(
            source_video_id=source_video_id, audio_sha256="synthetic-audio-hash", language="en-IN",
            job_name="mock-job", audio_s3_key=f"audio/{source_video_id}/job/transcription.wav",
            result_s3_key=f"transcriptions/{source_video_id}/result.json", cache_hit=self.calls > 1,
            speech_events=[event], word_events=[],
        )


class MockPerception:
    max_frames = 30
    batch_size = 4
    max_requests = 10
    max_retries = 0

    def __init__(self, *, blocked: bool = False):
        self.blocked = blocked
        self.calls = 0
        self.frame_ids: list[str] = []

    def _result(self, sampling, *, targeted: bool) -> VisionAnalysisResult:
        if self.blocked:
            raise VisionAccessBlockedError("ValidationException: Operation not allowed")
        self.calls += 1
        self.frame_ids = [frame.frame_id for frame in sampling.frames]
        frame = sampling.frames[0]
        description = "A hand stirs onion" if targeted else "A spoon rests beside a pan"
        visual = VisualEvent(
            id=f"visual-{self.calls}", start_seconds=frame.actual_seconds, end_seconds=frame.actual_seconds,
            description=description, evidence=[EvidenceReference(
                id=frame.frame_id, source_kind="visual", source_id=sampling.source_video_id,
                start_seconds=frame.actual_seconds, end_seconds=frame.actual_seconds, uri=frame.frame_path,
            )],
        )
        return VisionAnalysisResult(
            source_video_id=sampling.source_video_id, visual_events=[visual], frames_analyzed=len(sampling.frames),
            request_count=1, input_tokens=20, output_tokens=10, cache_key=f"vision-{self.calls}",
        )

    def analyze_sampling_result(self, sampling, *, persist_evidence=False):
        return self._result(sampling, targeted=False)

    def analyze_evidence_window(self, sampling):
        return self._result(sampling, targeted=True)


class FakeBedrockClient:
    class Meta:
        region_name = "ap-southeast-2"

    meta = Meta()

    def __init__(self, perception: MockPerception):
        self.perception = perception
        self.calls = 0

    def converse(self, **request):
        self.calls += 1
        frame_id = next(iter(self.perception.frame_ids))
        payload = {
            "name": "Onion bhaji", "name_evidence_ids": ["audio-1"],
            "name_source_quote": "onion bhaji", "description": None,
            "ingredients": [{
                "id": "onion", "name": "onion", "quantity": {"qualifier": "unknown"},
                "evidence_ids": ["audio-1"], "source_quote": "onion", "provenance": "uncertain",
            }],
            "states": [],
            "actions": [{
                "id": "stir", "instruction": "stir until soft", "ingredient_ids": ["onion"],
                "confidence": 0.8, "evidence_ids": ["audio-1", frame_id],
                "source_quote": "stir until soft", "provenance": "narrated",
            }],
            "checkpoints": [], "unresolved_gaps": [],
        }
        tool_name = request["toolConfig"]["tools"][0]["toolSpec"]["name"]
        return {
            "output": {"message": {"role": "assistant", "content": [
                {"toolUse": {"toolUseId": "tool-1", "name": tool_name, "input": payload}},
            ]}},
            "stopReason": "tool_use", "usage": {"inputTokens": 120, "outputTokens": 80, "totalTokens": 200},
            "metrics": {"latencyMs": 1},
        }


class FakeBedrockSession:
    region_name = "ap-southeast-2"

    def __init__(self, client):
        self.client_value = client

    def client(self, service_name, **kwargs):
        assert service_name == "bedrock-runtime"
        return self.client_value


class CycleExtractor:
    """Use the real Strands result, then add a synthetic graph issue for review-path coverage."""

    def __init__(self, wrapped):
        self.wrapped = wrapped

    def extract(self, *args, **kwargs):
        result = self.wrapped.extract(*args, **kwargs)
        draft = result.draft
        first = draft.actions[0]
        first = first.model_copy(update={"depends_on_action_ids": ["add-onion"]})
        second = CookingAction(
            id="add-onion", instruction="Add onion", ingredient_ids=[draft.ingredients[0].id],
            depends_on_action_ids=[first.id], confidence=0.7, evidence=first.evidence,
        )
        revised = draft.model_copy(update={"actions": [first, second]})
        revised = type(draft).model_validate(revised.model_dump(mode="python"))
        return result.model_copy(update={"draft": revised})


def _system(tmp_path: Path, source: Path, *, blocked=False, fail_once=False):
    storage = LocalObjectStorage(source)
    repository = InMemoryProcessingRepository()
    transcriber = FakeTranscriber(fail_once=fail_once)
    perception = MockPerception(blocked=blocked)
    bedrock = FakeBedrockClient(perception)
    model = BedrockModel(
        boto_session=FakeBedrockSession(bedrock), model_id="amazon.nova-lite-v1:0",
        streaming=False, max_tokens=1200, temperature=0,
    )
    settings = Settings(aws_bedrock_model_id="amazon.nova-lite-v1:0", aws_bedrock_profile=None)
    extractor = StrandsExtractionService(config=settings, model=model, cache_dir=tmp_path / "extract-cache")
    config = OrchestrationConfig(
        sampling=SamplingConfig(interval_seconds=0.5, frame_budget=8),
    )
    service = ProcessingOrchestrator(
        storage, repository=repository, config=config,
        transcriber_factory=lambda: transcriber,
        vision_factory=lambda: perception,
        extractor_factory=lambda: CycleExtractor(extractor),
    )
    return service, repository, transcriber, perception, bedrock


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                    reason="synthetic orchestration test needs FFmpeg and FFprobe")
def test_video_to_clarification_approved_revision_end_to_end(tmp_path):
    source = _make_video(tmp_path / "onion.mp4")
    service, repository, transcriber, perception, bedrock = _system(tmp_path, source)
    job = service.create_processing_job(VIDEO_ID, f"videos/{VIDEO_ID}/upload/original.mp4", owner_id=OWNER)
    assert service.create_processing_job(VIDEO_ID, f"videos/{VIDEO_ID}/upload/original.mp4", owner_id=OWNER) == job
    awaiting = service.start_processing(job.id, identity=OWNER_CONTEXT)
    assert awaiting.status.value == "awaiting_clarification", (awaiting.error_code, awaiting.error_message, transcriber.calls, perception.calls, bedrock.calls, service.get_processing_artifacts(job.id, owner_id=OWNER).artifacts.verification)
    run = service.get_processing_artifacts(job.id, owner_id=OWNER)
    assert run.artifacts.preprocessing.video_metadata.has_audio
    assert run.artifacts.transcription.speech_events
    assert run.artifacts.sampling.frames
    assert run.artifacts.retrieval is not None
    assert len(run.artifacts.retrieval.attempts) == 2
    assert run.artifacts.extraction and run.artifacts.graph and run.artifacts.verification
    assert run.artifacts.clarification and run.artifacts.clarification.pending_questions()
    assert run.usage.total_frames <= service.config.retrieval.total_frame_budget
    assert run.usage.visual_inference_requests <= service.config.retrieval.total_inference_request_budget
    assert run.job.validation_status == "needs_clarification"
    before = run.artifacts.extraction.draft
    question = next(
        question for question in run.artifacts.clarification.pending_questions()
        if question.target_kind.value == "action" and question.request.related_entity_ids
    )
    expert = TrustedIdentityContext(actor_id="expert-1", role=ClarificationActorRole.EXPERT)
    reviewed = TrustedIdentityContext(actor_id="reviewer-1", role=ClarificationActorRole.REVIEWER)
    answered = submit_expert_answer(
        run.artifacts.clarification, question.request.id, "We use one small onion.",
        identity=expert, expected_session_version=1,
        structured_correction=ProceduralDependencyCorrection(
            target_id=question.request.related_entity_ids[0], depends_on_action_ids=[],
        ),
    )
    answered_item = next(
        item for item in answered.items
        if item.question.request.id == question.request.id
    )
    proposal_id = answered_item.proposals[0].id
    approved = review_correction(
        answered, proposal_id, approve=True, identity=reviewed,
        expected_session_version=answered.workflow_version,
    )
    completed = service.resume_after_clarification(
        job.id, approved, identity=OWNER_CONTEXT, expected_session_version=approved.workflow_version,
    )
    assert completed.status.value == "completed"
    assert completed.validation_status == "validated"
    final = service.get_processing_artifacts(job.id, owner_id=OWNER)
    assert final.artifacts.extraction.draft.id != before.id
    assert before.ingredients[0].quantity.qualifier.value == "unknown"
    assert final.artifacts.verification.status == RecipeValidationStatus.VALIDATED
    assert final.artifacts.clarification.revisions[-1].draft.revision_number == 2
    assert transcriber.calls == 1 and bedrock.calls == 1
    assert final.usage.extraction_invocations == 1
    assert final.stage_history[-1].stage.value == "completed"
    stage_events = {event.stage.value: event for event in final.stage_history if event.stage.value in {"transcribing", "sampling"}}
    assert stage_events["transcribing"].started_at <= stage_events["sampling"].completed_at
    assert stage_events["sampling"].started_at <= stage_events["transcribing"].completed_at
    assert json.loads(final.model_dump_json())["artifacts"]["verification"]["status"] == "validated"
    service.start_processing(job.id, identity=OWNER_CONTEXT)
    assert transcriber.calls == 1 and bedrock.calls == 1
    with pytest.raises(PermissionError):
        service.get_processing_artifacts(job.id, owner_id="other-owner")


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                    reason="synthetic orchestration test needs FFmpeg and FFprobe")
def test_bedrock_block_is_failed_and_keeps_local_partial_results(tmp_path):
    source = _make_video(tmp_path / "blocked.mp4")
    service, _, _, _, bedrock = _system(tmp_path, source, blocked=True)
    job = service.create_processing_job(VIDEO_ID, f"videos/{VIDEO_ID}/upload/original.mp4", owner_id=OWNER)
    failed = service.start_processing(job.id, identity=OWNER_CONTEXT)
    run = service.get_processing_artifacts(job.id, owner_id=OWNER)
    assert failed.status.value == "failed"
    assert failed.error_code == "bedrock_blocked", failed.error_message
    assert "ValidationException: Operation not allowed" in failed.error_message
    assert run.artifacts.preprocessing is not None and run.artifacts.transcription is not None
    assert run.artifacts.sampling is not None
    assert run.artifacts.extraction is None and run.artifacts.verification is None
    assert bedrock.calls == 0


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                    reason="synthetic orchestration test needs FFmpeg and FFprobe")
def test_bounded_retry_reuses_completed_transcription_and_sampling_checkpoint(tmp_path):
    source = _make_video(tmp_path / "retry.mp4")
    service, _, transcriber, _, _ = _system(tmp_path, source, fail_once=True)
    job = service.create_processing_job(VIDEO_ID, f"videos/{VIDEO_ID}/upload/original.mp4", owner_id=OWNER)
    failed = service.start_processing(job.id, identity=OWNER_CONTEXT)
    assert failed.status.value == "failed" and failed.retryable, (failed.error_code, failed.error_message)
    before = service.get_processing_artifacts(job.id, owner_id=OWNER)
    assert before.artifacts.sampling is not None and before.artifacts.transcription is None, before.errors
    retried = service.retry_failed_job(job.id, identity=OWNER_CONTEXT)
    assert retried.status.value == "awaiting_clarification"
    after = service.get_processing_artifacts(job.id, owner_id=OWNER)
    assert transcriber.calls == 2
    assert after.job.attempt == 2
    assert after.artifacts.transcription and after.artifacts.retrieval


def test_owner_scoped_idempotency_and_source_validation(tmp_path):
    service, _, _, _, _ = _system(tmp_path, tmp_path / "placeholder.mp4")
    job = service.create_processing_job(VIDEO_ID, f"videos/{VIDEO_ID}/upload/original.mp4", owner_id=OWNER)
    same = service.create_processing_job(VIDEO_ID, f"videos/{VIDEO_ID}/upload/original.mp4", owner_id=OWNER)
    other = service.create_processing_job(VIDEO_ID, f"videos/{VIDEO_ID}/upload/original.mp4", owner_id="other")
    assert job.id == same.id and other.id != job.id
    with pytest.raises(ValueError, match="private original"):
        service.create_processing_job(VIDEO_ID, "videos/other/upload/original.mp4", owner_id=OWNER)


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                    reason="synthetic orchestration test needs FFmpeg and FFprobe")
def test_corrupt_source_fails_without_claiming_success(tmp_path):
    corrupt = tmp_path / "corrupt.mp4"
    corrupt.write_bytes(b"this is not media")
    service, _, transcriber, perception, bedrock = _system(tmp_path, corrupt)
    job = service.create_processing_job(VIDEO_ID, f"videos/{VIDEO_ID}/upload/original.mp4", owner_id=OWNER)
    failed = service.start_processing(job.id, identity=OWNER_CONTEXT)
    assert failed.status.value == "failed"
    assert failed.error_code == "invalid_media"
    assert failed.progress_percent < 100
    assert transcriber.calls == perception.calls == bedrock.calls == 0


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                    reason="synthetic orchestration test needs FFmpeg and FFprobe")
def test_unresolved_essential_graph_gap_stays_awaiting_after_ineffective_review(tmp_path):
    source = _make_video(tmp_path / "unresolved.mp4")
    service, _, _, _, _ = _system(tmp_path, source)
    job = service.create_processing_job(VIDEO_ID, f"videos/{VIDEO_ID}/upload/original.mp4", owner_id=OWNER)
    awaiting = service.start_processing(job.id, identity=OWNER_CONTEXT)
    assert awaiting.status.value == "awaiting_clarification"
    run = service.get_processing_artifacts(job.id, owner_id=OWNER)
    session = run.artifacts.clarification
    question = next(
        question for question in session.pending_questions()
        if question.target_kind.value == "action" and question.request.related_entity_ids
    )
    target = question.request.related_entity_ids[0]
    action = next(action for action in session.current_draft.actions if action.id == target)
    expert = TrustedIdentityContext(actor_id="expert-2", role=ClarificationActorRole.EXPERT)
    reviewer = TrustedIdentityContext(actor_id="reviewer-2", role=ClarificationActorRole.REVIEWER)
    answered = submit_expert_answer(
        session, question.request.id, "The existing order is correct.", identity=expert,
        expected_session_version=session.workflow_version,
        structured_correction=ProceduralDependencyCorrection(
            target_id=target, depends_on_action_ids=action.depends_on_action_ids,
        ),
    )
    answered_item = next(
        item for item in answered.items
        if item.question.request.id == question.request.id
    )
    approved = review_correction(
        answered, answered_item.proposals[0].id, approve=True, identity=reviewer,
        expected_session_version=answered.workflow_version,
    )
    still_waiting = service.resume_after_clarification(
        job.id, approved, identity=OWNER_CONTEXT, expected_session_version=approved.workflow_version,
    )
    final = service.get_processing_artifacts(job.id, owner_id=OWNER)
    assert still_waiting.status.value == "awaiting_clarification"
    assert final.artifacts.verification.status == RecipeValidationStatus.NEEDS_CLARIFICATION
    assert final.artifacts.clarification.pending_questions()
    assert final.artifacts.retrieval == run.artifacts.retrieval
    assert final.artifacts.transcription == run.artifacts.transcription
    assert final.artifacts.vision == run.artifacts.vision
