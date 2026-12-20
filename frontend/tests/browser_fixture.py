"""Opt-in loopback browser fixture. Reuses real FastAPI services with the API test fakes."""

from argparse import ArgumentParser
from email import policy
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

import uvicorn
from fastapi import HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response

from test_pipeline_api import APIHarness
from app.api.auth import get_api_settings
from app.api.workflow import get_workflow
from app.core.config import settings
from app.main import app

ORIGIN = "http://127.0.0.1:8108"
app.add_middleware(
    CORSMiddleware, allow_origins=["http://127.0.0.1:3108"],
    allow_methods=["GET", "POST"], allow_headers=["range"],
)


def run(root: Path, *, translator: bool):
    # This fixture uses only fake Bedrock responses; ignore provider values from a developer's root .env.
    settings.ai_provider = "bedrock"
    harness = APIHarness(root)
    if translator:
        harness.pipeline_config.cooksync_camera_enabled = True
        harness.pipeline = harness.new_workflow()
    harness.bedrock.responses = ["empty", "supported", "supported", "supported"] if translator else ["empty", "supported"]
    harness.extra_quantity = translator
    if translator:
        # Two source-grounded synthetic steps exercise actual manual API progression.
        import json
        transcribe = harness.transcribe.start_transcription_job
        def two_step_speech(**request):
            response = transcribe(**request)
            key = request["OutputKey"]
            payload = json.loads(harness.media.objects[key][0])
            payload["results"]["items"].extend([
                {"type": "pronunciation", "start_time": start, "end_time": end,
                 "alternatives": [{"content": text, "confidence": "0.99"}]}
                for text, start, end in [("Then", "1.70", "1.85"), ("lower", "1.85", "2.10"), ("heat", "2.10", "2.40")]
            ])
            harness.media.objects[key] = (json.dumps(payload).encode(), {})
            return response
        harness.transcribe.start_transcription_job = two_step_speech
        agent = harness.agent
        def two_step_agent(message, **kwargs):
            result = agent(message, **kwargs)
            records = json.loads(message)["source_data"]["records"]
            segment = next(item for item in records if item["text"] == "Then lower heat")
            refs = [item[0] for item in segment["evidence"]]
            result["claims"].extend([
                {"id": "action-2", "kind": "action", "basis": "stated", "source_text": "Then lower heat", "evidence_ids": refs},
                {"id": "then-lower", "kind": "action_dependency", "basis": "stated", "source_text": "Then lower heat",
                 "evidence_ids": refs, "related_claim_ids": ["stir", "action-2"]},
            ])
            return result
        harness.agent = two_step_agent
    app.dependency_overrides[get_api_settings] = lambda: harness.config
    app.dependency_overrides[get_workflow] = lambda: harness.pipeline

    if translator:
        from app.api.routes import cooksync
        import json
        import re
        from app.processing.vision import VisionService, VisionError
        class CameraProvider:
            calls = 0
            def converse(self, **request):
                self.calls += 1
                if self.calls == 1:
                    raise VisionError("Synthetic provider outage")
                text = " ".join(part.get("text", "") for part in request["messages"][0]["content"])
                frame_id = re.search(r"Selected camera frame ID: ([^.]+)", text).group(1)
                findings = [{"kind": "colour_texture", "description": "Pale onion pieces are visible in the pan.",
                    "certainty": "visible", "confidence": 0.92, "supporting_frame_ids": [frame_id]}]
                return {"output": {"message": {"content": [{"text": json.dumps({"observations": findings})}]}},
                        "usage": {"inputTokens": 10, "outputTokens": 35}}
        camera_providers = {}
        class MockCameraVision(VisionService):
            def __init__(self, **kwargs):
                assert kwargs["max_frames"] == 1 and kwargs["max_requests"] == 1 and kwargs["max_retries"] == 0
                super().__init__(**{**kwargs, "cache_dir": root / "camera"})
            def analyze_camera_image(self, image_bytes, **kwargs):
                self._client_instance = camera_providers.setdefault(kwargs["session_id"], CameraProvider())
                return super().analyze_camera_image(image_bytes, **kwargs)
        cooksync.VisionService = MockCameraVision

    issue = harness.media.generate_presigned_post
    intents = {}
    signatures = {}

    def presign_post(**kwargs):
        result = issue(**kwargs)
        intents[kwargs["Key"]] = result["fields"]
        if translator:
            source = result["fields"]["x-amz-meta-source-video-id"]
            harness.config.api_reviewer_grants = {"expert": {source: "owner"}}
        return {**result, "url": ORIGIN + "/fixture/upload"}

    def presign_get(operation, *, Params, ExpiresIn):
        key = Params["Key"]
        signature = uuid4().hex
        signatures[signature] = (key, monotonic() + ExpiresIn)
        return ORIGIN + "/fixture/media/" + signature

    harness.media.generate_presigned_post = presign_post
    harness.media.generate_presigned_url = presign_get

    @app.post("/fixture/upload")
    async def upload(request: Request):
        if "authorization" in request.headers or "cookie" in request.headers:
            raise HTTPException(400, "Unexpected credential on direct fixture upload")
        content_type = request.headers["content-type"].encode()
        multipart = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type + b"\r\n\r\n" + await request.body()
        )
        parts = list(multipart.iter_parts())
        fields = {part.get_param("name", header="content-disposition"): part.get_content() for part in parts[:-1]}
        key = fields.get("key")
        if key not in intents or fields != intents[key] or parts[-1].get_param(
            "name", header="content-disposition"
        ) != "file":
            raise HTTPException(403, "Fixture upload fields did not match its signed intent")
        harness.media.objects[key] = (
            parts[-1].get_payload(decode=True),
            {"source-video-id": fields["x-amz-meta-source-video-id"]},
        )
        harness.media.content_types[key] = fields["Content-Type"]
        return Response(status_code=204)

    @app.get("/fixture/media/{signature}")
    async def media(signature: str):
        if signature not in signatures or signatures[signature][1] <= monotonic():
            raise HTTPException(403, "Fixture media link expired")
        key, _ = signatures[signature]
        path = root / signature
        path.write_bytes(harness.media.objects[key][0])
        return FileResponse(path, media_type=harness.media.content_types.get(key), headers={"Cache-Control": "no-store"})

    @app.post("/fixture/expire/{signature}")
    async def expire(signature: str):
        signatures.pop(signature, None)
        return Response(status_code=204)

    print("Andaaz Se browser test fixture. Synthetic media and fake AWS clients only.", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=8108)


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--translator", action="store_true", help="Enable the two-measurement family translation journey")
    args = parser.parse_args()
    temporary_root = Path(__file__).resolve().parents[2] / ".cache"
    temporary_root.mkdir(parents=True, exist_ok=True)
    # Keep nested FFmpeg paths short on Windows, where the system temp path can exceed MAX_PATH.
    with TemporaryDirectory(prefix="browser-", dir=temporary_root) as directory:
        run(Path(directory), translator=args.translator)
