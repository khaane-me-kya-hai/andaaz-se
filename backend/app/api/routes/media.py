"""Issue authenticated private media capabilities for verified sources."""

from urllib.parse import urlsplit

from fastapi import APIRouter

from app.api.auth import Authenticated
from app.api.contracts import (
    ApiId, ConfirmUploadRequest, EvidenceMediaRequest, JobDetail, OriginalMediaRequest,
    PlaybackResponse, RecipeVideoMediaRequest, UploadRequest, UploadResponse,
)
from app.api.errors import PRIVATE_ERRORS, PrivateRoute
from app.api.recipes import recipe_access
from app.api.workflow import Pipeline
from app.processing.graph.contracts import EvidenceNode
from app.storage.drafts import DynamoClarificationRepository

router = APIRouter(tags=["media"], route_class=PrivateRoute, responses=PRIVATE_ERRORS)


@router.post("/videos/upload-url", response_model=UploadResponse, status_code=201)
def create_video_upload_url(request: UploadRequest, actor: Authenticated, pipeline: Pipeline):
    return pipeline.initialize_upload(
        actor.id, request.filename, request.content_type, request.file_size_bytes, sha256=request.sha256,
    )


@router.post("/videos/{source_video_id}/confirm", response_model=JobDetail)
def confirm_video_upload(
    source_video_id: ApiId, actor: Authenticated, pipeline: Pipeline, request: ConfirmUploadRequest | None = None,
):
    record = pipeline.confirm_upload(actor.id, source_video_id)
    draft = DynamoClarificationRepository(pipeline.owner(actor.id)).get_metadata(record.job.id)
    return JobDetail.from_stored(record, draft_available=draft is not None)


@router.post("/media/download-url", response_model=PlaybackResponse)
def create_media_download_url(
    request: OriginalMediaRequest | EvidenceMediaRequest | RecipeVideoMediaRequest,
    actor: Authenticated, pipeline: Pipeline,
):
    if isinstance(request, OriginalMediaRequest):
        try:
            key = pipeline.owner(actor.id).original_key(request.source_video_id)
        except PermissionError:
            raise KeyError("Original unavailable") from None
    else:
        access = recipe_access(pipeline, actor, request.recipe_id)
        revision = request.revision_id or access.published().revision_id
        graph = access.drafts.get_graph(request.recipe_id, revision)
        if graph is None:
            raise KeyError("Recipe revision unavailable")
        owner = access.drafts.owner
        key = owner.original_key(graph.source_video_id)
        if isinstance(request, EvidenceMediaRequest):
            node = next((node for node in graph.nodes if isinstance(node, EvidenceNode)
                         and node.reference.id == request.evidence_id), None)
            if node is None or node.reference.uri is None:
                raise KeyError("Evidence media unavailable")
            owner.check_evidence(graph.source_video_id, key, node.reference)
            uri = urlsplit(node.reference.uri)
            key = uri.path.removeprefix("/") if uri.scheme else node.reference.uri
    expiry = min(pipeline.storage.url_expiration_seconds, 300)
    return PlaybackResponse(
        url=pipeline.storage.generate_presigned_download_url(key, expires_in=expiry), expires_in_seconds=expiry,
    )
