import json
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from app.processing.media import (
    MediaBinaryNotFoundError,
    MediaProcessingError,
    extract_audio,
    extract_frame,
    extract_frames,
    preprocess_video,
    probe_video,
)
from app.processing.media.models import VideoMetadata


PROBE_DATA = {
    "streams": [
        {
            "codec_type": "video",
            "codec_name": "h264",
            "width": 320,
            "height": 180,
            "avg_frame_rate": "30000/1001",
            "r_frame_rate": "30/1",
            "duration": "2.000000",
        },
        {"codec_type": "audio", "codec_name": "aac"},
    ],
    "format": {"duration": "2.000000"},
}


def _metadata(has_audio: bool = True) -> VideoMetadata:
    return VideoMetadata(
        duration_seconds=2,
        width=320,
        height=180,
        frame_rate=30,
        has_audio=has_audio,
        video_codec="h264",
        audio_codec="aac" if has_audio else None,
    )


def _completed(command: list[str], *, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr=stderr)


def test_probe_video_extracts_metadata_and_uses_argument_list(tmp_path: Path) -> None:
    source = tmp_path / "input.mp4"
    source.write_bytes(b"not decoded by mocked ffprobe")
    captured: dict[str, Any] = {}

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured.update(command=command, kwargs=kwargs)
        return _completed(command, stdout=json.dumps(PROBE_DATA))

    with patch("app.processing.media.ffmpeg.shutil.which", return_value="/usr/bin/ffprobe"), patch(
        "app.processing.media.ffmpeg.subprocess.run", side_effect=fake_run
    ):
        metadata = probe_video(source)

    assert metadata.duration_seconds == 2
    assert metadata.width == 320
    assert metadata.height == 180
    assert metadata.frame_rate == pytest.approx(29.97002997)
    assert metadata.has_audio is True
    assert metadata.video_codec == "h264"
    assert metadata.audio_codec == "aac"
    assert isinstance(captured["command"], list)
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["timeout"] == 30
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"


def test_probe_silent_video_and_invalid_or_corrupt_inputs(tmp_path: Path) -> None:
    source = tmp_path / "silent.mp4"
    source.write_bytes(b"video")
    silent_payload = {"streams": [PROBE_DATA["streams"][0]], "format": {"duration": "2"}}

    with patch("app.processing.media.ffmpeg.shutil.which", return_value="ffprobe"), patch(
        "app.processing.media.ffmpeg.subprocess.run",
        return_value=_completed(["ffprobe"], stdout=json.dumps(silent_payload)),
    ):
        metadata = probe_video(source)
    assert metadata.has_audio is False
    assert metadata.audio_codec is None

    with pytest.raises(MediaProcessingError, match="does not exist"):
        probe_video(tmp_path / "missing.mp4")

    with patch("app.processing.media.ffmpeg.shutil.which", return_value="ffprobe"), patch(
        "app.processing.media.ffmpeg.subprocess.run",
        return_value=subprocess.CompletedProcess(
            ["ffprobe"], 1, stdout="", stderr="Invalid data found when processing input"
        ),
    ), pytest.raises(MediaProcessingError, match="Invalid data found"):
        probe_video(source)


def test_missing_binary_and_timeout_have_actionable_errors(tmp_path: Path) -> None:
    source = tmp_path / "input.mp4"
    source.write_bytes(b"data")
    with patch("app.processing.media.ffmpeg.shutil.which", return_value=None), pytest.raises(
        MediaBinaryNotFoundError, match="Install FFmpeg"
    ):
        probe_video(source)

    with patch("app.processing.media.ffmpeg.shutil.which", return_value="ffprobe"), patch(
        "app.processing.media.ffmpeg.subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd="ffprobe", timeout=0.01),
    ), pytest.raises(MediaProcessingError, match="timeout"):
        probe_video(source, timeout_seconds=0.01)


