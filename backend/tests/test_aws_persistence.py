"""Deterministic persistence tests with fake S3 and DynamoDB SDK clients."""

from __future__ import annotations

import io
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

from app.core.config import Settings
from app.processing.clarification import (
    ClarificationActorRole, ClarificationService, IngredientQuantityCorrection,
    TrustedIdentityContext, apply_approved_corrections, review_correction, submit_expert_answer,
)
from app.processing.clarification.models import ClarificationSession
from app.processing.media import ExtractedFrame, PreprocessingResult, VideoMetadata
from app.processing.orchestration.models import ProcessingArtifacts, ProcessingRun
from app.processing.orchestration.repository import make_idempotency_key
from app.processing.sampling import SampledFrame, SamplingResult, SamplingStatistics
from app.schemas import ProcessingJob, ProcessingStage, ProcessingStageEvent, Quantity, QuantityQualifier
from app.storage.artifacts import OwnerStorage
from app.storage.dynamodb import DynamoTable, PersistenceConflict, PersistenceError
from app.storage.processing import DynamoProcessingRepository
from app.storage.publication import PublicationNotReady, RecipePublicationService
from app.storage.recipes import DynamoRecipeRepository
from app.storage.s3 import S3Storage, S3StorageError
from scripts.aws_persistence_smoke import run_storage_smoke

from test_clarification import OWNER, REVIEWER, EXPERT, _session


