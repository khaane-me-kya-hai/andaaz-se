"""S3-backed media URL endpoints."""

from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.storage.s3 import (
    InvalidVideoUpload,
    S3ConfigurationError,
    S3ObjectNotFoundError,
    S3Storage,
    S3StorageError,
    VideoTooLargeError,
    get_s3_storage,
)
from app.schemas import ContractId

router = APIRouter(tags=["media"])


class VideoUploadUrlRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=100)
    file_size_bytes: int = Field(gt=0)
    sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")


class VideoUploadUrlResponse(BaseModel):
    source_video_id: ContractId
    object_key: str
    url: str
    fields: dict[str, str]
    expires_in_seconds: int


class MediaDownloadUrlRequest(BaseModel):
    object_key: str = Field(min_length=1, max_length=1024)
    filename: str | None = Field(default=None, max_length=255)


class MediaDownloadUrlResponse(BaseModel):
    object_key: str
    url: str
    expires_in_seconds: int


def _raise_storage_http_error(exc: S3StorageError) -> None:
    status = 503 if isinstance(exc, S3ConfigurationError) else 502
    if isinstance(exc, S3ObjectNotFoundError):
        status = 404
    raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.post("/videos/upload-url", response_model=VideoUploadUrlResponse)
def create_video_upload_url(
    request: VideoUploadUrlRequest,
    storage: S3Storage = Depends(get_s3_storage),
) -> dict[str, Any]:
    """Create a size-limited presigned POST for a private original video."""
    source_video_id = ContractId(str(uuid4()))
    try:
        upload = storage.generate_presigned_video_post(
            source_video_id,
            request.filename,
            request.content_type,
            request.file_size_bytes,
            sha256=request.sha256,
        )
    except VideoTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InvalidVideoUpload as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except S3StorageError as exc:
        _raise_storage_http_error(exc)
    return {
        "source_video_id": source_video_id,
        "object_key": upload["fields"]["key"],
        "url": upload["url"],
        "fields": upload["fields"],
        "expires_in_seconds": storage.url_expiration_seconds,
    }


@router.post("/media/download-url", response_model=MediaDownloadUrlResponse)
def create_media_download_url(
    request: MediaDownloadUrlRequest,
    storage: S3Storage = Depends(get_s3_storage),
) -> dict[str, Any]:
    """Presign downloads for original media and evidence objects only."""
    if not request.object_key.startswith(("videos/", "evidence/")):
        raise HTTPException(
            status_code=422,
            detail="Download URLs are available only for original videos and evidence frames",
        )
    try:
        url = storage.generate_presigned_download_url(
            request.object_key,
            download_filename=request.filename,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except S3StorageError as exc:
        _raise_storage_http_error(exc)
    return {
        "object_key": request.object_key,
        "url": url,
        "expires_in_seconds": storage.url_expiration_seconds,
    }
