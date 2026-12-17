"""Explicitly approved, five-frame Bedrock vision smoke test for an S3 video."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.core.config import settings
from app.processing.sampling import SamplingConfig, sample_video
from app.processing.vision import VisionService
from app.storage.s3 import get_s3_storage

MAX_SMOKE_FRAMES = 5


def run_smoke(*, s3_key: str, video_id: str, report_path: str | Path) -> dict[str, Any]:
    """Download one existing original, sample at most five frames and invoke Bedrock."""
    if not s3_key.startswith("videos/") or ".." in s3_key.split("/"):
        raise ValueError("The S3 input must be an existing original under videos/")
    report: dict[str, Any] = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "running",
        "aws_region": settings.aws_region,
        "model_id": settings.aws_bedrock_model_id,
        "source": {"s3_key": s3_key, "source_video_id": video_id},
        "frame_limit": MAX_SMOKE_FRAMES,
    }
    try:
        with tempfile.TemporaryDirectory(prefix="andaaz-bedrock-vision-smoke-") as temporary:
            root = Path(temporary)
            storage = get_s3_storage()
            metadata = storage.head_object(s3_key)
            if metadata is None:
                raise ValueError("The requested S3 video object does not exist")
            if metadata.size_bytes > settings.aws_s3_max_video_upload_bytes:
                raise ValueError(
                    f"Video exceeds the configured {settings.aws_s3_max_video_upload_bytes}-byte smoke download limit"
                )
            report["source"]["size_bytes"] = metadata.size_bytes
            video_path = storage.download_file(s3_key, root / Path(s3_key).name)
            sampling = sample_video(
                video_path,
                video_id,
                root / "frames",
                config=SamplingConfig(frame_budget=MAX_SMOKE_FRAMES),
                cache_dir=root / "sampling-cache",
            )
            if len(sampling.frames) > MAX_SMOKE_FRAMES:
                raise RuntimeError("Sampler exceeded the five-frame smoke limit")
            result = VisionService(
                cache_dir=root / "vision-cache",
                max_frames=MAX_SMOKE_FRAMES,
                batch_size=min(settings.aws_bedrock_batch_size, MAX_SMOKE_FRAMES),
                max_requests=MAX_SMOKE_FRAMES,
                max_retries=0,
            ).analyze_sampling_result(sampling)
            report.update({
                "status": "succeeded",
                "sampling_statistics": sampling.statistics.model_dump(mode="json"),
                "result": result.model_dump(mode="json"),
                "live_aws_verified": True,
            })
    except Exception as exc:
        report.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}", "live_aws_verified": False})
    destination = Path(report_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--s3-key", required=True, help="Existing videos/... object key")
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--report", default=".cache/bedrock-vision-smoke-report.json")
    parser.add_argument("--allow-aws", action="store_true", help="Explicitly permit AWS S3 download")
    parser.add_argument("--approve-paid-inference", action="store_true", help="Explicitly approve paid Bedrock inference")
    args = parser.parse_args()
    if not (args.allow_aws and args.approve_paid_inference):
        parser.error("Both --allow-aws and --approve-paid-inference are required")
    report = run_smoke(s3_key=args.s3_key, video_id=args.video_id, report_path=args.report)
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