SERIALIZER = TypeSerializer()
DESERIALIZER = TypeDeserializer()
BUCKET = "andaaz-test-private"
OWNER_ID = "owner-test"
SOURCE_ID = "video-test"
SOURCE_KEY = f"videos/{SOURCE_ID}/upload/original.mp4"
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _error(code: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


class FakeS3Client:
    def __init__(self):
        self.objects: dict[tuple[str, str], dict] = {}
        self.fail_put = False

    def put_object(self, **kwargs):
        if self.fail_put:
            raise _error("InternalError", "PutObject")
        identity = (kwargs["Bucket"], kwargs["Key"])
        if identity in self.objects and kwargs.get("IfNoneMatch") == "*":
            raise _error("PreconditionFailed", "PutObject")
        body = kwargs["Body"]
        data = body.read() if hasattr(body, "read") else bytes(body)
        self.objects[identity] = {
            "Body": data, "ContentType": kwargs.get("ContentType"),
            "Metadata": kwargs.get("Metadata", {}), "LastModified": NOW,
        }
        return {"ETag": '"fake-etag"'}

    def head_object(self, *, Bucket, Key):
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise _error("404", "HeadObject")
        return {"ContentLength": len(item["Body"]), "ContentType": item["ContentType"],
                "Metadata": item["Metadata"], "ETag": '"fake-etag"', "LastModified": NOW}

    def get_object(self, *, Bucket, Key):
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise _error("NoSuchKey", "GetObject")
        return {"Body": io.BytesIO(item["Body"])}

    def download_file(self, bucket, key, destination):
        item = self.objects.get((bucket, key))
        if item is None:
            raise _error("NoSuchKey", "GetObject")
        Path(destination).write_bytes(item["Body"])


class FakeDynamoClient:
    def __init__(self):
        self.items: dict[tuple[str, str], dict] = {}
        self.fail_after_commit = False
        self.fail_before_commit = False
        self.transactions = 0

    @staticmethod
    def _decode(value):
        return DESERIALIZER.deserialize(value)

    @staticmethod
    def _encode(value):
        return SERIALIZER.serialize(value)

    def get_item(self, *, TableName, Key, ConsistentRead=False):
        assert ConsistentRead is True
        key = (self._decode(Key["PK"]), self._decode(Key["SK"]))
        item = self.items.get(key)
        return {"Item": deepcopy(item)} if item else {}

    def _condition(self, current, request):
        expression = request.get("ConditionExpression")
        if not expression:
            return True
        if "attribute_not_exists(PK)" in expression:
            return current is None
        if current is None:
            return False
        current = {name: self._decode(value) for name, value in current.items()}
        values = {name: self._decode(value)
                  for name, value in request.get("ExpressionAttributeValues", {}).items()}
        for clause in expression.split(" AND "):
            lhs, rhs = [part.strip() for part in clause.split("=", maxsplit=1)]
            if current.get(lhs) != values[rhs]:
                return False
        return True

    def transact_write_items(self, *, TransactItems):
        self.transactions += 1
        if self.fail_before_commit:
            self.fail_before_commit = False
            raise _error("InternalServerError", "TransactWriteItems")
        operations = []
        for wrapper in TransactItems:
            operation, request = next(iter(wrapper.items()))
            if operation == "Put":
                item = {key: self._decode(value) for key, value in request["Item"].items()}
                identity = (item["PK"], item["SK"])
                current = self.items.get(identity)
            elif operation == "ConditionCheck":
                key = request["Key"]
                identity = (self._decode(key["PK"]), self._decode(key["SK"]))
                current = self.items.get(identity)
                item = None
            else:
                raise AssertionError(f"Unexpected transaction operation {operation}")
            if not self._condition(current, request):
                raise ClientError({
                    "Error": {"Code": "TransactionCanceledException", "Message": "conditional conflict"},
                    "CancellationReasons": [{"Code": "ConditionalCheckFailed"}],
                }, "TransactWriteItems")
            operations.append((operation, identity, item))
        for operation, identity, item in operations:
            if operation == "Put":
                self.items[identity] = {key: self._encode(value) for key, value in item.items()}
        if self.fail_after_commit:
            self.fail_after_commit = False
            raise _error("InternalServerError", "TransactWriteItems")
        return {}

    def query(self, *, TableName, ConsistentRead, KeyConditionExpression,
              ExpressionAttributeValues, Limit, ExclusiveStartKey=None):
        assert ConsistentRead is True
        values = {name: self._decode(value) for name, value in ExpressionAttributeValues.items()}
        pk, prefix = values[":pk"], values[":prefix"]
        after = self._decode(ExclusiveStartKey["SK"]) if ExclusiveStartKey else None
        rows = [value for (partition, sort), value in sorted(self.items.items())
                if partition == pk and sort.startswith(prefix) and (after is None or sort > after)]
        selected = rows[:Limit]
        response = {"Items": deepcopy(selected)}
        if len(rows) > Limit:
            last = selected[-1]
            response["LastEvaluatedKey"] = {"PK": last["PK"], "SK": last["SK"]}
        return response


def _storage():
    config = Settings(aws_region="ap-southeast-2", aws_profile=None, aws_s3_bucket=BUCKET,
                      aws_dynamodb_table="andaaz-se")
    s3_client = FakeS3Client()
    dynamo_client = FakeDynamoClient()
    s3 = S3Storage(config=config, s3_client=s3_client)
    table = DynamoTable(config=config, client=dynamo_client)
    return OwnerStorage(OWNER_ID, table=table, s3=s3), s3_client, dynamo_client


def _run(owner_id=OWNER_ID, source_id=SOURCE_ID, source_key=SOURCE_KEY, *, config_fingerprint="config-v1"):
    idem = make_idempotency_key(owner_id, source_key, config_fingerprint)
    return ProcessingRun(
        job=ProcessingJob(id="job-" + idem[:32], source_video_id=source_id, created_at=NOW, updated_at=NOW),
        owner_id=owner_id, idempotency_key=idem, config_fingerprint=config_fingerprint,
        artifacts={"source_video_id": source_id, "source_key": source_key},
    )


def _with_local_media(run: ProcessingRun, tmp_path: Path) -> ProcessingRun:
    original = tmp_path / "source.mp4"
    original.write_bytes(b"mock-original")
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"mock-canonical-wav")
    frame = tmp_path / "frame.jpg"
    frame.write_bytes(b"mock-evidence-frame")
    metadata = VideoMetadata(duration_seconds=5.0, width=640, height=360, frame_rate=25,
                             has_audio=True, video_codec="h264", audio_codec="aac")
    preprocessing = PreprocessingResult(
        source_video_id=SOURCE_ID, original_video_path=str(original), audio_path=str(audio),
        video_metadata=metadata, generated_artifact_paths=[str(audio)],
        frames=[ExtractedFrame(path=str(frame), requested_seconds=1, actual_seconds=1.04)],
    )
    sampled = SampledFrame(
        source_video_id=SOURCE_ID, requested_seconds=1, actual_seconds=1.04,
        frame_path=str(frame), frame_id="frame-1", importance_score=0.7,
        selection_reason="visual_change",
    )
    sampling = SamplingResult(
        source_video_id=SOURCE_ID, frames=[sampled],
        statistics=SamplingStatistics(
            duration_seconds=5, requested_interval_seconds=2, effective_interval_seconds=2,
            candidate_count=3, selected_count=1, frame_budget=30, baseline_count=1,
            scene_transition_count=0, near_duplicate_suppressed_count=0,
            mean_importance_score=0.7, cache_hit=False,
            analysis_window_start_seconds=0, analysis_window_end_seconds=5,
        ),
    )
    return run.model_copy(update={
        "artifacts": run.artifacts.model_copy(update={
            "preprocessing": preprocessing, "sampling": sampling,
        }),
    })


