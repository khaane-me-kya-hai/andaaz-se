"""Adaptive retrieval with synthetic events and mocked vision only."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from app.core.config import Settings
from app.processing.alignment import align_events
from app.processing.evidence import EvidenceRetrievalConfig, run_adaptive_retrieval
from app.processing.sampling import SampledFrame, SamplingResult, SamplingStatistics
from app.processing.transcription.service import TranscriptionResult
from app.processing.vision import VisionAccessBlockedError, VisionAnalysisResult, VisionService
from app.schemas import EvidenceReference, SpeechEvent, VisualEvent


def _speech(id: str = "speech-1", text: str = "Stir onion", time: float = 2) -> SpeechEvent:
    return SpeechEvent(id=id, start_seconds=time, end_seconds=time + 0.3, original_text=text,
                       evidence=[EvidenceReference(id="audio-" + id, source_kind="speech", source_id="video-1",
                                                   start_seconds=time, end_seconds=time + 0.3, excerpt=text)])


def _transcription(events: list[SpeechEvent]) -> TranscriptionResult:
    return TranscriptionResult(source_video_id="video-1", audio_sha256="test", language="en-IN", job_name="test",
                               audio_s3_key="audio/test", result_s3_key="result/test", cache_hit=True,
                               word_events=[_speech("word", "Stir", 2)], speech_events=events)


def _sampling(frames: list[SampledFrame], duration: float = 12) -> SamplingResult:
    return SamplingResult(source_video_id="video-1", frames=frames, statistics=SamplingStatistics(
        duration_seconds=duration, requested_interval_seconds=0.5, effective_interval_seconds=0.5,
        candidate_count=len(frames), selected_count=len(frames), frame_budget=max(1, len(frames)),
        baseline_count=0, scene_transition_count=0, near_duplicate_suppressed_count=0,
        mean_importance_score=0.5 if frames else 0, cache_hit=False,
        analysis_window_start_seconds=0, analysis_window_end_seconds=duration,
    ))


def _vision(events: list[VisualEvent] | None = None, frames: int = 0, requests: int = 0) -> VisionAnalysisResult:
    return VisionAnalysisResult(source_video_id="video-1", visual_events=events or [], frames_analyzed=frames,
                                request_count=requests, cache_key="initial")


class FakeSampler:
    def __init__(self, times: list[float | None], tmp_path: Path) -> None:
        self.times = list(times)
        self.tmp_path = tmp_path
        self.calls: list[dict] = []

    def __call__(self, _path, source_id, _output, start, end, **kwargs) -> SamplingResult:
        self.calls.append({"start": start, "end": end, **kwargs})
        time = self.times.pop(0)
        if time is None:
            return _sampling([])
        path = self.tmp_path / f"frame-{time}.jpg"
        path.write_bytes(b"synthetic-frame")
        frame = SampledFrame(source_video_id=source_id, requested_seconds=time, actual_seconds=time,
                             frame_path=str(path), frame_id=f"frame-{time}", importance_score=0.5,
                             selection_reason="importance")
        return _sampling([frame])


class FakeVision:
    max_frames = 30
    max_requests = 10
    max_retries = 0
    batch_size = 4

    def __init__(self, texts: list[str | None], *, blocked: bool = False, requests: int = 1) -> None:
        self.texts = list(texts)
        self.blocked = blocked
        self.requests = requests
        self.calls = 0

    def analyze_evidence_window(self, sampling: SamplingResult) -> VisionAnalysisResult:
        self.calls += 1
        if self.blocked:
            raise VisionAccessBlockedError("Operation not allowed")
        text = self.texts.pop(0)
        frame = sampling.frames[0]
        events = [] if text is None else [VisualEvent(
            id="visual-" + frame.frame_id, start_seconds=frame.actual_seconds,
            end_seconds=frame.actual_seconds, description=text,
            evidence=[frame.to_evidence_reference()],
        )]
        return _vision(events, frames=len(sampling.frames), requests=self.requests)


def _run(tmp_path: Path, speeches: list[SpeechEvent], sampler: FakeSampler, vision: FakeVision,
         *, config: EvidenceRetrievalConfig | None = None, initial_sampling: SamplingResult | None = None,
         initial_vision: VisionAnalysisResult | None = None, alignment=None):
    return run_adaptive_retrieval(tmp_path / "video.mp4", tmp_path / "out", 12,
                                  _transcription(speeches), initial_sampling or _sampling([]),
                                  initial_vision or _vision(), vision,
                                  alignment=alignment, config=config, sample_window=sampler)


def test_first_attempt_stops_when_sufficient_and_keeps_provenance(tmp_path: Path):
    sampler = FakeSampler([2.1], tmp_path)
    outcome = _run(tmp_path, [_speech()], sampler, FakeVision(["Stir onion"]))
    assert outcome.status == "sufficient"
    assert len(outcome.attempts) == 1
    assert outcome.attempts[0].actual_timestamps_seconds == [2.1]
    assert outcome.alignment.matches
    assert {ref.id for ref in outcome.alignment.aligned_events[0].evidence} == {
        "audio-speech-1", "audio-word", "frame-2.1"}
    assert outcome.lineage[0].previous_aligned_event_id != outcome.lineage[0].current_aligned_event_id
    assert outcome.alignment.sufficiency[0].retrieval_results[0].attempt_number == 1
    assert outcome.model_dump(mode="json")["attempts"][0]["status"] == "completed"


def test_second_attempt_resolves_remaining_gap(tmp_path: Path):
    speeches = [_speech(), _speech("speech-2", "Chop tomato", 9)]
    sampler = FakeSampler([2.1, 9.1], tmp_path)
    outcome = _run(tmp_path, speeches, sampler, FakeVision(["Stir onion", "Chop tomato"]),
                   config=EvidenceRetrievalConfig(frames_per_attempt=1))
    assert outcome.status == "sufficient"
    assert [attempt.number for attempt in outcome.attempts] == [1, 2]
    assert outcome.frames_used == outcome.inference_requests_used == 2
    assert sampler.calls[1]["exclude_frame_ids"] == ["frame-2.1"]


def test_strict_two_attempt_cap_and_clarification_handoff(tmp_path: Path):
    outcome = _run(tmp_path, [_speech()], FakeSampler([2.1, 2.8, 3.1], tmp_path), FakeVision([None, None]),
                   config=EvidenceRetrievalConfig(frames_per_attempt=1))
    assert outcome.status == "attempt_limit"
    assert len(outcome.attempts) == 2
    assert len(outcome.clarification_candidates) == 1
    assert all(item.additional_attempts_used == 2 for item in outcome.alignment.sufficiency)


def test_cumulative_frame_and_retry_budget(tmp_path: Path):
    sampler = FakeSampler([2.1, 2.8], tmp_path)
    vision = FakeVision([None, None])
    vision.max_retries = 1
    outcome = _run(tmp_path, [_speech()], sampler, vision,
                   config=EvidenceRetrievalConfig(frames_per_attempt=1, total_frame_budget=2,
                                                  total_inference_request_budget=1))
    assert outcome.status == "budget_exhausted"
    assert sampler.calls == []
    outcome = _run(tmp_path, [_speech()], sampler, vision,
                   config=EvidenceRetrievalConfig(frames_per_attempt=1, total_frame_budget=1,
                                                  total_inference_request_budget=2))
    assert outcome.status == "budget_exhausted"
    assert len(outcome.attempts) == 1
    assert outcome.frames_used == 1


def test_successful_retry_calls_count_toward_cumulative_budget(tmp_path: Path):
    sampler = FakeSampler([2.1], tmp_path)
    vision = FakeVision([None], requests=2)
    vision.max_retries = 1
    outcome = _run(tmp_path, [_speech()], sampler, vision,
                   config=EvidenceRetrievalConfig(frames_per_attempt=1,
                                                  total_inference_request_budget=2))
    assert outcome.inference_requests_used == 2
    assert outcome.status == "budget_exhausted"
    assert len(outcome.attempts) == 1


def test_duplicate_frames_and_empty_retrieval(tmp_path: Path):
    sampler = FakeSampler([2.1, 2.1], tmp_path)
    outcome = _run(tmp_path, [_speech()], sampler, FakeVision([None]),
                   config=EvidenceRetrievalConfig(frames_per_attempt=1))
    assert [attempt.status for attempt in outcome.attempts] == ["completed", "empty"]
    assert outcome.inference_requests_used == 1
    assert len(outcome.alignment.aligned_events[0].evidence) == 2  # speech and original word


def test_empty_sampler_results_do_not_invoke_vision(tmp_path: Path):
    vision = FakeVision([])
    outcome = _run(tmp_path, [_speech()], FakeSampler([None, None], tmp_path), vision)
    assert [attempt.status for attempt in outcome.attempts] == ["empty", "empty"]
    assert outcome.status == "attempt_limit"
    assert outcome.frames_used == outcome.inference_requests_used == 0
    assert vision.calls == 0


def test_blocked_bedrock_preserves_partial_result(tmp_path: Path):
    sampler = FakeSampler([2.1], tmp_path)
    outcome = _run(tmp_path, [_speech()], sampler, FakeVision([], blocked=True),
                   config=EvidenceRetrievalConfig(frames_per_attempt=1))
    assert outcome.status == "bedrock_blocked"
    assert outcome.attempts[0].error == "Operation not allowed"
    assert outcome.attempts[0].request_budget_reserved_on_failure == 1
    assert outcome.vision.visual_events == []
    assert outcome.clarification_candidates


def test_blocked_second_window_keeps_first_window_evidence(tmp_path: Path):
    class BlockOnSecond(FakeVision):
        def analyze_evidence_window(self, sampling):
            if self.calls == 1:
                raise VisionAccessBlockedError("Operation not allowed")
            return super().analyze_evidence_window(sampling)

    speeches = [_speech(), _speech("speech-2", "Chop tomato", 9)]
    outcome = _run(tmp_path, speeches, FakeSampler([2.1, 9.1], tmp_path),
                   BlockOnSecond(["Stir onion"]),
                   config=EvidenceRetrievalConfig(frames_per_attempt=2))
    assert outcome.status == "bedrock_blocked"
    assert len(outcome.vision.visual_events) == 1
    assert len(outcome.alignment.matches) == 1
    assert outcome.attempts[0].inference_requests == 1
    assert outcome.attempts[0].request_budget_reserved_on_failure == 1


def test_window_merge_clamp_and_no_image_for_speech_gap(tmp_path: Path):
    speeches = [_speech(), _speech("speech-2", "Mix onion", 2.6)]
    initial = align_events("video-1", speeches, [VisualEvent(
        id="visual-only", start_seconds=11, end_seconds=11, description="Chop tomato")])
    sampler = FakeSampler([2.1], tmp_path)
    outcome = _run(tmp_path, speeches, sampler, FakeVision([None]), alignment=initial,
                   config=EvidenceRetrievalConfig(frames_per_attempt=1, max_attempts=1))
    assert len(outcome.attempts[0].windows) == 1
    assert len(outcome.attempts[0].windows[0].target_aligned_event_ids) == 2
    assert outcome.attempts[0].windows[0].start_seconds == 0
    assert outcome.attempts[0].windows[0].end_seconds < 12
    assert all(window.end_seconds <= 12 for window in outcome.attempts[0].windows)


def test_near_end_window_clamps_and_preserves_earlier_decoded_timestamp(tmp_path: Path):
    speech = _speech(time=11.9)
    initial = align_events("video-1", [speech], [])
    sampler = FakeSampler([11.8], tmp_path)
    outcome = _run(tmp_path, [speech], sampler, FakeVision(["Stir onion"]), alignment=initial,
                   config=EvidenceRetrievalConfig(frames_per_attempt=1))
    assert sampler.calls[0]["end"] == 12
    assert outcome.attempts[0].actual_timestamps_seconds == [11.8]
    assert outcome.status == "sufficient"


def test_visual_only_observation_needs_no_image_retrieval(tmp_path: Path):
    visual = VisualEvent(id="visible", start_seconds=4, end_seconds=4, description="Onion is brown")
    initial = align_events("video-1", [], [visual])
    outcome = _run(tmp_path, [], FakeSampler([], tmp_path), FakeVision([]),
                   initial_vision=_vision([visual]), alignment=initial)
    assert outcome.status == "sufficient"
    assert outcome.attempts == []


def test_unobservable_quantity_routes_to_clarification_without_images(tmp_path: Path):
    visual = VisualEvent(id="quantity", start_seconds=4, end_seconds=4, description="2 cups of onion")
    initial = align_events("video-1", [], [visual])
    outcome = _run(tmp_path, [], FakeSampler([], tmp_path), FakeVision([]),
                   initial_vision=_vision([visual]), alignment=initial)
    assert outcome.status == "no_visual_recommendation"
    assert "quantity" in outcome.clarification_candidates[0].reason


@pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                    reason="FFmpeg and FFprobe are required for synthetic retrieval integration")
def test_synthetic_sampler_vision_alignment_flow(tmp_path: Path):
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    source = tmp_path / "synthetic-retrieval.mp4"
    subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc=size=96x64:rate=5:duration=2", "-pix_fmt", "yuv420p", "-y", str(source)],
                   check=True, capture_output=True, timeout=30)

    class MockBedrock:
        def __init__(self):
            self.calls = 0

        def converse(self, **request):
            self.calls += 1
            frame_ids = [part["text"].split(";")[0].removeprefix("Frame ID: ")
                         for part in request["messages"][0]["content"]
                         if part.get("text", "").startswith("Frame ID:")]
            observation = {"kind": "action", "description": "Stir onion", "certainty": "visible",
                           "confidence": 0.9, "supporting_frame_ids": frame_ids}
            return {"output": {"message": {"content": [{"text": json.dumps({"observations": [observation]})}]}},
                    "usage": {"inputTokens": 12, "outputTokens": 10}}

    client = MockBedrock()
    service = VisionService(bedrock_client=client,
                            config=Settings(aws_region="ap-southeast-2", aws_profile=None, aws_s3_bucket=None),
                            cache_dir=tmp_path / "vision-cache", max_frames=5, batch_size=2,
                            max_requests=5, max_retries=0)
    outcome = run_adaptive_retrieval(source, tmp_path / "frames", 2,
                                     _transcription([_speech(time=0.6)]), _sampling([], 2), _vision(), service,
                                     config=EvidenceRetrievalConfig(frames_per_attempt=2, total_frame_budget=3,
                                                                    total_inference_request_budget=2))
    assert outcome.status == "sufficient", outcome.model_dump(mode="json")
    assert outcome.alignment.matches
    assert client.calls == outcome.inference_requests_used == 1
    assert all(frame_time <= 2 for frame_time in outcome.attempts[0].actual_timestamps_seconds)
    assert outcome.model_validate_json(outcome.model_dump_json()) == outcome


def test_merged_windows_prioritize_unseen_speech_and_pairs_for_actions(tmp_path):
    sampler = FakeSampler([5.1], tmp_path)
    speeches = [_speech("a", "slice almonds", 2), _speech("b", "peel potatoes", 5),
                _speech("c", "crush garlic", 8)]
    outcome = _run(tmp_path, speeches, sampler, FakeVision([None]),
                   config=EvidenceRetrievalConfig(frames_per_attempt=4, max_attempts=1))
    assert len(outcome.attempts[0].windows) == 1
    targets = sampler.calls[0]["target_seconds"]
    assert len(targets) == 4
    assert targets[:2] == pytest.approx([4.65, 5.65])
    assert all(0 <= t <= 12 for t in targets)


def test_merged_vision_preserves_gemini_provenance_and_rejects_provider_switch():
    from app.processing.evidence.retrieval import _merge_vision
    original = _vision(frames=3, requests=1).model_copy(update={"model_provider": "gemini", "model_id": "model-a"})
    extra = original.model_copy(update={"frames_analyzed": 2})
    merged = _merge_vision(original, [extra])
    assert (merged.model_provider, merged.model_id) == ("gemini", "model-a")
    assert (merged.frames_analyzed, merged.request_count) == (5, 2)
    for other in [_vision(), extra.model_copy(update={"model_id": "model-b"})]:
        with pytest.raises(ValueError, match="provider and model"):
            _merge_vision(original, [other])


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg required")
def test_clip_preview_then_one_mocked_gemini_batch(tmp_path, monkeypatch, capsys):
    import hashlib
    import sys
    from types import SimpleNamespace

    from app.processing.media import extract_audio
    from app.processing.sampling import SamplingConfig, sample_video
    from scripts import recipealign_replay as replay

    monkeypatch.chdir(tmp_path)
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=size=96x64:rate=8:duration=8", "-f", "lavfi", "-i",
                    "sine=duration=8", "-pix_fmt", "yuv420p", str(clip)], check=True, timeout=30)
    sampled = sample_video(clip, "video-1", tmp_path / "first", config=SamplingConfig(frame_budget=2))
    audio = extract_audio(clip, tmp_path / "audio")
    speech = _transcription([_speech("a", "chop carrots", 2), _speech("b", "slice almonds", 5)])
    speech.audio_sha256 = hashlib.sha256(Path(audio).read_bytes()).hexdigest()
    initial = _vision(frames=2, requests=1).model_copy(update={"model_provider": "gemini", "model_id": "test-model"})
    Path("speech.json").write_text(json.dumps({"status": "transcription_succeeded",
                                             "transcription": speech.model_dump(mode="json")}))
    Path("vision.json").write_text(initial.model_dump_json())
    Path("frames.json").write_text(sampled.model_dump_json())
    argv = ["replay", "--video-id", "video-1", "--clip", str(clip), "--sampling", "frames.json",
            "--transcript", "speech.json", "--vision", "vision.json"]
    monkeypatch.setattr(sys, "argv", argv)
    calls = []

    def generate(**kwargs):
        calls.append(kwargs)
        texts = [p["text"] for p in kwargs["contents"][0]["parts"] if isinstance(p, dict) and
                 p.get("text", "").startswith("Frame ID:")]
        ids = [line.split(";")[0].removeprefix("Frame ID: ") for line in texts]
        assert len(ids) == 4
        return SimpleNamespace(text=json.dumps({"observations": [
            {"kind": "action", "description": "cutting carrots", "confidence": .95,
             "certainty": "visible", "supporting_frame_ids": ids[:2]},
            {"kind": "action", "description": "slicing almonds", "confidence": .95,
             "certainty": "visible", "supporting_frame_ids": ids[2:]},
        ]}))

    monkeypatch.setattr(VisionService, "_gemini_client",
                        lambda self: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    assert replay.main() == 0
    assert "Local preview only" in capsys.readouterr().out
    assert not calls
    live = argv + ["--allow-external-ai", "--confirm-free-tier", "--retrieval-output", "result.json"]
    monkeypatch.setattr(sys, "argv", live)
    monkeypatch.setenv("AI_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy")
    monkeypatch.setenv("GEMINI_MODEL", "test-model")
    monkeypatch.delenv("GEMINI_SMOKE_FREE_TIER_CONFIRMED", raising=False)
    with pytest.raises(SystemExit):
        replay.main()
    assert not calls
    monkeypatch.setenv("GEMINI_SMOKE_FREE_TIER_CONFIRMED", "1")
    assert replay.main() == 0
    assert len(calls) == 1
    result = json.loads(Path("result.json").read_text())
    assert len(result["alignment"]["matches"]) == 2
    assert result["vision"]["model_provider"] == "gemini"
    assert result["inference_requests_used"] == 2 and result["frames_used"] == 6
    assert len(result["attempts"]) == 1
    with pytest.raises(SystemExit):
        replay.main()
    assert len(calls) == 1
