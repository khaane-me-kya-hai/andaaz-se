"""Owner-scoped, immutable S3 artifacts and durable local-file restoration."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError

from app.schemas import ContractId, ContractModel, EvidenceReference, EvidenceSourceKind
from app.storage.keys import VIDEO_EXTENSIONS, validate_s3_key
from app.storage.s3 import S3Storage

from .dynamodb import DynamoTable, PersistenceConflict, PersistenceError

T = TypeVar("T", bound=BaseModel)


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def token(value: str) -> str:
    return digest(value.encode("utf-8"))


def json_bytes(value: object) -> bytes:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")


def s3_uri(bucket: str, key: str) -> str:
    return f"s3://{bucket}/{validate_s3_key(key)}"


class ArtifactReference(ContractModel):
    bucket: ContractId
    key: ContractId
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)


class PersistedFileReference(ArtifactReference):
    uri: ContractId


class ProcessingSnapshot(ContractModel):
    run: dict[str, Any]
    files: list[PersistedFileReference] = Field(default_factory=list)


class OwnerStorage:
    """A storage capability bound to one trusted owner identity."""

    def __init__(self, owner_id: str, *, table: DynamoTable, s3: S3Storage) -> None:
        if not owner_id or owner_id.strip() != owner_id:
            raise ValueError("A trusted owner ID is required")
        self.owner_id = owner_id
        self.table = table
        self.s3 = s3
        self.pk = f"OWNER#{token(owner_id)}"
        self.owner_token = token(owner_id)
        self.artifact_prefix = f"artifacts/v1/{self.owner_token}/"

    def require_owner(self, owner_id: str) -> None:
        if owner_id != self.owner_id:
            raise PermissionError("Persistence access is scoped to a different owner")

    def _bucket(self) -> str:
        if not self.s3.bucket_name:
            raise PersistenceError("AWS_S3_BUCKET must be configured")
        return self.s3.bucket_name

    def register_source(self, source_video_id: str, original_key: str) -> None:
        """Bind an issued original key to this owner using a conditional transaction."""
        key = validate_s3_key(original_key)
        parts = key.split("/")
        if len(parts) != 4 or parts[:2] != ["videos", source_video_id] or parts[-1] not in {
            "original" + suffix for suffix in VIDEO_EXTENSIONS
        }:
            raise ValueError("The key must identify an original video in its source namespace")
        item = {
            "PK": f"SOURCE#{token(source_video_id)}", "SK": "OWNER",
            "owner_id": self.owner_token, "source_id": source_video_id,
            "original_key": key, "bucket": self._bucket(),
        }
        existing = self.table.get(item["PK"], "OWNER")
        if existing is not None:
            if existing != item:
                raise PermissionError("The source is already bound to another owner or original object")
            return
        try:
            self.table.commit(self.table.put(item))
        except PersistenceConflict:
            if self.table.get(item["PK"], "OWNER") != item:
                raise PermissionError("The source is already bound to another owner or original object") from None

    def original_key(self, source_video_id: str) -> str:
        item = self.table.get(f"SOURCE#{token(source_video_id)}", "OWNER")
        if (
            not item or item.get("owner_id") != self.owner_token
            or item.get("source_id") != source_video_id or item.get("bucket") != self._bucket()
        ):
            raise PermissionError("The source is not registered to this owner and bucket")
        return item["original_key"]

    def check_evidence(self, source_video_id: str, original_key: str, *payloads: BaseModel) -> None:
        """Reject cross-source, external, local, and expiring evidence references."""
        visited: set[tuple[str, str, str | None]] = set()

        def visit(value: object) -> None:
            if isinstance(value, EvidenceReference):
                identity = (value.source_id, value.source_kind.value, value.uri)
                if identity in visited:
                    return
                visited.add(identity)
                if value.source_id != source_video_id:
                    raise PermissionError("Evidence belongs to a different source")
                if value.source_kind == EvidenceSourceKind.HUMAN:
                    if value.uri and not value.uri.startswith("human-answer://"):
                        raise PermissionError("Human evidence must retain its stable answer provenance URI")
                    return
                if value.source_kind == EvidenceSourceKind.EXTERNAL:
                    raise PermissionError("External evidence is outside this private-media persistence scope")
                if value.uri is None:
                    return
                uri = urlsplit(value.uri)
                if uri.query or uri.fragment:
                    raise PermissionError("Expiring URLs cannot be stored as durable evidence")
                if uri.scheme:
                    if uri.scheme != "s3" or uri.netloc != self._bucket():
                        raise PermissionError("Evidence must refer to the configured private S3 bucket")
                    key = validate_s3_key(uri.path.removeprefix("/"))
                else:
                    key = validate_s3_key(value.uri)
                parts = key.split("/")
                if value.source_kind == EvidenceSourceKind.VIDEO and key == original_key:
                    return
                expected = "audio" if value.source_kind == EvidenceSourceKind.SPEECH else "evidence"
                if parts[:2] == [expected, source_video_id]:
                    return
                if key.startswith(self.artifact_prefix):
                    return
                raise PermissionError("Evidence is outside the owner-scoped source artifact namespace")
            if isinstance(value, BaseModel):
                for name in type(value).model_fields:
                    visit(getattr(value, name))
            elif isinstance(value, (list, tuple)):
                for element in value:
                    visit(element)
            elif isinstance(value, dict):
                for element in value.values():
                    visit(element)

        for payload in payloads:
            visit(payload)

    def reference(self, scope: str, payload: bytes) -> ArtifactReference:
        sha = digest(payload)
        clean_scope = "/".join(validate_s3_key(part) for part in scope.split("/"))
        return ArtifactReference(
            bucket=self._bucket(), key=f"{self.artifact_prefix}{clean_scope}/{sha}.json",
            sha256=sha, size_bytes=len(payload),
        )

    def write(self, ref: ArtifactReference, payload: bytes) -> None:
        expected_suffix = f"/{ref.sha256}.json"
        if (
            ref.bucket != self._bucket() or not ref.key.startswith(self.artifact_prefix)
            or not ref.key.endswith(expected_suffix) or len(payload) != ref.size_bytes
            or digest(payload) != ref.sha256
        ):
            raise PersistenceError("The artifact does not match its owner-scoped content reference")
        self.s3.put_immutable_bytes(ref.key, payload)

    def read_bytes(self, ref: ArtifactReference) -> bytes:
        if ref.bucket != self._bucket() or not ref.key.startswith(self.artifact_prefix):
            raise PersistenceError("The artifact is outside this owner's private namespace")
        return self.s3.read_verified_bytes(ref.key, sha256=ref.sha256, size_bytes=ref.size_bytes)

    def read_model(self, ref: ArtifactReference, model: type[T]) -> T:
        try:
            return model.model_validate_json(self.read_bytes(ref))
        except ValidationError as exc:
            raise PersistenceError("The stored artifact does not match its expected contract") from exc

    def _file_reference(self, scope: str, path: Path) -> PersistedFileReference:
        sha = hashlib.sha256()
        size = 0
        try:
            with path.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    size += len(block)
                    sha.update(block)
        except OSError as exc:
            raise PersistenceError(f"A required local processing artifact is unavailable: {path}") from exc
        checksum = sha.hexdigest()
        suffix = re.sub(r"[^a-zA-Z0-9.]", "", path.suffix.lower())[:12]
        if suffix and not suffix.startswith("."):
            suffix = "." + suffix
        key = f"{self.artifact_prefix}{scope}/files/{checksum}{suffix}"
        metadata = self.s3.put_immutable_file(key, path)
        if metadata.size_bytes != size or metadata.metadata.get("sha256") != checksum:
            raise PersistenceError("The uploaded processing artifact failed checksum verification")
        return PersistedFileReference(
            bucket=self._bucket(), key=key, uri=s3_uri(self._bucket(), key),
            sha256=checksum, size_bytes=size,
        )

    def prepare_processing_snapshot(self, run: BaseModel) -> ProcessingSnapshot:
        """Replace ephemeral media paths with permanent private object references."""
        source_video_id = str(getattr(run, "job").source_video_id)
        original_key = self.original_key(source_video_id)
        if getattr(run, "artifacts").source_key != original_key:
            raise PermissionError("The processing job does not use this owner's registered original")
        scope = f"jobs/{token(str(run.job.id))}"
        files: dict[str, PersistedFileReference] = {}
        original_uri = s3_uri(self._bucket(), original_key)
        path_fields = {"original_video_path", "audio_path", "generated_artifact_paths", "path", "frame_path"}

        def replace(value: Any, field: str | None = None) -> Any:
            if isinstance(value, dict):
                return {key: replace(child, key) for key, child in value.items()}
            if isinstance(value, list):
                return [replace(child, field) for child in value]
            if isinstance(value, str) and field in path_fields | {"uri"}:
                if field == "original_video_path":
                    parsed = urlsplit(value)
                    windows_local_path = bool(re.match(r"^[a-zA-Z]:[\\/]", value))
                    if parsed.scheme and not windows_local_path and (
                        parsed.scheme != "s3" or parsed.netloc != self._bucket()
                    ):
                        raise PersistenceError("Original media reference must use the configured private bucket")
                    return original_uri
                parsed = urlsplit(value)
                if parsed.scheme == "s3":
                    if parsed.netloc != self._bucket() or parsed.query or parsed.fragment:
                        raise PersistenceError("Artifact references must be permanent objects in the configured bucket")
                    validate_s3_key(parsed.path.removeprefix("/"))
                    return value
                windows_local_path = bool(re.match(r"^[a-zA-Z]:[\\/]", value))
                if parsed.scheme and not windows_local_path:
                    if field == "uri" and parsed.scheme == "human-answer":
                        return value
                    raise PersistenceError("Local artifact references cannot be persisted as external or expiring URLs")
                if not value:
                    return value
                try:
                    local = Path(value).expanduser()
                    if local.is_file():
                        local = local.resolve()
                    else:
                        raise PersistenceError(f"A required processing artifact is not a readable file: {value}")
                except (OSError, ValueError) as exc:
                    raise PersistenceError(f"A required processing artifact path is invalid: {value}") from exc
                path_identity = str(local)
                ref = files.get(path_identity)
                if ref is None:
                    ref = self._file_reference(scope, local)
                    files[path_identity] = ref
                return ref.uri
            return value

        serialized = replace(run.model_dump(mode="json"))
        try:
            persisted_run = type(run).model_validate(serialized)
        except ValidationError as exc:
            raise PersistenceError("The processing snapshot cannot be restored as its contract") from exc
        self.check_evidence(source_video_id, original_key, persisted_run)
        return ProcessingSnapshot(run=serialized, files=list(files.values()))

    def restore_processing_snapshot(
        self, snapshot: ProcessingSnapshot, workspace: str | Path, *, original_video_path: str | Path,
    ) -> dict[str, str]:
        """Restore content-verified artifact references for a resumed local stage."""
        workspace = Path(workspace)
        mapping: dict[str, str] = {}
        original = Path(original_video_path).resolve()
        source_key = snapshot.run.get("artifacts", {}).get("source_key")
        if source_key:
            mapping[s3_uri(self._bucket(), source_key)] = str(original)
        # The original key is intentionally not copied into the content-addressed artifact set.
        for index, descriptor in enumerate(snapshot.files):
            if descriptor.bucket != self._bucket() or not descriptor.key.startswith(self.artifact_prefix):
                raise PersistenceError("A processing file reference is outside the owner's namespace")
            suffix = Path(descriptor.key).suffix[:12]
            destination = workspace / "restored" / f"artifact-{index:03d}{suffix}"
            restored = self.s3.download_verified_file(
                descriptor.key, destination, sha256=descriptor.sha256, size_bytes=descriptor.size_bytes,
            )
            mapping[descriptor.uri] = str(restored)
        return mapping
