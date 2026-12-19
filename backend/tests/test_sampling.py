from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from app.processing.media.models import ExtractedFrame, VideoMetadata
from app.processing.sampling import (
    SamplingConfig,
    SamplingError,
    sample_timestamp_window,
    sample_video,
)
from app.processing.sampling.scoring import (
    _Candidate,
    _analyze_candidates,
    _choose_candidates,
    _hash_distance,
    _histogram_difference,
    _motion_score,
)


def candidate(
    timestamp: float,
    score: float = 0.0,
    *,
    perceptual_hash: int | None = None,
    scene_transition: bool = False,
) -> _Candidate:
    return _Candidate(
        requested_seconds=timestamp,
        importance_score=score,
        frame_difference_score=score,
        histogram_difference_score=score,
        motion_score=score,
        scene_transition=scene_transition,
        perceptual_hash=perceptual_hash if perceptual_hash is not None else round(timestamp),
    )


def metadata(duration: float = 8.0) -> VideoMetadata:
    return VideoMetadata(
        duration_seconds=duration,
        width=160,
        height=90,
        frame_rate=10,
        has_audio=False,
        video_codec="mpeg4",
    )


def test_histogram_and_hash_metrics_detect_visual_change() -> None:
    black = np.zeros((40, 60), dtype=np.uint8)
    white = np.full((40, 60), 255, dtype=np.uint8)
    assert _histogram_difference(black, white) > 0.9
    assert _hash_distance(0, 0b1011) == 3
    moving_left = np.zeros((64, 64), dtype=np.uint8)
    moving_right = np.zeros((64, 64), dtype=np.uint8)
    moving_left[20:35, 20:35] = 255
    moving_right[20:35, 24:39] = 255
    assert _motion_score(moving_left, moving_right) > 0


def test_short_video_selects_its_only_candidate() -> None:
    selected, suppressed = _choose_candidates(
        [candidate(0)],
        frame_budget=30,
        baseline_fraction=0.25,
        duplicate_distance=2,
        min_timestamp_separation_seconds=0.05,
    )
    assert selected == [(0, "beginning")]
    assert suppressed == 0


def test_candidate_scoring_flags_large_scene_transition(tmp_path: Path) -> None:
    black = np.zeros((90, 160, 3), dtype=np.uint8)
    white = np.full((90, 160, 3), 255, dtype=np.uint8)
    frames = [black, black, white, white, black]
    capture = FakeCapture(frames, [index / 2 for index in range(5)])
    with patch("app.processing.sampling.scoring.cv2.VideoCapture", return_value=capture):
        candidates, _, _ = _analyze_candidates(
            tmp_path / "scene.mp4",
            duration_seconds=2,
            frame_rate=2,
            interval_seconds=0.5,
            max_candidates=10,
            analysis_width=80,
            analysis_height=45,
        )
    assert any(candidate.scene_transition for candidate in candidates)


def test_selection_obeys_budget_and_preserves_temporal_coverage_deterministically() -> None:
    candidates = [candidate(float(index), 0.05 if index % 2 else 0.2) for index in range(20)]
    first, suppressed = _choose_candidates(
        candidates,
        frame_budget=6,
        baseline_fraction=0.5,
        duplicate_distance=0,
        min_timestamp_separation_seconds=0.01,
    )
    second, second_suppressed = _choose_candidates(
        candidates,
        frame_budget=6,
        baseline_fraction=0.5,
        duplicate_distance=0,
        min_timestamp_separation_seconds=0.01,
    )
    assert first == second
    assert suppressed == second_suppressed
    assert len(first) <= 6
    assert first[0] == (0, "beginning")
    assert first[-1] == (19, "ending")
    assert sum(reason == "temporal_coverage" for _, reason in first) >= 1


def test_selection_suppresses_near_duplicate_important_frames() -> None:
    candidates = [
        candidate(0, perceptual_hash=0),
        candidate(1, 0.9, perceptual_hash=0b1),
        candidate(2, 0.8, perceptual_hash=0b11),
        candidate(3, 0.1, perceptual_hash=0b1111111111111111),
        candidate(4, perceptual_hash=0b1111111111111111),
    ]
    selected, suppressed = _choose_candidates(
        candidates,
        frame_budget=4,
        baseline_fraction=0.25,
        duplicate_distance=2,
        min_timestamp_separation_seconds=0,
    )
    assert len(selected) <= 4
    assert suppressed >= 1
    assert selected[0][0] == 0
    assert selected[-1][0] == 4


