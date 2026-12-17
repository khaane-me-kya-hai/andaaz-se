"""Private, content-addressed S3 artifacts and a trusted source ownership boundary."""

import hashlib
import json
from urllib.parse import urlsplit
from typing import TypeVar

from pydantic import BaseModel, Field, ValidationError

from app.schemas import ContractId, ContractModel, EvidenceReference
from app.storage.dynamodb import DynamoTable, PersistenceConflict, PersistenceError
from app.storage.keys import VIDEO_EXTENSIONS, validate_s3_key
from app.storage.s3 import S3Storage

T = TypeVar("T", bound=BaseModel)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def token(value: str) -> str:
    return digest(value.encode("utf-8"))


def json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


class ArtifactReference(ContractModel):
    bucket: ContractId
    key: ContractId
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)


class OwnerStorage:
    """A storage scope bound by the trusted caller to a single authenticated owner."""

    def __init__(self, owner_id: str, *, table: DynamoTable, s3: S3Storage) -> None:
        if not owner_id or owner_id.strip() != owner_id:
            raise ValueError("A trusted owner ID is required")
        self.owner_id = owner_id
        self.table = table
        self.s3 = s3
        self.pk = f"OWNER#{token(owner_id)}"
        self._prefix = f"artifacts/v1/{token(owner_id)}/"

    def register_source(self, source_video_id: str, original_key: str) -> None:
        """Bind a source at trusted upload issuance. Never call with an untrusted owner/key pair."""
        parts = validate_s3_key(original_key).split("/")
        if len(parts) != 4 or parts[:2] != ["videos", source_video_id] or parts[-1] not in {
            "original" + suffix for suffix in VIDEO_EXTENSIONS
        }:
            raise ValueError("The key must identify an original video in its source namespace")
        item = {"PK": f"SOURCE#{token(source_video_id)}", "SK": "OWNER", "owner_id": self.owner_id,
                "source_id": source_video_id, "original_key": original_key, "bucket": self._bucket()}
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

    def _bucket(self) -> str:
        if not self.s3.bucket_name:
            raise PersistenceError("AWS_S3_BUCKET must be configured")
        return self.s3.bucket_name

    def original_key(self, source_video_id: str) -> str:
        item = self.table.get(f"SOURCE#{token(source_video_id)}", "OWNER")
        if (
            not item or item.get("owner_id") != self.owner_id or item.get("source_id") != source_video_id
            or item.get("bucket") != self._bucket()
        ):
            raise PermissionError("The source is not registered to this owner and bucket")
        return item["original_key"]

    def check_evidence(self, source_video_id: str, original_key: str, *payloads: BaseModel) -> None:
        """Require private, owned references. Keep recorded paths and times unchanged."""
        visited = set()

        def visit(value: object) -> None:
            if isinstance(value, EvidenceReference):
                identity = (value.source_id, value.source_kind, value.uri)
                if identity in visited:
                    return
                visited.add(identity)
                if value.source_id != source_video_id:
                    raise PermissionError("Evidence belongs to a different source")
                if value.uri is None:
                    return
                uri = urlsplit(value.uri)
                if uri.query or uri.fragment or (uri.scheme and (uri.scheme != "s3" or uri.netloc != self._bucket())):
                    raise PermissionError("Only permanent private references in the configured bucket are supported")
                key = validate_s3_key(uri.path.removeprefix("/") if uri.scheme else value.uri)
                parts = key.split("/")
                if value.source_kind == "video" and key == original_key:
                    return
                prefix = {"speech": "audio", "visual": "evidence"}.get(value.source_kind)
                if prefix is None or len(parts) < 3 or parts[:2] != [prefix, source_video_id]:
                    raise PermissionError("The evidence reference is outside the source media namespace")
            elif isinstance(value, BaseModel):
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
        return ArtifactReference(
            bucket=self._bucket(), key=validate_s3_key(f"{self._prefix}{scope}/{sha}.json"),
            sha256=sha, size_bytes=len(payload),
        )

    def write(self, ref: ArtifactReference, payload: bytes) -> None:
        if (
            ref.bucket != self._bucket() or not ref.key.startswith(self._prefix)
            or not ref.key.endswith(f"/{ref.sha256}.json")
            or len(payload) != ref.size_bytes or digest(payload) != ref.sha256
        ):
            raise PersistenceError("The artifact write does not match its owner or content reference")
        self.s3.put_immutable_json(ref.key, payload)

    def read(self, scope: str, ref: ArtifactReference, model: type[T]) -> T:
        if ref.bucket != self._bucket() or ref.key != f"{self._prefix}{scope}/{ref.sha256}.json":
            raise PersistenceError("The artifact reference does not match its committed owner and scope")
        raw = self.s3.read_verified_json(ref.key, sha256=ref.sha256, size_bytes=ref.size_bytes)
        try:
            return model.model_validate_json(raw)
        except ValidationError as exc:
            raise PersistenceError("The committed artifact does not match its expected contract") from exc