def test_table_client_and_bucket_configuration_are_lazy_and_validated():
    client = FakeDynamoClient()
    table = DynamoTable(client=client, table_name="custom-table")
    assert table.name == "custom-table"
    with pytest.raises(PersistenceError, match="AWS_DYNAMODB_TABLE"):
        DynamoTable(client=client, table_name=None, config=Settings(aws_dynamodb_table=None)).get("p", "s")


def test_durable_job_creation_idempotency_restart_and_owner_isolation():
    owner, _, _ = _storage()
    owner.register_source(SOURCE_ID, SOURCE_KEY)
    repo_one = DynamoProcessingRepository(owner)
    run = _run()
    created, inserted = repo_one.create(run)
    assert inserted and created.repository_version == 1
    repo_two = DynamoProcessingRepository(owner)
    recovered = repo_two.get_by_idempotency_key(run.idempotency_key, owner_id=OWNER_ID)
    assert recovered == created
    duplicate, inserted_again = repo_two.create(run)
    assert duplicate == created and not inserted_again
    with pytest.raises(PermissionError, match="different owner"):
        repo_two.get(run.job.id, owner_id="someone-else")
    other_owner = OwnerStorage("someone-else", table=owner.table, s3=owner.s3)
    assert DynamoProcessingRepository(other_owner).get(run.job.id, owner_id="someone-else") is None


def test_conditional_checkpoint_update_and_stage_history_survive_restart():
    owner, _, ddb = _storage()
    owner.register_source(SOURCE_ID, SOURCE_KEY)
    first_repo = DynamoProcessingRepository(owner)
    original, _ = first_repo.create(_run())
    changed = original.model_copy(deep=True)
    event = ProcessingStageEvent(stage=ProcessingStage.PREPROCESSING, status="completed", started_at=NOW,
                                 completed_at=NOW + timedelta(seconds=1), progress_percent=5)
    changed.stage_history.append(event)
    changed.job = changed.job.model_copy(update={
        "stage": ProcessingStage.PREPROCESSING, "updated_at": NOW + timedelta(seconds=1),
        "stage_history": [event],
    })
    updated = first_repo.save(changed, expected_updated_at=NOW)
    assert updated.repository_version == 2
    with pytest.raises(PersistenceConflict):
        first_repo.save(original)
    restored = DynamoProcessingRepository(owner).get(updated.job.id, owner_id=OWNER_ID)
    assert restored.stage_history == [event]
    assert restored.job.stage_history == [event]
    page = first_repo.list_jobs(owner_id=OWNER_ID, limit=1)
    assert len(page.items) == 1 and page.next_cursor is None
    assert all(len(json.dumps({"PK": pk, "SK": sk, "item": item}, default=str)) < 20_000
               for (pk, sk), item in ddb.items.items())


def test_content_addressed_media_paths_restore_after_workspace_and_process_restart(tmp_path):
    owner, s3_client, _ = _storage()
    owner.register_source(SOURCE_ID, SOURCE_KEY)
    repo = DynamoProcessingRepository(owner)
    run = _with_local_media(_run(), tmp_path)
    saved, _ = repo.create(run)
    persisted = DynamoProcessingRepository(owner).get(saved.job.id, owner_id=OWNER_ID)
    assert persisted.artifacts.preprocessing.audio_path.startswith(f"s3://{BUCKET}/artifacts/v1/")
    assert persisted.artifacts.sampling.frames[0].frame_path.startswith(f"s3://{BUCKET}/artifacts/v1/")
    assert persisted.artifacts.preprocessing.original_video_path == f"s3://{BUCKET}/{SOURCE_KEY}"
    restored_video = tmp_path / "downloaded-original.mp4"
    restored_video.write_bytes(b"downloaded-original")
    workspace = tmp_path / "resume-workspace"
    resumed = DynamoProcessingRepository(owner).restore_for_workspace(
        persisted, workspace, original_video_path=restored_video,
    )
    assert Path(resumed.artifacts.preprocessing.audio_path).read_bytes() == b"mock-canonical-wav"
    assert Path(resumed.artifacts.sampling.frames[0].frame_path).read_bytes() == b"mock-evidence-frame"
    assert resumed.artifacts.preprocessing.original_video_path == str(restored_video.resolve())
    assert s3_client.objects


