"""Exercise the real evidence pipeline with synthetic media and AWS client fakes."""

from __future__ import annotations

import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from app.processing.orchestration import ProcessingOrchestrator, ProcessingOutcome
from app.core.config import Settings
from app.processing.transcription import TranscriptionService
from app.processing.vision import VisionService
from app.agents import ExtractionService
from app.schemas import ProcessingJob, ProcessingJobStatus, ProcessingStage
from app.storage.keys import generate_original_video_key
from app.storage.s3 import S3Storage


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, dict]] = {}

    def head_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        content, info = self.objects[Key]
        return {"ContentLength": len(content), **info}

    def download_file(self, bucket, key, destination):
        Path(destination).write_bytes(self.objects[key][0])

    def upload_file(self, source, bucket, key, *, ExtraArgs):
        self.objects[key] = (Path(source).read_bytes(), ExtraArgs)


class FakeTranscribe:
    def __init__(self, s3: FakeS3, *, fail: bool, barrier: Barrier | None) -> None:
        self.s3 = s3
        self.fail = fail
        self.barrier = barrier
        self.calls = 0

    def start_transcription_job(self, **request):
        self.calls += 1
        if self.barrier is not None:
            self.barrier.wait(timeout=15)
        if self.fail:
            return {"TranscriptionJob": {"TranscriptionJobStatus": "FAILED", "FailureReason": "test audio rejected"}}
        items = [
            {"type": "pronunciation", "start_time": start, "end_time": end,
             "alternatives": [{"content": text, "confidence": "0.99"}]}
            for text, start, end in [("Stir", "0.10", "0.25"), ("onion", "0.25", "0.50")]
        ]
        payload = {"results": {"language_code": "en-IN", "items": items}}
        self.s3.objects[request["OutputKey"]] = (json.dumps(payload).encode(), {})
        return {"TranscriptionJob": {"TranscriptionJobStatus": "COMPLETED"}}


class FakeBedrock:
    def __init__(self, responses: list[str], barrier: Barrier | None) -> None:
        self.responses = list(responses)
        self.barrier = barrier
        self.calls = 0

    def converse(self, **request):
        self.calls += 1
        if self.calls == 1 and self.barrier is not None:
            self.barrier.wait(timeout=15)
        response = self.responses.pop(0)
        if response == "blocked":
            raise ClientError({"Error": {"Code": "ValidationException", "Message": "Operation not allowed"}}, "Converse")
        labels = [
            part["text"].removeprefix("Frame ID: ").split(";")[0]
            for part in request["messages"][0]["content"]
            if part.get("text", "").startswith("Frame ID: ")
        ]
        assert labels
        observations = [{
            "kind": "other", "description": "Stir onion", "certainty": "visible",
            "confidence": 0.95, "supporting_frame_ids": [labels[0]],
        }] if response == "supported" else []
        return {"output": {"message": {"content": [{"text": json.dumps({"observations": observations})}]}}}


class FakeGemini:
    class Models:
        def __init__(self):
            self.calls = 0

        def generate_content(self, **request):
            self.calls += 1
            labels = [
                part["text"].removeprefix("Frame ID: ").split(";")[0]
                for part in request["contents"][0]["parts"]
                if isinstance(part, dict) and part.get("text", "").startswith("Frame ID: ")
            ]
            assert labels
            content = {"observations": [{
                "kind": "other", "description": "Stir onion", "certainty": "visible",
                "confidence": 0.95, "supporting_frame_ids": [labels[0]],
            }]}
            return SimpleNamespace(text=json.dumps(content), usage_metadata=None)

    def __init__(self):
        self.models = self.Models()


@pytest.fixture(scope="module")
def video_bytes(tmp_path_factory) -> bytes:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("FFmpeg and FFprobe are required for synthetic orchestration tests")
    source = tmp_path_factory.mktemp("synthetic") / "cooking.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=10:duration=4",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
        "-pix_fmt", "yuv420p", "-y", str(source),
    ], check=True, capture_output=True, timeout=30)
    return source.read_bytes()


@pytest.fixture
def pipeline(tmp_path, video_bytes):
    def build(responses: list[str], *, fail_speech: bool = False, parallel: bool = False):
        barrier = Barrier(2) if parallel else None
        s3 = FakeS3()
        transcribe = FakeTranscribe(s3, fail=fail_speech, barrier=barrier)
        bedrock = FakeBedrock(responses, barrier)
        storage = S3Storage(bucket_name="private-test", s3_client=s3)
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        source_key = generate_original_video_key("source-1", "cooking.mp4")
        s3.objects[source_key] = (video_bytes, {})
        moment = datetime.now(timezone.utc)
        job = ProcessingJob(id="job-1", source_video_id="source-1", created_at=moment, updated_at=moment)
        runner = ProcessingOrchestrator(
            storage=storage,
            transcription=TranscriptionService(storage=storage, transcribe_client=transcribe),
            vision_factory=lambda: VisionService(
                storage=storage, bedrock_client=bedrock, max_frames=30, max_requests=10,
                batch_size=4, max_retries=2, cache_dir=tmp_path / "vision-cache",
            ),
            workspace_root=workspace,
        )
        return runner, job, source_key, s3, transcribe, bedrock, workspace
    return build