def test_audio_is_cached_by_content_and_parameters_and_keeps_sync_flags(tmp_path: Path) -> None:
    source = tmp_path / "input.mp4"
    source.write_bytes(b"same-source-content")
    commands: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        if "ffprobe" in Path(command[0]).name:
            return _completed(command, stdout=json.dumps(PROBE_DATA))
        Path(command[-1]).write_bytes(b"RIFF" + b"0" * 100)
        return _completed(command)

    with patch("app.processing.media.ffmpeg.shutil.which", side_effect=lambda binary: binary), patch(
        "app.processing.media.ffmpeg.subprocess.run", side_effect=fake_run
    ):
        first = extract_audio(source, tmp_path / "output")
        second = extract_audio(source, tmp_path / "output")

    assert first == second
    ffmpeg_commands = [command for command in commands if Path(command[0]).name == "ffmpeg"]
    assert len(ffmpeg_commands) == 1
    audio_command = ffmpeg_commands[0]
    assert "-copyts" in audio_command
    assert "-start_at_zero" in audio_command
    assert "aresample=async=1:first_pts=0" in audio_command
    assert audio_command[audio_command.index("-ac") + 1] == "1"
    assert audio_command[audio_command.index("-ar") + 1] == "16000"
    assert audio_command[audio_command.index("-c:a") + 1] == "pcm_s16le"
    assert first is not None and first.is_file()

    source.write_bytes(b"changed-source-content")
    with patch("app.processing.media.ffmpeg.shutil.which", side_effect=lambda binary: binary), patch(
        "app.processing.media.ffmpeg.subprocess.run", side_effect=fake_run
    ):
        changed = extract_audio(source, tmp_path / "output")
    assert changed is not None and changed != first


def test_silent_video_returns_no_audio(tmp_path: Path) -> None:
    source = tmp_path / "silent.mp4"
    source.write_bytes(b"silent video")
    silent_payload = {"streams": [PROBE_DATA["streams"][0]], "format": {"duration": "2"}}
    with patch("app.processing.media.ffmpeg.shutil.which", return_value="ffprobe"), patch(
        "app.processing.media.ffmpeg.subprocess.run",
        return_value=_completed(["ffprobe"], stdout=json.dumps(silent_payload)),
    ):
        assert extract_audio(source, tmp_path / "output") is None


def test_batch_frames_report_actual_timestamps_and_cache_outputs(tmp_path: Path) -> None:
    source = tmp_path / "input.mp4"
    source.write_bytes(b"frame-source")
    metadata = _metadata()
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        Path(command[-1]).write_bytes(b"jpeg data")
        return _completed(command, stderr="[Parsed_showinfo_0] n:0 pts:15 pts_time:0.500000\n")

    with patch("app.processing.media.ffmpeg.probe_video", return_value=metadata), patch(
        "app.processing.media.ffmpeg._resolve_binary", return_value="ffmpeg"
    ), patch("app.processing.media.ffmpeg.subprocess.run", side_effect=fake_run):
        frames = extract_frames(
            source,
            [0.5, 0.5],
            tmp_path / "output",
            max_width=160,
            max_height=120,
        )

    assert frames[0].path == frames[1].path
    assert frames[0].requested_seconds == 0.5
    assert frames[0].actual_seconds == 0.5
    assert len(calls) == 1
    assert "-ss" in calls[0]
    assert "scale='min(iw,160)':'min(ih,120)':force_original_aspect_ratio=decrease,showinfo" in calls[0]
    assert Path(frames[0].path).is_file()


def test_frame_request_validation_and_failed_outputs_are_cleaned(tmp_path: Path) -> None:
    source = tmp_path / "input.mp4"
    source.write_bytes(b"frame-source")
    metadata = _metadata()
    with patch("app.processing.media.ffmpeg.probe_video", return_value=metadata):
        with pytest.raises(ValueError, match="outside the video duration"):
            extract_frame(source, 2, tmp_path / "output")
        with pytest.raises(ValueError, match="max_width"):
            extract_frame(source, 1, tmp_path / "output", max_width=0)

    def fail_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        Path(command[-1]).write_bytes(b"partial")
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="decode error")

    with patch("app.processing.media.ffmpeg.probe_video", return_value=metadata), patch(
        "app.processing.media.ffmpeg._resolve_binary", return_value="ffmpeg"
    ), patch("app.processing.media.ffmpeg.subprocess.run", side_effect=fail_run), pytest.raises(
        MediaProcessingError, match="decode error"
    ):
        extract_frame(source, 1, tmp_path / "output")
    assert list((tmp_path / "output" / ".cache").glob("*.jpg")) == []