def test_s3_checksum_failure_and_immutable_collision_are_detected():
    owner, s3_client, _ = _storage()
    reference = owner.reference("jobs/checksum", b'{"ok":true}')
    owner.write(reference, b'{"ok":true}')
    owner.write(reference, b'{"ok":true}')
    with pytest.raises(S3StorageError, match="checksum or size"):
        owner.s3.read_verified_bytes(reference.key, sha256="0" * 64, size_bytes=reference.size_bytes)
    s3_client.objects[(BUCKET, reference.key)]["Body"] = b'{"tampered":true}'
    with pytest.raises(S3StorageError, match="different content"):
        owner.write(reference, b'{"ok":true}')


def test_s3_failure_leaves_no_dynamodb_pointer_and_retry_recovers():
    owner, s3_client, ddb = _storage()
    owner.register_source(SOURCE_ID, SOURCE_KEY)
    repo = DynamoProcessingRepository(owner)
    s3_client.fail_put = True
    with pytest.raises(S3StorageError):
        repo.create(_run())
    s3_client.fail_put = False
    assert repo.get_by_idempotency_key(_run().idempotency_key, owner_id=OWNER_ID) is None
    created, inserted = repo.create(_run())
    assert inserted and repo.get(created.job.id, owner_id=OWNER_ID) == created

    next_run = _run(config_fingerprint="config-v2")
    ddb.fail_before_commit = True
    with pytest.raises(PersistenceError):
        repo.create(next_run)
    assert repo.get_by_idempotency_key(next_run.idempotency_key, owner_id=OWNER_ID) is None
    retried, inserted = repo.create(next_run)
    assert inserted and retried.job.id == next_run.job.id


def test_lost_dynamodb_create_response_is_resolved_idempotently():
    owner, _, ddb = _storage()
    owner.register_source(SOURCE_ID, SOURCE_KEY)
    ddb.fail_after_commit = True
    run = _run()
    recovered, created = DynamoProcessingRepository(owner).create(run)
    assert not created and recovered.job.id == run.job.id


def _stable_recipe_evidence(session: ClarificationSession) -> ClarificationSession:
    data = session.model_dump(mode="json")

    def replace(value):
        if isinstance(value, dict):
            if value.get("source_kind") == "visual" and value.get("uri") == "frame.jpg":
                value["uri"] = f"s3://{BUCKET}/evidence/{session.source_video_id}/job-1/frame.jpg"
            for child in value.values():
                replace(child)
        elif isinstance(value, list):
            for child in value:
                replace(child)

    replace(data)
    return ClarificationSession.model_validate(data)


def _answer_and_revise(session: ClarificationSession):
    item = next(item for item in session.items if "milk" in item.question.request.related_entity_ids)
    expert = TrustedIdentityContext(actor_id=EXPERT.actor_id, role=ClarificationActorRole.EXPERT)
    owner = TrustedIdentityContext(actor_id=OWNER.actor_id, role=ClarificationActorRole.OWNER)
    reviewer = TrustedIdentityContext(actor_id=REVIEWER.actor_id, role=ClarificationActorRole.REVIEWER)
    answered = submit_expert_answer(
        session, item.question.request.id, "I add 250 ml of milk.", identity=expert,
        expected_session_version=session.workflow_version,
        structured_correction=IngredientQuantityCorrection(
            target_id="milk", quantity=Quantity(amount="250", unit="ml", qualifier=QuantityQualifier.EXACT,
                                                 source_text="250 ml"),
        ),
    )
    answered_item = next(value for value in answered.items if value.question.request.id == item.question.request.id)
    reviewed = review_correction(
        answered, answered_item.proposals[-1].id, approve=True, identity=reviewer,
        expected_session_version=answered.workflow_version,
    )
    revised = apply_approved_corrections(
        reviewed, identity=owner, expected_session_version=reviewed.workflow_version,
        expected_revision_id=reviewed.current_revision_id,
    )
    return answered, reviewed, revised