def test_evidence_job_runs_real_media_and_parallel_aws_clients(pipeline):
    runner, job, key, s3, transcribe, bedrock, workspace = pipeline(["supported"], parallel=True)

    result = runner.run(job, key)

    assert result.job.status == ProcessingJobStatus.COMPLETED, result.failures
    assert result.job.progress_percent == 100
    assert job.status == ProcessingJobStatus.QUEUED
    assert result.stages == [
        ProcessingStage.PREPROCESSING, ProcessingStage.TRANSCRIBING, ProcessingStage.ANALYZING_VISUALS,
        ProcessingStage.ALIGNING, ProcessingStage.COMPLETED,
    ]
    assert result.retrieval is None
    assert not result.unresolved
    assert result.alignment is not None and result.alignment.matches
    assert result.transcription is not None
    assert [event.original_text for event in result.transcription.word_events] == ["Stir", "onion"]
    assert result.transcription.word_events[0].start_seconds == 0.10
    evidence = result.alignment.aligned_events[0].evidence
    visual = next(ref for ref in evidence if ref.source_kind == "visual")
    assert visual.uri in s3.objects
    assert visual.start_seconds == 0.0
    assert any(ref.uri and ref.uri.startswith("s3://private-test/audio/") for ref in evidence)
    assert transcribe.calls == bedrock.calls == 1
    assert not list(workspace.iterdir())
    assert ProcessingOutcome.model_validate_json(result.model_dump_json()) == result

    repeated = runner.run(job, key)
    assert repeated.job.status == ProcessingJobStatus.COMPLETED
    assert repeated.transcription is not None and repeated.transcription.cache_hit
    assert repeated.vision is not None and repeated.vision.cache_hit
    assert transcribe.calls == bedrock.calls == 1


def test_adaptive_retrieval_resolves_evidence_with_durable_frame_reference(pipeline):
    runner, job, key, s3, _, bedrock, workspace = pipeline(["empty", "supported"])

    result = runner.run(job, key)

    assert result.job.status == ProcessingJobStatus.COMPLETED, result.failures
    assert result.stages[-3:] == [
        ProcessingStage.ALIGNING, ProcessingStage.RETRIEVING_EVIDENCE, ProcessingStage.COMPLETED,
    ]
    assert result.retrieval is not None and result.retrieval.status == "sufficient"
    attempt, = result.retrieval.attempts
    assert result.alignment is not None and result.alignment.matches
    ref = next(ref for event in result.alignment.aligned_events for ref in event.evidence if ref.source_kind == "visual")
    assert ref.uri in s3.objects
    assert ref.start_seconds in attempt.actual_timestamps_seconds
    assert ref.start_seconds > 0
    assert not result.unresolved
    assert bedrock.calls == 2
    assert not list(workspace.iterdir())


def test_gemini_provider_runs_through_the_existing_synthetic_media_pipeline(pipeline, tmp_path):
    runner, job, key, s3, transcribe, _, workspace = pipeline(["empty"])
    client = FakeGemini()
    config = Settings(ai_provider="gemini", gemini_api_key="test-key")
    runner._config = config
    runner._vision_factory = lambda: VisionService(
        storage=runner._storage, gemini_client=client, config=config, external_ai_consent=True,
        max_frames=30, max_requests=10, batch_size=4, max_retries=2,
        cache_dir=tmp_path / "gemini-cache",
    )

    result = runner.run(job, key, external_ai_consent=True)

    assert result.job.status == ProcessingJobStatus.COMPLETED, result.failures
    assert result.vision is not None and result.vision.model_provider == "gemini"
    assert result.vision.model_id == config.gemini_model
    assert result.transcription is not None and result.alignment is not None
    assert result.alignment.matches
    assert transcribe.calls == 1 and client.models.calls == 1
    reference = next(ref for ref in result.alignment.aligned_events[0].evidence if ref.source_kind == "visual")
    assert reference.uri in s3.objects
    assert not list(workspace.iterdir())
    from app.agents.contracts import ModelDraft

    extraction = ExtractionService(
        aws_config=config,
        agent_factory=lambda _prompt: lambda _message, *, limits: SimpleNamespace(
            stop_reason="end_turn", structured_output=ModelDraft(claims=[]),
        ),
    ).extract(result, external_ai_consent=True)
    assert extraction.status == "insufficient_evidence"
    assert extraction.model_provider == "gemini"
    assert extraction.aligned_events == result.alignment.aligned_events


