"""Replay saved vision and Transcribe smoke results locally. No model or AWS calls."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from app.processing.alignment import align_results
from app.processing.transcription import TranscriptionResult
from app.processing.vision import VisionAnalysisResult


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transcript", type=Path, required=True, help="Completed transcription smoke report")
    parser.add_argument("--vision", type=Path, required=True, help="Saved VisionAnalysisResult JSON")
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--output", type=Path, help="New private JSON file. Existing files are never replaced.")
    args = parser.parse_args()
    try:
        report = json.loads(args.transcript.read_text(encoding="utf-8-sig"))
        if not isinstance(report, dict) or report.get("status") != "transcription_succeeded":
            parser.error("Expected a completed transcription report.")
        speech = TranscriptionResult.model_validate(report.get("transcription"))
        vision = VisionAnalysisResult.model_validate_json(args.vision.read_text(encoding="utf-8-sig"))
        if not (speech.source_video_id == args.video_id == vision.source_video_id):
            parser.error("Source IDs differ. Use reports from the same clip.")
        result = align_results(speech, vision)
        if args.output:
            with args.output.open("x", encoding="utf-8") as destination:
                destination.write(result.model_dump_json(indent=2))
    except FileExistsError:
        parser.error("Output exists. Choose a new name or omit --output.")
    except (OSError, ValidationError, ValueError) as error:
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
    print(f"Recommendations={len(result.retrieval_recommendations)} (no retrieval executed)")
    for item in result.retrieval_recommendations:
        print(f"{item.missing_evidence_type} {item.start_seconds:.2f}-{item.end_seconds:.2f}s  {item.reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
