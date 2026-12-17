from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from app.api.routes.media import get_s3_storage
from app.core.config import Settings
from app.main import app
from app.storage.keys import (
    generate_evidence_frame_key,
    generate_intermediate_result_key,
    generate_original_video_key,
    generate_transcription_audio_key,
    generate_validated_recipe_key,
    validate_s3_key,
)
from app.storage.s3 import (
    InvalidVideoUpload,
    S3ConfigurationError,
    S3ObjectNotFoundError,
    S3Storage,
    S3StorageError,
    VideoTooLargeError,
    validate_video_upload,
)


def make_storage(client: Mock | None = None, **kwargs: object) -> S3Storage:
    return S3Storage(
        bucket_name="test-bucket",
        region_name="us-west-2",
        url_expiration_seconds=300,
        max_video_upload_bytes=1_000,
        s3_client=client,
        **kwargs,
    )


def test_all_artifact_keys_are_namespaced_and_safe() -> None:
    assert generate_original_video_key("vid 1", "my-video.MP4").startswith("videos/vid-1/")
    assert generate_transcription_audio_key("v1", "job 1") == "audio/v1/job-1/transcription.wav"
    assert generate_evidence_frame_key("v1", "job1", 1.25).startswith(
        "evidence/v1/job1/frames/1250-"
    )
    assert generate_intermediate_result_key("v1", "job1", "../aligned.json") == (
        "intermediate/v1/job1/aligned.json"
    )
    assert generate_validated_recipe_key("v1", "recipe 2") == (
        "recipes/v1/recipe-2/validated.json"
    )
    with pytest.raises(ValueError):
        generate_original_video_key("v1", "video.exe")
    with pytest.raises(ValueError):
        generate_evidence_frame_key("v1", "j1", float("nan"))
    with pytest.raises(ValueError):
        validate_s3_key("videos/../private.mp4")


def test_video_upload_validation_checks_type_size_and_extension() -> None:
    assert validate_video_upload("clip.mp4", "video/mp4", 25, max_size_bytes=100) == ".mp4"
    with pytest.raises(InvalidVideoUpload):
        validate_video_upload("clip.mp4", "video/quicktime", 25, max_size_bytes=100)
    with pytest.raises(VideoTooLargeError):
        validate_video_upload("clip.mp4", "video/mp4", 101, max_size_bytes=100)
    with pytest.raises(InvalidVideoUpload):
        validate_video_upload("clip.exe", "application/octet-stream", 25, max_size_bytes=100)


def test_presigned_post_has_upload_size_condition_and_no_public_acl() -> None:
    client = Mock()
    client.generate_presigned_post.return_value = {"url": "https://s3.test", "fields": {"key": "x"}}
    storage = make_storage(client)

    result = storage.generate_presigned_video_post("video-1", "dish.mp4", "video/mp4", 99)

    assert result["url"] == "https://s3.test"
    call = client.generate_presigned_post.call_args.kwargs
    assert call["ExpiresIn"] == 300
    assert ["content-length-range", 1, 1_000] in call["Conditions"]
    assert "acl" not in call["Fields"]
    assert all("acl" not in str(condition).lower() for condition in call["Conditions"])
    assert call["Fields"]["x-amz-meta-source-video-id"] == "video-1"


def test_presigned_post_rejects_bad_request_before_aws() -> None:
    client = Mock()
    storage = make_storage(client)
    with pytest.raises(InvalidVideoUpload):
        storage.generate_presigned_video_post("v1", "dish.mp4", "text/plain", 10)
    with pytest.raises(VideoTooLargeError):
        storage.generate_presigned_video_post("v1", "dish.mp4", "video/mp4", 1_001)
    client.generate_presigned_post.assert_not_called()


