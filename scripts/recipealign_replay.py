"""Replay saved evidence offline. Optionally preview or authorize one Gemini retrieval batch."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from app.core.config import Settings
from app.processing.alignment import AlignmentResult, align_results
from app.processing.evidence import EvidenceRetrievalConfig, run_adaptive_retrieval
from app.processing.media import MediaProcessingError, extract_audio, probe_video
from app.processing.sampling import SamplingConfig, SamplingError, SamplingResult, sample_timestamp_window
from app.processing.sampling.scoring import _sha256_file
from app.processing.transcription import TranscriptionResult
from app.processing.vision import VisionAnalysisResult, VisionError, VisionService


class _InputMismatch(ValueError):
    """Local checks with fixed messages, safe to display."""


class _PreviewReady(Exception):
    """Stop at the sampler boundary before inference."""


def _retrieve(args, speech: TranscriptionResult, vision: VisionAnalysisResult,
              initial: AlignmentResult) -> tuple[AlignmentResult, VisionAnalysisResult]:
    sampling = SamplingResult.model_validate_json(args.sampling.read_text(encoding="utf-8-sig"))
    clip = args.clip.resolve(strict=True)
    info = probe_video(clip)
    if info.duration_seconds > 60 or not info.has_audio:
        raise _InputMismatch("Expected a short clip with audio")
    digest = _sha256_file(clip)
    frame_ids = {frame.frame_id for frame in sampling.frames}
    if (not frame_ids or len(frame_ids) != vision.frames_analyzed or sampling.source_video_id != args.video_id
            or any(frame.source_video_id != args.video_id or
                   frame.frame_id != f"frame-{digest[:12]}-{round(frame.actual_seconds * 1000):012d}"
                   for frame in sampling.frames)
            or any(ref.id not in frame_ids for event in vision.visual_events for ref in event.evidence
                   if ref.source_kind.value == "visual")):
        raise _InputMismatch("Initial frames and clip differ")
    if vision.model_provider != "gemini" or vision.frames_analyzed >= 30 or vision.request_count >= 10:
        raise _InputMismatch("Expected a Gemini report with remaining budget")
    work = Path(".cache/recipealign") / digest[:16]
    work.mkdir(parents=True, exist_ok=True)
    audio = extract_audio(clip, work)
    if audio is None or _sha256_file(Path(audio)) != speech.audio_sha256:
        raise _InputMismatch("The transcript belongs to different audio")
    live = args.allow_external_ai
    if vision.frames_analyzed != len(sampling.frames) or any(
        id_ not in frame_ids for obs in vision.observations for id_ in obs.supporting_frame_ids
    ):
        raise _InputMismatch("Initial evidence does not match the sampling report")
    if live:
        if (os.getenv("AI_PROVIDER") != "gemini" or not os.getenv("GEMINI_API_KEY")
                or os.getenv("GEMINI_MODEL") != vision.model_id
                or os.getenv("GEMINI_SMOKE_FREE_TIER_CONFIRMED") != "1"):
            raise _InputMismatch("Check provider, model, key and free-tier confirmation")
        if args.retrieval_output.exists():
            raise FileExistsError
        if not args.retrieval_output.parent.is_dir():
            raise _InputMismatch("Output directory missing")

    def sample(*positional, **kwargs):
        sampled = sample_timestamp_window(*positional, **kwargs, config=SamplingConfig(
            frame_budget=kwargs["frame_budget"], interval_seconds=kwargs["interval_seconds"],
            max_output_width=640, max_output_height=360,
        ))
        print("Selected seconds:", [round(f.actual_seconds, 3) for f in sampled.frames])
        if not live:
            for frame in sampled.frames:
                print("Preview:", frame.frame_path)
            raise _PreviewReady
        return sampled

    budget = min(30, vision.frames_analyzed + 4)
    service = VisionService(
        config=Settings(ai_provider="gemini", gemini_model=vision.model_id),
        external_ai_consent=live, cache_dir=work / "vision",
        max_frames=budget, max_requests=1, max_retries=0, batch_size=4, max_output_tokens=2048,
    )
    try:
        outcome = run_adaptive_retrieval(
            clip, work / "frames", info.duration_seconds, speech, sampling, vision, service,
            alignment=initial, sample_window=sample, persist_evidence=False,
            config=EvidenceRetrievalConfig(max_attempts=1, total_frame_budget=budget,
                frames_per_attempt=4, total_inference_request_budget=vision.request_count + 1),
        )
    except _PreviewReady:
        print("Local preview only. No frames sent.")
        return initial, vision
    if live:
        with args.retrieval_output.open("x", encoding="utf-8") as destination:
            destination.write(outcome.model_dump_json(indent=2))
        print(f"Before={len(initial.matches)} After={len(outcome.alignment.matches)} "
              f"NewRequests={outcome.inference_requests_used - vision.request_count} Status={outcome.status}")
    return outcome.alignment, outcome.vision


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcript", type=Path, required=True, help="Completed transcription smoke report")
    parser.add_argument("--vision", type=Path, required=True, help="Saved VisionAnalysisResult JSON")
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--output", type=Path, help="New private JSON file. Existing files are never replaced.")
    parser.add_argument("--clip", type=Path, help="Local clip, up to 60s. Preview only by default.")
    parser.add_argument("--sampling", type=Path, help="Original SamplingResult JSON")
    parser.add_argument("--allow-external-ai", action="store_true", help="Send up to four selected frames to Gemini")
    parser.add_argument("--confirm-free-tier", action="store_true")
    parser.add_argument("--retrieval-output", type=Path, help="New private file for the full retrieval result")
    args = parser.parse_args()
    live = (args.allow_external_ai, args.confirm_free_tier, args.retrieval_output)
    if bool(args.clip) != bool(args.sampling):
        parser.error("Supply --clip and --sampling together")
    if any(live) and not (args.clip and all(live) and not args.output):
        parser.error("Retrieval requires clip, sampling, both confirmations and --retrieval-output instead of --output")
    try:
        report = json.loads(args.transcript.read_text(encoding="utf-8-sig"))
        if not isinstance(report, dict) or report.get("status") != "transcription_succeeded":
            parser.error("Expected a completed transcription report.")
        speech = TranscriptionResult.model_validate(report.get("transcription"))
        vision = VisionAnalysisResult.model_validate_json(args.vision.read_text(encoding="utf-8-sig"))
        if not (speech.source_video_id == args.video_id == vision.source_video_id):
            parser.error("Source IDs differ. Use reports from the same clip.")
        result = align_results(speech, vision)
        if args.clip:
            result, vision = _retrieve(args, speech, vision, result)
        if args.output:
            with args.output.open("x", encoding="utf-8") as destination:
                destination.write(result.model_dump_json(indent=2))
    except FileExistsError:
        parser.error("Output exists. Choose a new name or run the local preview.")
    except _InputMismatch as error:
        parser.error(str(error))
    except VisionError as error:
        # Never expose SDK messages, private labels or credential values.
        cause = error.__cause__
        code = getattr(cause, "code", None)
        parser.error(f"Vision failed ({type(error).__name__}, HTTP {code if isinstance(code, int) else '-'})")
    except (SamplingError, MediaProcessingError, OSError, ValidationError, ValueError) as error:
        parser.error(f"Check report files, evidence and output location ({type(error).__name__}).")

    print(f"Speech={len(speech.speech_events)} Visual={len(vision.visual_events)} "
          f"Groups={len(result.aligned_events)} Matches={len(result.matches)}")
    print(f"Unmatched speech={len(result.unmatched_speech_event_ids)} "
          f"Unmatched visual={len(result.unmatched_visual_event_ids)}")
    spoken = {event.id: event for event in speech.speech_events}
    seen = {event.id: event for event in vision.visual_events}
    for pair in result.matches:
        s, v = spoken[pair.speech_event_id], seen[pair.visual_event_id]
        print(f"Speech {s.start_seconds:.2f}-{s.end_seconds:.2f}s / visual "
              f"{v.start_seconds:.2f}-{v.end_seconds:.2f}s  {pair.reason}  score={pair.score:.3f}")
    for reason, count in sorted(Counter(p.reason for p in result.rejected_pairs).items()):
        print(f"Rejected {count}: {reason}")
    print(f"Recommendations={len(result.retrieval_recommendations)}")
    for item in result.retrieval_recommendations:
        print(f"{item.missing_evidence_type} {item.start_seconds:.2f}-{item.end_seconds:.2f}s  {item.reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