def test_clarification_answer_history_and_immutable_revision_persist(tmp_path):
    owner, _, _ = _storage()
    source_id = "video-1"
    owner.register_source(source_id, f"videos/{source_id}/upload/original.mp4")
    session = _stable_recipe_evidence(_session(tmp_path)[2])
    repository = DynamoRecipeRepository(owner)
    stored = repository.save(session)
    assert repository.get(session.recipe_id) == stored
    milk = next(item for item in stored.items if "milk" in item.question.request.related_entity_ids)
    first_answer = submit_expert_answer(
        stored, milk.question.request.id, "I use the small cup.", identity=EXPERT,
        expected_session_version=stored.workflow_version,
    )
    repository.save(first_answer, expected_workflow_version=stored.workflow_version)
    second_answer = submit_expert_answer(
        first_answer, milk.question.request.id, "I use 250 ml.", identity=EXPERT,
        expected_session_version=first_answer.workflow_version,
        structured_correction=IngredientQuantityCorrection(
            target_id="milk", quantity=Quantity(amount="250", unit="ml", qualifier=QuantityQualifier.EXACT,
                                                 source_text="250 ml"),
        ),
    )
    repository.save(second_answer, expected_workflow_version=first_answer.workflow_version)
    reread = repository.get(session.recipe_id)
    saved_item = next(item for item in reread.items if item.question.request.id == milk.question.request.id)
    assert [answer.response.answer for answer in saved_item.answer_history] == [
        "I use the small cup.", "I use 250 ml.",
    ]
    assert saved_item.answer_history[-1].human_evidence.source_kind.value == "human"
    reviewer = TrustedIdentityContext(actor_id=REVIEWER.actor_id, role=ClarificationActorRole.REVIEWER)
    owner_identity = TrustedIdentityContext(actor_id=OWNER.actor_id, role=ClarificationActorRole.OWNER)
    reviewed = review_correction(
        second_answer, saved_item.proposals[-1].id, approve=True, identity=reviewer,
        expected_session_version=second_answer.workflow_version,
    )
    repository.save(reviewed, expected_workflow_version=second_answer.workflow_version)
    revised = apply_approved_corrections(
        reviewed, identity=owner_identity, expected_session_version=reviewed.workflow_version,
        expected_revision_id=reviewed.current_revision_id,
    )
    persisted = repository.save(revised, expected_workflow_version=reviewed.workflow_version)
    assert persisted.current_verification.status.value == "validated"
    assert repository.get_revision(session.recipe_id, session.current_revision_id) == session.revisions[0]
    assert repository.get(session.recipe_id) == persisted
    assert [item.revision_number for item in repository.list_revisions(session.recipe_id)] == [1, 2]
    assert repository.list_recipes(limit=10).items[0].current_revision_id == persisted.current_revision_id


def test_recipe_stale_workflow_write_rejected_and_unresolved_publication_blocked(tmp_path):
    owner, _, _ = _storage()
    session = _stable_recipe_evidence(_session(tmp_path)[2])
    owner.register_source(session.source_video_id, f"videos/{session.source_video_id}/upload/original.mp4")
    repository = DynamoRecipeRepository(owner)
    repository.save(session)
    service = RecipePublicationService(repository)
    with pytest.raises(PublicationNotReady, match="unresolved essential"):
        service.approve(session.recipe_id, session.current_revision_id, owner_id=OWNER_ID, actor_id=OWNER_ID)
    changed = submit_expert_answer(
        session, session.items[0].question.request.id, "Answer", identity=EXPERT,
        expected_session_version=session.workflow_version,
    )
    repository.save(changed, expected_workflow_version=session.workflow_version)
    with pytest.raises(PersistenceConflict):
        repository.save(session, expected_workflow_version=0)