class FakeCapture:
    def __init__(self, frames: list[np.ndarray], timestamps: list[float]) -> None:
        self.frames = frames
        self.timestamps = timestamps
        self.index = -1
        self.released = False

    def isOpened(self) -> bool:
        return True

    def read(self) -> tuple[bool, np.ndarray | None]:
        self.index += 1
        if self.index >= len(self.frames):
            return False, None
        return True, self.frames[self.index]

    def get(self, _property: int) -> float:
        return self.timestamps[self.index] * 1000 if self.index >= 0 else 0

    def release(self) -> None:
        self.released = True


def test_opencv_candidate_scan_is_sparse_and_releases_capture(tmp_path: Path) -> None:
    frames = [np.full((90, 160, 3), index * 15, dtype=np.uint8) for index in range(11)]
    capture = FakeCapture(frames, [index / 2 for index in range(11)])
    with patch("app.processing.sampling.scoring.cv2.VideoCapture", return_value=capture):
        candidates, effective_interval, decoded_count = _analyze_candidates(
            tmp_path / "input.mp4",
            duration_seconds=5,
            frame_rate=2,
            interval_seconds=1,
            max_candidates=5,
            analysis_width=80,
            analysis_height=45,
        )
    assert decoded_count == 11
    assert len(candidates) <= 5
    assert effective_interval >= 1
    assert candidates[0].requested_seconds == 0
    assert candidates[-1].requested_seconds <= 5
    assert capture.released


def test_sample_video_caches_results_and_returns_shared_evidence(tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"sample bytes")
    output = tmp_path / "frames"
    candidates = [candidate(float(index), 0.2 + index / 10) for index in range(5)]

    def fake_extract(_source: Path, timestamps: list[float], output_dir: Path, **kwargs: object) -> list[ExtractedFrame]:
        del kwargs
        output_dir.mkdir(parents=True, exist_ok=True)
        result = []
        for index, timestamp in enumerate(timestamps):
            image = output_dir / f"frame-{index}.jpg"
            image.write_bytes(b"jpeg")
            result.append(ExtractedFrame(path=str(image), requested_seconds=timestamp, actual_seconds=timestamp))
        return result

    with (
        patch("app.processing.sampling.sampler.probe_video", return_value=metadata(5)),
        patch("app.processing.sampling.sampler._analyze_candidates", return_value=(candidates, 1.0, 50)),
        patch("app.processing.sampling.sampler.extract_frames", side_effect=fake_extract) as extract,
    ):
        first = sample_video(source, "video-1", output, config=SamplingConfig(frame_budget=3))
        second = sample_video(source, "video-1", output, config=SamplingConfig(frame_budget=3))
        third = sample_video(
            source,
            "video-1",
            output,
            config=SamplingConfig(frame_budget=2, interval_seconds=1.0),
        )

    assert first.statistics.selected_count <= 3
    assert first.statistics.cache_hit is False
    assert second.statistics.cache_hit is True
    assert third.statistics.cache_hit is False
    assert extract.call_count == 2
    reference = first.frames[0].to_evidence_reference()
    assert reference.source_id == "video-1"
    assert reference.start_seconds == first.frames[0].actual_seconds
    assert reference.uri == first.frames[0].frame_path


def test_targeted_window_excludes_selected_frames(tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"targeted bytes")
    candidates = [candidate(float(index), 0.1 * index) for index in range(1, 5)]
    video_hash = __import__("hashlib").sha256(source.read_bytes()).hexdigest()
    previously_selected = f"frame-{video_hash[:12]}-{2000:012d}"
    extracted_requests: list[float] = []

    def fake_extract(_source: Path, timestamps: list[float], output_dir: Path, **kwargs: object) -> list[ExtractedFrame]:
        del kwargs
        extracted_requests.extend(timestamps)
        output_dir.mkdir(parents=True, exist_ok=True)
        result = []
        for index, timestamp in enumerate(timestamps):
            image = output_dir / f"target-{index}.jpg"
            image.write_bytes(b"jpeg")
            result.append(ExtractedFrame(path=str(image), requested_seconds=timestamp, actual_seconds=timestamp))
        return result

    with (
        patch("app.processing.sampling.sampler.probe_video", return_value=metadata(6)),
        patch("app.processing.sampling.sampler._analyze_candidates", return_value=(candidates, 1.0, 60)),
        patch("app.processing.sampling.sampler.extract_frames", side_effect=fake_extract),
    ):
        result = sample_timestamp_window(
            source,
            "video-2",
            tmp_path / "frames",
            1,
            4,
            interval_seconds=1,
            frame_budget=4,
            exclude_frame_ids=[previously_selected],
        )
    assert result.statistics.analysis_window_start_seconds == 1
    assert result.statistics.analysis_window_end_seconds == 4
    assert len(result.frames) <= 4
    assert all(1 <= value <= 4 and value != 2 for value in extracted_requests)