def test_two_retrieval_attempts_keep_unresolved_candidates(pipeline):
    runner, job, key, _, _, bedrock, workspace = pipeline(["empty"] * 10)

    result = runner.run(job, key)

    assert result.job.status == ProcessingJobStatus.COMPLETED, result.failures
    assert result.retrieval is not None and result.retrieval.status == "attempt_limit"
    assert [attempt.number for attempt in result.retrieval.attempts] == [1, 2]
    assert 3 <= bedrock.calls == result.retrieval.inference_requests_used <= 10
    assert result.alignment is not None and not result.alignment.matches
    assert result.unresolved == result.retrieval.clarification_candidates
    assert len(result.unresolved) == 1
    assert result.unresolved[0].reason == "missing visual evidence"
    assert result.unresolved[0].evidence
    assert not list(workspace.iterdir())


@pytest.mark.parametrize(
    ("responses", "fail_speech", "stage", "message"),
    [
        (["supported"], True, ProcessingStage.TRANSCRIBING, "test audio rejected"),
        (["blocked"], False, ProcessingStage.ANALYZING_VISUALS, "Operation not allowed"),
        (["empty", "blocked"], False, ProcessingStage.RETRIEVING_EVIDENCE, "Operation not allowed"),
    ],
)
def test_analysis_failures_report_stage_and_preserve_partial_results(pipeline, responses, fail_speech, stage, message):
    runner, job, key, _, _, bedrock, workspace = pipeline(responses, fail_speech=fail_speech)

    result = runner.run(job, key)

    assert result.job.status == ProcessingJobStatus.FAILED
    assert result.job.error_message and message in result.job.error_message
    assert result.stages[-1] == ProcessingStage.FAILED
    assert ProcessingStage.COMPLETED not in result.stages
    failure, = result.failures
    assert failure.stage == stage
    assert message in failure.message
    assert not list(workspace.iterdir())
    assert bedrock.calls == len(responses)
    if stage == ProcessingStage.TRANSCRIBING:
        assert result.transcription is None and result.vision is not None and result.vision.visual_events
    elif stage == ProcessingStage.ANALYZING_VISUALS:
        assert result.vision is None and result.transcription is not None and result.transcription.word_events
    else:
        assert result.retrieval is not None and result.retrieval.status == "bedrock_blocked"
        assert result.alignment is not None and result.unresolved
        assert result.transcription is not None


def test_missing_original_reports_preprocessing_failure_and_cleans_up(pipeline):
    runner, job, key, s3, transcribe, bedrock, workspace = pipeline([])
    del s3.objects[key]

    result = runner.run(job, key)

    assert result.job.status == ProcessingJobStatus.FAILED
    assert result.failures[0].stage == ProcessingStage.PREPROCESSING
    assert result.failures[0].error_type == "S3ObjectNotFoundError"
    assert not list(workspace.iterdir())
    assert transcribe.calls == bedrock.calls == 0


def test_same_source_cannot_run_twice_at_once(pipeline, monkeypatch):
    runner, job, key, s3, transcribe, bedrock, _ = pipeline(["supported"])
    started, release = Event(), Event()
    download = s3.download_file

    def block_original(bucket, object_key, destination):
        if object_key == key:
            started.set()
            assert release.wait(timeout=15)
        download(bucket, object_key, destination)

    monkeypatch.setattr(s3, "download_file", block_original)
    with pytest.raises(ValueError, match="original upload"):
        runner.run(job, key.replace("source-1", "different-source"))

    with ThreadPoolExecutor(max_workers=1) as executor:
        run = executor.submit(runner.run, job, key)
        try:
            assert started.wait(timeout=10)
            with pytest.raises(ValueError, match="already has an evidence job in progress"):
                runner.run(job, key)
        finally:
            release.set()
        assert run.result(timeout=30).job.status == ProcessingJobStatus.COMPLETED
    assert transcribe.calls == bedrock.calls == 1


def test_no_audio_stream_keeps_visual_evidence_without_fake_transcribe_job(pipeline, tmp_path):
    runner, job, key, s3, transcribe, bedrock, _ = pipeline(["supported"] * 10)
    silent = tmp_path / "silent.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=10:duration=4",
                    "-an", "-pix_fmt", "yuv420p", "-y", str(silent)],
                   check=True, capture_output=True, timeout=30)
    s3.objects[key] = (silent.read_bytes(), {})
    result = runner.run(job, key)
    assert result.job.status == ProcessingJobStatus.COMPLETED, result.failures
    assert transcribe.calls == 0 and bedrock.calls >= 1
    assert result.transcription is None and result.transcription_skipped_reason
    assert result.vision.visual_events and result.alignment.aligned_events


def test_short_gemini_video_has_denser_initial_coverage_inside_existing_budget(pipeline):
    runner, _, _, _, _, _, _ = pipeline(["supported"])
    runner._config = Settings(ai_provider="gemini", gemini_api_key="test-key")
    vision = SimpleNamespace(max_frames=30, max_requests=10, batch_size=4, max_retries=2)
    short = runner._initial_sampling_config(vision, duration_seconds=31)
    long = runner._initial_sampling_config(vision, duration_seconds=407)
    assert short.frame_budget == 8 and short.interval_seconds == 1.0
    assert long.frame_budget == 4 and long.interval_seconds == 2.0
    assert (short.frame_budget // vision.batch_size + 1) * (vision.max_retries + 1) <= vision.max_requests