def test_exact_revision_owner_approval_and_private_publication_are_separate(tmp_path):
    owner, _, _ = _storage()
    initial = _stable_recipe_evidence(_session(tmp_path)[2])
    owner.register_source(initial.source_video_id, f"videos/{initial.source_video_id}/upload/original.mp4")
    answered, reviewed, revised = _answer_and_revise(initial)
    repository = DynamoRecipeRepository(owner)
    repository.save(initial)
    repository.save(answered, expected_workflow_version=initial.workflow_version)
    repository.save(reviewed, expected_workflow_version=answered.workflow_version)
    repository.save(revised, expected_workflow_version=reviewed.workflow_version)
    service = RecipePublicationService(repository, clock=lambda: NOW + timedelta(minutes=1))
    approval = service.approve(revised.recipe_id, revised.current_revision_id,
                               owner_id=OWNER_ID, actor_id=OWNER_ID)
    assert approval.revision_id == revised.current_revision_id
    with pytest.raises(PublicationNotReady, match="Explicit owner approval"):
        service.publish(revised.recipe_id, revised.current_revision_id, "wrong-approval",
                        owner_id=OWNER_ID, actor_id=OWNER_ID, title="Family recipe")
    published = service.publish(revised.recipe_id, revised.current_revision_id, approval.id,
                                owner_id=OWNER_ID, actor_id=OWNER_ID, title="Family recipe")
    assert published.visibility == "private"
    assert service.get_published(revised.recipe_id, owner_id=OWNER_ID) == published
    assert service.get_published(revised.recipe_id, owner_id=OWNER_ID,
                                 revision_id=revised.current_revision_id) == published
    with pytest.raises(PermissionError):
        service.get_published(revised.recipe_id, owner_id="another-owner")


class SmokeS3:
    def __init__(self):
        self.objects = {}
        self.calls = []

    def put_object(self, **kwargs):
        self.calls.append("put")
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]

    def get_object(self, **kwargs):
        self.calls.append("get")
        return {"Body": io.BytesIO(self.objects[(kwargs["Bucket"], kwargs["Key"])])}

    def delete_object(self, **kwargs):
        self.calls.append("delete")
        self.objects.pop((kwargs["Bucket"], kwargs["Key"]), None)


class SmokeDynamo:
    def __init__(self, *, corrupt=False):
        self.items = {}
        self.calls = []
        self.corrupt = corrupt

    def put_item(self, **kwargs):
        self.calls.append("put")
        key = (kwargs["Item"]["PK"]["S"], kwargs["Item"]["SK"]["S"])
        self.items[key] = kwargs["Item"]

    def get_item(self, **kwargs):
        self.calls.append("get")
        key = (kwargs["Key"]["PK"]["S"], kwargs["Key"]["SK"]["S"])
        item = deepcopy(self.items.get(key))
        if item and self.corrupt:
            item["run_id"]["S"] = "mismatch"
        return {"Item": item} if item else {}

    def delete_item(self, **kwargs):
        self.calls.append("delete")
        key = (kwargs["Key"]["PK"]["S"], kwargs["Key"]["SK"]["S"])
        self.items.pop(key, None)


def test_optional_smoke_round_trip_is_bounded_and_cleans_sentinels():
    s3, dynamo = SmokeS3(), SmokeDynamo()
    assert run_storage_smoke(s3, dynamo, bucket=BUCKET, table="andaaz-se", run_id="run-16")
    assert s3.calls == ["put", "get", "delete"]
    assert dynamo.calls == ["put", "get", "delete"]
    assert not s3.objects and not dynamo.items


def test_optional_smoke_cleans_up_after_validation_failure():
    s3, dynamo = SmokeS3(), SmokeDynamo(corrupt=True)
    with pytest.raises(RuntimeError, match="did not round-trip"):
        run_storage_smoke(s3, dynamo, bucket=BUCKET, table="andaaz-se", run_id="run-17")
    assert s3.calls[-1] == "delete" and dynamo.calls[-1] == "delete"
    assert not s3.objects and not dynamo.items


def test_optional_smoke_rejects_unsafe_identifier_before_aws_calls():
    s3, dynamo = SmokeS3(), SmokeDynamo()
    with pytest.raises(ValueError, match="safe isolated"):
        run_storage_smoke(s3, dynamo, bucket=BUCKET, table="andaaz-se", run_id="../bad")
    assert not s3.calls and not dynamo.calls