def test_targeted_window_rejects_invalid_exclusion_timestamps(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="excluded timestamps"):
        sample_timestamp_window(
            tmp_path / "not-needed.mp4",
            "video-3",
            tmp_path / "frames",
            0,
            1,
            exclude_timestamps_seconds=[float("nan")],
        )


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg and FFprobe are required for the synthetic adaptive sampling integration test",
)
def test_synthetic_video_sampling_and_targeted_window_integration(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    source = tmp_path / "synthetic-sampling.mp4"
    generation = subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=10:duration=4",
            "-vf",
            "select='not(mod(n,2))'",
            "-fps_mode",
            "vfr",
            "-c:v",
            "mpeg4",
            str(source),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert generation.returncode == 0, generation.stderr

    result = sample_video(
        source,
        "synthetic-cooking-video",
        tmp_path / "selected",
        config=SamplingConfig(interval_seconds=0.4, frame_budget=5),
    )
    assert 1 <= len(result.frames) <= 5
    assert result.frames[0].selection_reason == "beginning"
    assert result.frames[-1].selection_reason == "ending"
    assert all(Path(frame.frame_path).is_file() for frame in result.frames)
    assert all(0 <= frame.actual_seconds < result.statistics.duration_seconds for frame in result.frames)

    window = sample_timestamp_window(
        source,
        "synthetic-cooking-video",
        tmp_path / "targeted",
        1,
        2,
        interval_seconds=0.25,
        frame_budget=3,
        exclude_timestamps_seconds=[1.0],
    )
    assert len(window.frames) <= 3
    assert all(1 <= frame.requested_seconds <= 2 for frame in window.frames)
    assert all(abs(frame.requested_seconds - 1.0) > 0.05 for frame in window.frames)


def test_small_budget_reserves_distinct_middle_frame_even_when_edge_scores_higher():
    candidates = [candidate(0, perceptual_hash=0), candidate(6, .99, perceptual_hash=7),
                  candidate(18, .95, perceptual_hash=1), candidate(24, .5, perceptual_hash=63),
                  candidate(45, perceptual_hash=1023)]
    selected, _ = _choose_candidates(candidates, frame_budget=3, baseline_fraction=.25,
                                     duplicate_distance=2, min_timestamp_separation_seconds=.05)
    assert selected == [(0, "beginning"), (3, "temporal_coverage"), (4, "ending")]


def test_narration_targets_are_cache_scoped_and_inside_the_window(tmp_path):
    source = tmp_path / "source.mp4"
    source.write_bytes(b"targeted video")
    candidates = [candidate(float(i)) for i in range(1, 10)]

    def extract(_source, timestamps, output_dir, **kwargs):
        frames = []
        for t in timestamps:
            path = output_dir / f"{t}.jpg"
            path.write_bytes(b"jpeg")
            frames.append(ExtractedFrame(path=str(path), requested_seconds=t, actual_seconds=t))
        return frames

    def select(targets):
        return sample_timestamp_window(source, "test", tmp_path / "out", 1, 9, frame_budget=2,
                                       target_seconds=targets, exclude_timestamps_seconds=[4])

    with (
        patch("app.processing.sampling.sampler.probe_video", return_value=metadata(10)),
        patch("app.processing.sampling.sampler._analyze_candidates", return_value=(candidates, 1., 60)),
        patch("app.processing.sampling.sampler.extract_frames", side_effect=extract),
    ):
        first = select([3, 5])
        assert [f.actual_seconds for f in first.frames] == [3, 5]
        assert select([3, 5]).statistics.cache_hit
        second = select([4, 8])
        assert not second.statistics.cache_hit
        assert [f.actual_seconds for f in second.frames] == [3, 8]
        with pytest.raises(ValueError):
            select([12])