def test_s3_client_is_created_lazily_without_credentials_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.storage.s3 as s3_module

    client = Mock()
    created = Mock(return_value=client)
    session = Mock()
    session.client = created
    session_factory = Mock(return_value=session)
    monkeypatch.setattr(s3_module.boto3, "Session", session_factory)
    storage = S3Storage(
        bucket_name="test-bucket",
        region_name="us-west-2",
        url_expiration_seconds=300,
        max_video_upload_bytes=1_000,
        config=Settings(aws_profile="andaaz-se", aws_region="us-west-2"),
    )
    created.assert_not_called()
    client.generate_presigned_post.return_value = {"url": "u", "fields": {}}
    storage.generate_presigned_video_post("v1", "dish.mp4", "video/mp4", 10)
    session_factory.assert_called_once_with(profile_name="andaaz-se")
    created.assert_called_once()
    assert created.call_args.args == ("s3",)
    assert "aws_access_key_id" not in created.call_args.kwargs
    assert "aws_secret_access_key" not in created.call_args.kwargs


def test_download_url_checks_object_and_sets_response_filename() -> None:
    client = Mock()
    client.head_object.return_value = {
        "ContentLength": 50,
        "Metadata": {},
        "LastModified": datetime.now(timezone.utc),
    }
    client.generate_presigned_url.return_value = "https://signed.test"
    storage = make_storage(client)

    assert storage.generate_presigned_download_url(
        "videos/v1/original.mp4", download_filename="recipe video.mp4"
    ) == "https://signed.test"
    call = client.generate_presigned_url.call_args.kwargs
    assert call["ExpiresIn"] == 300
    assert call["Params"]["ResponseContentDisposition"].endswith("recipe%20video.mp4")


def test_head_and_exists_handle_missing_and_metadata() -> None:
    client = Mock()
    client.head_object.side_effect = [
        {"ContentLength": 12, "ContentType": "image/jpeg", "Metadata": {"sha256": "abc"}},
        ClientError({"Error": {"Code": "404", "Message": "missing"}}, "HeadObject"),
    ]
    storage = make_storage(client)
    item = storage.head_object("evidence/v1/frame.jpg")
    assert item is not None and item.size_bytes == 12 and item.metadata["sha256"] == "abc"
    assert storage.object_exists("evidence/v1/missing.jpg") is False


def test_upload_skips_duplicate_and_uploads_new_local_file(tmp_path: Path) -> None:
    source = tmp_path / "audio.wav"
    source.write_bytes(b"audio-data")
    digest = hashlib.sha256(b"audio-data").hexdigest()
    client = Mock()
    client.head_object.side_effect = [
        {"ContentLength": len(b"audio-data"), "Metadata": {"sha256": digest}},
        ClientError({"Error": {"Code": "404", "Message": "missing"}}, "HeadObject"),
        {"ContentLength": len(b"audio-data"), "Metadata": {"sha256": digest}},
    ]
    storage = make_storage(client)
    existing = storage.upload_file(source, "audio/v1/transcription.wav")
    assert existing.metadata["sha256"] == digest
    client.upload_file.assert_not_called()
    uploaded = storage.upload_file(source, "audio/v1/transcription.wav")
    assert uploaded.size_bytes == len(b"audio-data")
    client.upload_file.assert_called_once()


def test_download_is_atomic_and_skips_matching_local_file(tmp_path: Path) -> None:
    target = tmp_path / "artifact.bin"
    payload = b"stored"
    digest = hashlib.sha256(payload).hexdigest()
    client = Mock()
    client.head_object.return_value = {
        "ContentLength": len(payload),
        "Metadata": {"sha256": digest},
    }
    storage = make_storage(client)
    target.write_bytes(payload)
    assert storage.download_file("intermediate/v1/a.bin", target) == target.resolve()
    client.download_file.assert_not_called()

    target.unlink()
    client.download_file.side_effect = lambda bucket, key, filename: Path(filename).write_bytes(payload)
    assert storage.download_file("intermediate/v1/a.bin", target) == target.resolve()
    assert target.read_bytes() == payload
    client.download_file.assert_called_once()


def test_s3_failures_are_wrapped_and_not_found_is_specific() -> None:
    client = Mock()
    client.head_object.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "private"}}, "HeadObject"
    )
    storage = make_storage(client)
    with pytest.raises(S3StorageError, match="AccessDenied"):
        storage.head_object("videos/v1/original.mp4")
    client.head_object.side_effect = ClientError(
        {"Error": {"Code": "404", "Message": "missing"}}, "HeadObject"
    )
    with pytest.raises(S3ObjectNotFoundError):
        storage.generate_presigned_download_url("videos/v1/missing.mp4")


