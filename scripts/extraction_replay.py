"""Replay private saved evidence. Offline unless both Gemini switches are supplied."""

import argparse
from collections import Counter
from hashlib import sha256
import os
from pathlib import Path

from app.agents import ExtractionConfig, ExtractionOutcome, ExtractionService
from app.agents.grounding import collect_evidence
from app.agents.procedure_recovery import supplement_actions
from app.core.config import Settings
from app.processing.graph import build_cookgraph
from app.processing.orchestration import ProcessingOutcome
from app.processing.verification import validate_cookgraph


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--allow-external-ai", action="store_true")
    parser.add_argument("--confirm-free-tier", action="store_true")
    parser.add_argument("--retry-incomplete", action="store_true",
                        help="Use the source-selector version after an earlier incomplete run.")
    parser.add_argument("--recover-once", action="store_true",
                        help="Allow one extra extraction call only when the first draft fails validation.")
    parser.add_argument("--action-donor", type=Path,
                        help="Offline reuse of grounded actions from a prior saved extraction.")
    parser.add_argument("--retry-procedure", action="store_true",
                        help="One new versioned replay when an existing draft lacks actions.")
    args = parser.parse_args()
    if args.retry_procedure and args.action_donor:
        parser.error("Choose offline action reuse or a new procedure replay.")
    if args.action_donor and args.allow_external_ai:
        parser.error("Prior-action recovery is offline.")
    if args.recover_once and not args.allow_external_ai:
        parser.error("Recovery requires external extraction consent.")
    if args.allow_external_ai != args.confirm_free_tier:
        parser.error("Both switches are required for external extraction.")
    data = args.input.read_bytes()
    outcome = ProcessingOutcome.model_validate_json(data)
    refs, records = collect_evidence(outcome)
    if not records or not outcome.alignment or not outcome.vision:
        parser.error("Expected saved alignment, vision and source records.")
    model = outcome.vision.model_id
    if outcome.vision.model_provider != "gemini":
        parser.error("Expected Gemini vision evidence.")
    folder = args.input.parent / ("replay-" + sha256(data).hexdigest()[:16])
    # Respect all old locks and successful drafts. Allow one new versioned
    # attempt only after a recorded failure from the previous implementation.
    if (folder / "failure.json").is_file() and not (folder / "extraction.json").exists():
        folder = folder.with_name(folder.name + "-grounding-v2")
    saved = folder / "extraction.json"
    if args.retry_incomplete:
        previous = ExtractionOutcome.model_validate_json(saved.read_bytes()) if saved.exists() else None
        if previous is not None and previous.status != "partial":
            print("Existing complete extraction will be reused.")
        elif previous is not None or (folder / "failure.json").is_file():
            folder = folder.with_name(folder.name + "-source-selectors")
            saved = folder / "extraction.json"
        elif (folder / "attempt.lock").exists():
            parser.error("A previous attempt is interrupted; inspect its folder first.")
    if args.retry_procedure:
        if not saved.is_file():
            parser.error("Expected a saved actionless draft.")
        prior = ExtractionOutcome.model_validate_json(saved.read_bytes())
        if prior.status != "draft" or any(c.kind == "action" for c in prior.claims):
            parser.error("This replay is only for an existing actionless draft.")
        folder = folder.with_name(folder.name + "-action-retry")
        saved = folder / "extraction.json"
    if args.action_donor:
        if not saved.is_file():
            parser.error("Expected a saved actionless extraction; use --retry-incomplete if needed.")
        original = ExtractionOutcome.model_validate_json(saved.read_bytes())
        donor = ExtractionOutcome.model_validate_json(args.action_donor.read_bytes())
        folder = folder.with_name(folder.name + "-procedure")
        saved = folder / "extraction.json"
        if not saved.exists():
            try:
                recovered = supplement_actions(outcome, original, donor)
            except ValueError:
                parser.error("Prior actions could not be grounded against this saved evidence.")
            folder.mkdir(exist_ok=True)
            with saved.open("x", encoding="utf-8") as file:
                file.write(recovered.model_dump_json(indent=2))
            print("Reused prior grounded actions offline.")
    print("Video:", outcome.job.source_video_id, "Evidence:", len(refs),
          "Groups:", len(outcome.alignment.aligned_events), "Unresolved:", len(outcome.unresolved))
    print("Model:", model, "Output:", folder)
    if saved.exists():
        result = ExtractionOutcome.model_validate_json(saved.read_bytes())
        if (result.job_id != outcome.job.id or result.source_video_id != outcome.job.source_video_id
                or result.model_provider != "gemini" or result.model_id != model):
            parser.error("Saved draft does not belong to this run.")
        print("Reusing saved extraction. No external request.")
    elif not args.allow_external_ai:
        print("Offline preflight passed. No extraction requested.")
        return 0
    else:
        if (os.getenv("AI_PROVIDER") != "gemini" or os.getenv("GEMINI_MODEL") != model
                or not os.getenv("GEMINI_API_KEY")):
            parser.error("Check Gemini provider, model and key.")
        folder.mkdir(exist_ok=True)
        settings = Settings(ai_provider="gemini", gemini_model=model, gemini_api_key=os.environ["GEMINI_API_KEY"])
        service = ExtractionService(aws_config=settings, config=ExtractionConfig(max_recovery_attempts=int(args.recover_once), require_actions=True))
        with (folder / "attempt.lock").open("x") as lock:
            lock.write("Bounded live replay started. Inspect results before intentionally retrying.")
        result = service.extract(outcome, external_ai_consent=True)
        print("Attempts:", result.attempts, "Status:", result.status)
        if result.status not in {"draft", "partial"} or not result.claims:
            print("Issue:", result.issue)
            (folder / "failure.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
            return 1
        with saved.open("x", encoding="utf-8") as file:
            file.write(result.model_dump_json(indent=2))
    if not result.claims or result.status not in {"draft", "partial"}:
        parser.error("No usable draft.")
    if result.issue:
        print("Review:", result.issue)
    print("Claims:", len(result.claims), dict(Counter(c.kind for c in result.claims)))
    graph = build_cookgraph(result)
    doc = graph.document
    print("Nodes:", len(doc.nodes), "Edges:", len(doc.edges), "Rejected:", len(doc.rejected_claims))
    validation = validate_cookgraph(graph)
    for name, value in [("cookgraph.json", doc), ("validation.json", validation)]:
        path = folder / name
        if not path.exists():
            with path.open("x", encoding="utf-8") as file:
                file.write(value.model_dump_json(indent=2))
    print("TacitVerify:", validation.status, "Checkpoints:", len(validation.checkpoints))
    print("Rules:", dict(Counter(i.rule_id for i in validation.issues)))
    print("Questions:", len(validation.clarification_requests))
    return 0 if doc.nodes and validation.status != "failed" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except FileExistsError:
        raise SystemExit("Attempt already started. Inspect the replay folder before retrying.")
    except Exception as exc:
        raise SystemExit("Replay stopped: " + type(exc).__name__) from None
