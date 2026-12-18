"""Lazy, reusable S3 client and local transfer helpers."""

from __future__ import annotations

import hashlib
import mimetypes
import os
import re
import tempfile
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote
from typing import Any

import boto3
from boto3.exceptions import S3UploadFailedError
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from pydantic import Field

from app.core.config import Settings, settings
from app.schemas import ContractId, ContractModel

from .keys import VIDEO_EXTENSIONS, generate_original_video_key, validate_s3_key


class S3StorageError(RuntimeError):
    """A safe, user-actionable error from an S3 operation."""


class S3ConfigurationError(S3StorageError):
    """Raised when required S3 configuration is absent."""


class S3ObjectNotFoundError(S3StorageError):
    """Raised when a requested object does not exist."""


class InvalidVideoUpload(ValueError):
    """Raised when an upload request does not describe a supported video."""


class VideoTooLargeError(InvalidVideoUpload):
    """Raised when an upload exceeds the configured size limit."""


class S3ObjectMetadata(ContractModel):
    bucket: str
    key: str
    size_bytes: int = Field(ge=0)
    content_type: str | None = None
    etag: str | None = None
    last_modified: datetime | None = None
    metadata: dict[str, str] = Field(default_factory=dict)


def validate_video_upload(
    filename: str,
    content_type: str,
    size_bytes: int,
    *,
    max_size_bytes: int,
) -> str:
    """Validate extension, MIME type, and declared size, returning the extension."""
    basename = str(filename).replace("\\", "/").rsplit("/", 1)[-1]
    extension = Path(basename).suffix.lower()
    expected_type = VIDEO_EXTENSIONS.get(extension)
    if expected_type is None or content_type != expected_type:
        raise InvalidVideoUpload("Unsupported video type or extension/content-type mismatch")
    if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes <= 0:
        raise InvalidVideoUpload("file_size_bytes must be a positive integer")
    if size_bytes > max_size_bytes:
        raise VideoTooLargeError(f"Video exceeds the {max_size_bytes}-byte upload limit")
    return extension


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class S3Storage:
    """Boto3-backed S3 operations using the standard credential provider chain."""

    def __init__(
        self,
        *,
        bucket_name: str | None = None,
        region_name: str | None = None,
        url_expiration_seconds: int | None = None,
        max_video_upload_bytes: int | None = None,
        s3_client: Any | None = None,
        config: Settings | None = None,
    ) -> None:
        configured = config or settings
        self.bucket_name = bucket_name if bucket_name is not None else configured.aws_s3_bucket
        self.region_name = region_name if region_name is not None else configured.aws_region
        self.aws_profile = configured.aws_profile
        self.url_expiration_seconds = (
            url_expiration_seconds
            if url_expiration_seconds is not None
            else configured.aws_s3_presigned_url_expiry_seconds
        )
        self.max_video_upload_bytes = (
            max_video_upload_bytes
            if max_video_upload_bytes is not None
            else configured.aws_s3_max_video_upload_bytes
        )
        if not 1 <= self.url_expiration_seconds <= 604800:
            raise ValueError("url_expiration_seconds must be between 1 and 604800")
        if self.max_video_upload_bytes <= 0:
            raise ValueError("max_video_upload_bytes must be positive")
        self._s3_client = s3_client

    def _bucket(self) -> str:
        if not self.bucket_name:
            raise S3ConfigurationError("AWS_S3_BUCKET must be configured before using S3")
        return self.bucket_name

    def _client(self) -> Any:
        self._bucket()
        if self._s3_client is None:
            try:
                # No credentials are supplied here. Boto3 resolves its standard provider chain.
                session = (
                    boto3.Session(profile_name=self.aws_profile)
                    if self.aws_profile
                    else boto3
                )
                client_factory = session.client
                self._s3_client = client_factory(
                    "s3", region_name=self.region_name, config=Config(signature_version="s3v4")
                )
            except NoCredentialsError as exc:
                raise S3StorageError(
                    "AWS credentials were not found in the standard provider chain"
                ) from exc
            except BotoCoreError as exc:
                raise S3StorageError("Could not initialize the S3 client") from exc
        return self._s3_client

    @staticmethod
    def _aws_error(operation: str, exc: Exception) -> S3StorageError:
        if isinstance(exc, ClientError):
            code = exc.response.get("Error", {}).get("Code", "Unknown")
            return S3StorageError(f"S3 {operation} failed with AWS error {code}")
        if isinstance(exc, NoCredentialsError):
            return S3StorageError(
                f"S3 {operation} could not find credentials in the standard provider chain"
            )
        return S3StorageError(f"S3 {operation} failed: {type(exc).__name__}")

    def generate_presigned_video_post(
        self,
        source_video_id: ContractId,
        filename: str,
        content_type: str,
        size_bytes: int,
        *,
        sha256: str | None = None,
    ) -> dict[str, Any]:
        validate_video_upload(
            filename,
            content_type,
            size_bytes,
            max_size_bytes=self.max_video_upload_bytes,
        )
        if sha256 is not None and not re.fullmatch(r"[a-fA-F0-9]{64}", sha256):
            raise InvalidVideoUpload("sha256 must contain exactly 64 hexadecimal characters")
        key = generate_original_video_key(source_video_id, filename)
        fields = {
            "key": key,
            "Content-Type": content_type,
            "x-amz-meta-source-video-id": str(source_video_id),
        }
        conditions: list[Any] = [
            {"key": key},
            {"Content-Type": content_type},
            {"x-amz-meta-source-video-id": str(source_video_id)},
            ["content-length-range", 1, self.max_video_upload_bytes],
        ]
        if sha256 is not None:
            fields["x-amz-meta-sha256"] = sha256.lower()
            conditions.append({"x-amz-meta-sha256": sha256.lower()})
        try:
            return self._client().generate_presigned_post(
                Bucket=self._bucket(),
                Key=key,
                Fields=fields,
                Conditions=conditions,
                ExpiresIn=self.url_expiration_seconds,
            )
        except (BotoCoreError, ClientError) as exc:
            raise self._aws_error("presigned POST generation", exc) from exc

    def generate_presigned_download_url(
        self,
        key: str,
        *,
        expires_in: int | None = None,
        download_filename: str | None = None,
        require_existing: bool = True,
    ) -> str:
        key = validate_s3_key(key)
        expiry = self.url_expiration_seconds if expires_in is None else expires_in
        if not 1 <= expiry <= 604800:
            raise ValueError("expires_in must be between 1 and 604800")
        if require_existing and not self.object_exists(key):
            raise S3ObjectNotFoundError(f"S3 object does not exist: {key}")
        params: dict[str, str] = {"Bucket": self._bucket(), "Key": key}
        if download_filename:
            safe_name = Path(download_filename.replace("\\", "/")).name
            params["ResponseContentDisposition"] = (
                f"attachment; filename*=UTF-8''{quote(safe_name, safe='')}"
            )
        try:
            return self._client().generate_presigned_url(
                "get_object", Params=params, ExpiresIn=expiry
            )
        except (BotoCoreError, ClientError) as exc:
            raise self._aws_error("presigned GET generation", exc) from exc

    def head_object(self, key: str) -> S3ObjectMetadata | None:
        """Return object metadata, or None for an S3-confirmed missing object."""
        key = validate_s3_key(key)
        try:
            response = self._client().head_object(Bucket=self._bucket(), Key=key)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            if code in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise self._aws_error("HeadObject", exc) from exc
        except BotoCoreError as exc:
            raise self._aws_error("HeadObject", exc) from exc
        return S3ObjectMetadata(
            bucket=self._bucket(),
            key=key,
            size_bytes=response.get("ContentLength", 0),
            content_type=response.get("ContentType"),
            etag=response.get("ETag"),
            last_modified=response.get("LastModified"),
            metadata=response.get("Metadata") or {},
        )

    def object_exists(self, key: str) -> bool:
        return self.head_object(key) is not None

    def upload_file(
        self,
        local_path: str | Path,
        key: str,
        *,
        content_type: str | None = None,
    ) -> S3ObjectMetadata:
        """Upload a local artifact, skipping it when its stored SHA-256 already matches."""
        source = Path(local_path).expanduser()
        if not source.is_file():
            raise FileNotFoundError(f"Local upload file does not exist: {source}")
        key = validate_s3_key(key)
        try:
            digest = _sha256_file(source)
            size = source.stat().st_size
        except OSError as exc:
            raise S3StorageError(f"Could not read local upload file: {source}") from exc
        existing = self.head_object(key)
        if (
            existing is not None
            and existing.size_bytes == size
            and existing.metadata.get("sha256") == digest
        ):
            return existing

        resolved_content_type = (
            content_type
            or mimetypes.guess_type(source.name)[0]
            or "application/octet-stream"
        )
        try:
            self._client().upload_file(
                str(source.resolve()),
                self._bucket(),
                key,
                ExtraArgs={"ContentType": resolved_content_type, "Metadata": {"sha256": digest}},
            )
        except (BotoCoreError, ClientError, S3UploadFailedError) as exc:
            raise self._aws_error("UploadFile", exc) from exc
        metadata = self.head_object(key)
        if metadata is None:
            raise S3StorageError(f"S3 upload completed but the object is missing: {key}")
        return metadata

    def download_file(
        self,
        key: str,
        destination_path: str | Path,
        *,
        skip_if_unchanged: bool = True,
    ) -> Path:
        """Download an object atomically, skipping a local file with matching SHA metadata."""
        key = validate_s3_key(key)
        destination = Path(destination_path).expanduser().resolve()
        metadata = self.head_object(key)
        if metadata is None:
            raise S3ObjectNotFoundError(f"S3 object does not exist: {key}")
        expected_hash = metadata.metadata.get("sha256")
        if skip_if_unchanged and destination.is_file() and expected_hash:
            try:
                if (
                    destination.stat().st_size == metadata.size_bytes
                    and _sha256_file(destination) == expected_hash
                ):
                    return destination
            except OSError:
                pass

        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix=f"{destination.stem}-",
            suffix=destination.suffix,
            dir=destination.parent,
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
        try:
            self._client().download_file(self._bucket(), key, str(temporary_path))
            if not temporary_path.is_file() or temporary_path.stat().st_size != metadata.size_bytes:
                raise S3StorageError(f"S3 download size did not match object metadata: {key}")
            temporary_path.replace(destination)
            return destination
        except (BotoCoreError, ClientError) as exc:
            raise self._aws_error("DownloadFile", exc) from exc
        finally:
            temporary_path.unlink(missing_ok=True)

    def put_immutable_bytes(
        self, key: str, payload: bytes, *, content_type: str = "application/json",
    ) -> S3ObjectMetadata:
        """Create a content-addressed object once and verify exact retries."""
        key = validate_s3_key(key)
        digest = hashlib.sha256(payload).hexdigest()
        try:
            self._client().put_object(
                Bucket=self._bucket(), Key=key, Body=payload, ContentLength=len(payload),
                ContentType=content_type, Metadata={"sha256": digest}, IfNoneMatch="*",
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code not in {"PreconditionFailed", "ConditionalRequestConflict", "412", "409"}:
                raise self._aws_error("immutable PutObject", exc) from exc
            existing = self.head_object(key)
            if (existing is None or existing.size_bytes != len(payload)
                    or existing.metadata.get("sha256") != digest):
                raise S3StorageError("An immutable S3 artifact key already contains different content") from exc
            return existing
        except (BotoCoreError, S3UploadFailedError) as exc:
            raise self._aws_error("immutable PutObject", exc) from exc
        metadata = self.head_object(key)
        if metadata is None or metadata.size_bytes != len(payload) or metadata.metadata.get("sha256") != digest:
            raise S3StorageError("S3 did not confirm the immutable artifact write")
        return metadata

    def put_immutable_file(self, key: str, local_path: str | Path) -> S3ObjectMetadata:
        """Upload a file under a content-addressed key without allowing replacement."""
        path = Path(local_path).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Local artifact does not exist: {path}")
        key = validate_s3_key(key)
        try:
            digest = _sha256_file(path)
            size = path.stat().st_size
            with path.open("rb") as source:
                self._client().put_object(
                    Bucket=self._bucket(), Key=key, Body=source, ContentLength=size,
                    ContentType=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                    Metadata={"sha256": digest}, IfNoneMatch="*",
                )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code not in {"PreconditionFailed", "ConditionalRequestConflict", "412", "409"}:
                raise self._aws_error("immutable file upload", exc) from exc
            existing = self.head_object(key)
            if existing is None or existing.size_bytes != size or existing.metadata.get("sha256") != digest:
                raise S3StorageError("An immutable S3 artifact key already contains different content") from exc
            return existing
        except (OSError, BotoCoreError) as exc:
            raise self._aws_error("immutable file upload", exc) from exc
        metadata = self.head_object(key)
        if metadata is None or metadata.size_bytes != size or metadata.metadata.get("sha256") != digest:
            raise S3StorageError("S3 did not confirm the immutable file upload")
        return metadata

    def read_verified_bytes(self, key: str, *, sha256: str, size_bytes: int) -> bytes:
        """Read a private object and verify the content hash and declared size."""
        key = validate_s3_key(key)
        if not re.fullmatch(r"[a-f0-9]{64}", sha256) or size_bytes < 0:
            raise ValueError("A valid SHA-256 and nonnegative size are required")
        try:
            response = self._client().get_object(Bucket=self._bucket(), Key=key)
            body = response["Body"].read()
        except (ClientError, BotoCoreError, KeyError) as exc:
            raise self._aws_error("verified GetObject", exc) from exc
        if len(body) != size_bytes or hashlib.sha256(body).hexdigest() != sha256:
            raise S3StorageError(f"S3 artifact checksum or size verification failed: {key}")
        return body

    def download_verified_file(
        self, key: str, destination_path: str | Path, *, sha256: str, size_bytes: int,
    ) -> Path:
        """Download atomically and verify the artifact before exposing its destination."""
        key = validate_s3_key(key)
        destination = Path(destination_path).expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix=f"{destination.stem}-", suffix=destination.suffix,
            dir=destination.parent, delete=False,
        ) as handle:
            temporary = Path(handle.name)
        try:
            self.download_file(key, temporary, skip_if_unchanged=False)
            if temporary.stat().st_size != size_bytes or _sha256_file(temporary) != sha256:
                raise S3StorageError(f"S3 artifact checksum or size verification failed: {key}")
            temporary.replace(destination)
            return destination
        finally:
            temporary.unlink(missing_ok=True)


@lru_cache(maxsize=1)
def get_s3_storage() -> S3Storage:
    """Return a cached storage facade; the underlying boto3 client stays lazy."""
    return S3Storage()