def test_missing_bucket_is_reported_without_creating_client() -> None:
    from app.core.config import Settings

    storage = S3Storage(bucket_name=None, config=Settings(aws_s3_bucket=None))
    with pytest.raises(S3ConfigurationError):
        storage.object_exists("videos/v1/a.mp4")


def test_upload_and_download_api_contracts_and_input_errors() -> None:
    client = Mock()
    client.generate_presigned_post.return_value = {
        "url": "https://s3.test",
        "fields": {"key": "videos/video-id/file/original.mp4", "Content-Type": "video/mp4"},
    }
    client.head_object.return_value = {"ContentLength": 10, "Metadata": {}}
    client.generate_presigned_url.return_value = "https://download.test"
    app.dependency_overrides[get_s3_storage] = lambda: make_storage(client)
    try:
        test_client = TestClient(app, client=("127.0.0.1", 50000))
        response = test_client.post(
            "/api/videos/upload-url",
            json={"filename": "dish.mp4", "content_type": "video/mp4", "file_size_bytes": 10},
        )
        assert response.status_code == 200
        assert response.json()["expires_in_seconds"] == 300
        assert "source_video_id" in response.json()
        assert test_client.post(
            "/api/videos/upload-url",
            json={"filename": "dish.exe", "content_type": "application/octet-stream", "file_size_bytes": 10},
        ).status_code == 422
        assert test_client.post(
            "/api/videos/upload-url",
            json={"filename": "dish.mp4", "content_type": "video/mp4", "file_size_bytes": 2_000},
        ).status_code == 413
        download = test_client.post(
            "/api/media/download-url", json={"object_key": "evidence/v1/frame.jpg"}
        )
        assert download.status_code == 200 and download.json()["url"] == "https://download.test"
        assert test_client.post(
            "/api/media/download-url", json={"object_key": "audio/v1/transcription.wav"}
        ).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_download_api_maps_missing_aws_object_to_404() -> None:
    client = Mock()
    client.head_object.side_effect = ClientError(
        {"Error": {"Code": "404", "Message": "missing"}}, "HeadObject"
    )
    app.dependency_overrides[get_s3_storage] = lambda: make_storage(client)
    try:
        response = TestClient(app, client=("127.0.0.1", 50000)).post(
            "/api/media/download-url", json={"object_key": "videos/v1/missing.mp4"}
        )
        assert response.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_media_routes_reject_remote_and_non_development_access(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.api.routes.media as media_routes

    remote = TestClient(app, client=("192.0.2.10", 50000)).post(
        "/api/media/download-url", json={"object_key": "videos/v1/source.mp4"}
    )
    assert remote.status_code == 403

    monkeypatch.setattr(media_routes.settings, "app_env", "production")
    local = TestClient(app, client=("127.0.0.1", 50000)).post(
        "/api/media/download-url", json={"object_key": "videos/v1/source.mp4"}
    )
    assert local.status_code == 503


def test_media_routes_apply_bounded_per_ip_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.api.routes.media as media_routes

    client = Mock()
    client.generate_presigned_post.return_value = {
        "url": "https://s3.test",
        "fields": {"key": "videos/v1/x/original.mp4"},
    }
    app.dependency_overrides[get_s3_storage] = lambda: make_storage(client)
    monkeypatch.setattr(media_routes, "_MEDIA_RATE_LIMIT", 1)
    media_routes._request_times.clear()
    try:
        test_client = TestClient(app, client=("127.0.0.1", 50001))
        payload = {"filename": "dish.mp4", "content_type": "video/mp4", "file_size_bytes": 10}
        assert test_client.post("/api/videos/upload-url", json=payload).status_code == 200
        limited = test_client.post("/api/videos/upload-url", json=payload)
        assert limited.status_code == 429
        assert limited.headers["retry-after"]
        assert client.generate_presigned_post.call_count == 1
    finally:
        app.dependency_overrides.clear()
        media_routes._request_times.clear()