def test_near_end_falls_back_to_last_decoded_vfr_frame_and_caches_pts(tmp_path: Path) -> None:
    source = tmp_path / "vfr.mp4"
    source.write_bytes(b"variable frame-rate source")
    metadata = _metadata()
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        Path(command[-1]).write_bytes(b"last-frame")
        if "-sseof" in command:
            return _completed(
                command,
                stderr=(
                    "[Parsed_showinfo_0] pts_time:1.600000\n"
                    "[Parsed_showinfo_0] pts_time:1.800000\n"
                ),
            )
        return _completed(command, stderr="")

    with patch("app.processing.media.ffmpeg.probe_video", return_value=metadata), patch(
        "app.processing.media.ffmpeg._resolve_binary", return_value="ffmpeg"
    ), patch("app.processing.media.ffmpeg.subprocess.run", side_effect=fake_run):
        frame = extract_frame(source, 1.99, tmp_path / "output", max_width=160)
        cached = extract_frame(source, 1.99, tmp_path / "output", max_width=160)

    assert frame.actual_seconds == pytest.approx(1.8)
    assert cached.actual_seconds == pytest.approx(1.8)
    assert frame.path == cached.path
    assert len(calls) == 2
    assert "-ss" in calls[0]
    assert calls[1][calls[1].index("-sseof") + 1] == "-1"
    assert "reverse" in calls[1][calls[1].index("-vf") + 1]


def test_frame_fallback_is_not_used_for_interior_timestamp(tmp_path: Path) -> None:
    source = tmp_path / "vfr.mp4"
    source.write_bytes(b"variable frame-rate source")
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return _completed(command, stderr="")

    with patch("app.processing.media.ffmpeg.probe_video", return_value=_metadata()), patch(
        "app.processing.media.ffmpeg._resolve_binary", return_value="ffmpeg"
    ), patch("app.processing.media.ffmpeg.subprocess.run", side_effect=fake_run), pytest.raises(
        MediaProcessingError, match="no decoded frame timestamp"
    ):
        extract_frame(source, 0.5, tmp_path / "output")
    assert len(calls) == 1


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg and FFprobe are required for the synthetic media integration test",
)
def test_synthetic_video_preprocessing_integration(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    source = tmp_path / "synthetic.mp4"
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
            "testsrc=size=320x180:rate=10:duration=2",
            "-itsoffset",
            "0.25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-vf",
            "select='not(mod(n,3))'",
            "-fps_mode",
            "vfr",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-shortest",
            str(source),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        shell=False,
    )
    assert generation.returncode == 0, generation.stderr

    result = preprocess_video(
        "synthetic-video",
        source,
        tmp_path / "artifacts",
        frame_timestamps_seconds=[0.5, 1.25],
        max_width=160,
        max_height=120,
    )
    assert result.video_metadata.duration_seconds == pytest.approx(2, abs=0.15)
    assert result.video_metadata.width == 320
    assert result.video_metadata.height == 180
    assert result.video_metadata.has_audio is True
    assert result.video_metadata.video_codec
    assert result.video_metadata.audio_codec
    assert result.audio_path is not None
    assert Path(result.audio_path).is_file()
    assert len(result.frames) == 2
    assert all(Path(frame.path).is_file() for frame in result.frames)
    assert result.frames[0].actual_seconds >= 0.5
    assert result.frames[1].actual_seconds >= 1.25
    first_decoded_frame = extract_frame(source, 0, tmp_path / "artifacts")
    assert first_decoded_frame.actual_seconds == pytest.approx(0, abs=1e-6)

    with wave.open(result.audio_path, "rb") as audio:
        assert audio.getframerate() == 16000
        assert audio.getnchannels() == 1
        assert audio.getsampwidth() == 2
        assert audio.getnframes() >= 30000
        assert not any(audio.readframes(1600))

    image_info = subprocess.run(
        [
            shutil.which("ffprobe") or "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            result.frames[0].path,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
        shell=False,
    )
    dimensions = json.loads(image_info.stdout)["streams"][0]
    assert dimensions["width"] <= 160
    assert dimensions["height"] <= 120
    assert result.source_video_id == "synthetic-video"
    assert result.original_video_path == str(source.resolve())
    assert len(result.generated_artifact_paths) == 3

    last_requested = result.video_metadata.duration_seconds - 0.01
    last_frame = extract_frame(
        source,
        last_requested,
        tmp_path / "artifacts",
        max_width=160,
        max_height=120,
    )
    assert last_frame.actual_seconds < last_frame.requested_seconds
    assert last_frame.actual_seconds < result.video_metadata.duration_seconds
