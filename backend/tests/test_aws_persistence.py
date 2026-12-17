"""AWS persistence and private publication through injected, stateful client fakes."""

from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from app.agents import ExtractionService
from app.agents.contracts import ExtractedClaim, ExtractionOutcome
from app.processing.alignment import AlignmentResult
from app.processing.clarification import ClarificationService, ConcurrentDraftUpdate
from app.processing.orchestration import ProcessingOutcome
from app.processing.transcription import TranscriptionResult
from app.processing.verification import TacitVerifyStatus
from app.schemas import AlignedEvent, EvidenceReference, ProcessingJob, ProcessingJobStatus, ProcessingStage, Quantity, SpeechEvent
from app.storage.artifacts import OwnerStorage
from app.storage.drafts import DynamoClarificationRepository
from app.storage.dynamodb import DynamoTable, PersistenceConflict, PersistenceError, _decode, _encode
from app.storage.jobs import DynamoProcessingJobRepository
from app.storage.publication import PublicationNotReady, RecipePublicationService
from app.storage.s3 import S3ObjectNotFoundError, S3Storage, S3StorageError

NOW = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
BUCKET = "private-kitchen"
KEY = "videos/video/upload/original.mp4"
POLICY = {"owner": {"create", "read", "apply", "approve", "publish"}, "cook": {"submit"}, "reviewer": {"review"}}


def error(code, operation, **details):
    return ClientError({"Error": {"Code": code}, **details}, operation)


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.puts = []
        self.gets = []
        self.fail_scope = None

    def put_object(self, **request):
        key = request["Key"]
        assert request["Bucket"] == BUCKET
        assert request["IfNoneMatch"] == "*" and "ACL" not in request
        if self.fail_scope is not None and self.fail_scope in key:
            raise error("AccessDenied", "PutObject")
        if key in self.objects:
            raise error("PreconditionFailed", "PutObject")
        self.objects[key] = (request["Body"], request["Metadata"])
        self.puts.append(key)

    def head_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise error("404", "HeadObject")
        body, meta = self.objects[Key]
        return {"ContentLength": len(body), "Metadata": meta}

    def get_object(self, *, Bucket, Key):
        self.gets.append(Key)
        if Key not in self.objects:
            raise error("NoSuchKey", "GetObject")
        return {"Body": BytesIO(self.objects[Key][0])}


class FakeDynamo:
    def __init__(self):
        self.rows = {}
        self.commits = 0
        self.page_size = 2
        self.before_commit = None
        self.failure = None

    @staticmethod
    def key(item):
        return item["PK"], item["SK"]

    def get_item(self, *, TableName, Key, ConsistentRead):
        assert TableName == "andaaz" and ConsistentRead
        item = self.rows.get(self.key(_decode(Key)))
        return {"Item": _encode(item)} if item is not None else {}

    def query(self, *, TableName, ConsistentRead, KeyConditionExpression, ExpressionAttributeValues,
              ExclusiveStartKey=None):
        assert TableName == "andaaz" and ConsistentRead
        assert KeyConditionExpression == "PK = :pk AND begins_with(SK, :prefix)"
        terms = _decode(ExpressionAttributeValues)
        cursor = self.key(_decode(ExclusiveStartKey)) if ExclusiveStartKey else ("", "")
        hits = sorted((key, item) for key, item in self.rows.items()
                      if key > cursor and key[0] == terms[":pk"] and key[1].startswith(terms[":prefix"]))
        selected = hits[:self.page_size]
        response = {"Items": [_encode(item) for _, item in selected]}
        if len(selected) < len(hits):
            last = selected[-1][1]
            response["LastEvaluatedKey"] = _encode({"PK": last["PK"], "SK": last["SK"]})
        return response

    def transact_write_items(self, *, TransactItems):
        if self.before_commit:
            hook, self.before_commit = self.before_commit, None
            hook()
        if self.failure == "before":
            self.failure = None
            raise ReadTimeoutError(endpoint_url="https://dynamodb.fake")
        puts = []
        for operation in TransactItems:
            kind, parameters = next(iter(operation.items()))
            assert parameters["TableName"] == "andaaz"
            item = _decode(parameters["Item" if kind == "Put" else "Key"])
            key = self.key(item)
            current = self.rows.get(key)
            condition = parameters.get("ConditionExpression")
            valid = True
            if condition == "attribute_not_exists(PK)":
                valid = current is None
            elif condition:
                values = _decode(parameters["ExpressionAttributeValues"])
                valid = current is not None and all(
                    current.get(attribute) == values[placeholder]
                    for attribute, placeholder in (term.split(" = ") for term in condition.split(" AND "))
                )
            if not valid:
                raise error("TransactionCanceledException", "TransactWriteItems",
                            CancellationReasons=[{"Code": "ConditionalCheckFailed"}])
            if kind == "Put":
                puts.append((key, item))
            else:
                assert kind == "ConditionCheck"
        self.rows.update(puts)
        self.commits += 1
        if self.failure == "after":
            self.failure = None
            raise ReadTimeoutError(endpoint_url="https://dynamodb.fake")
        return {}


@pytest.fixture
def aws():
    return FakeDynamo(), FakeS3()


def owner(aws, identity="owner"):
    dynamo, s3 = aws
    return OwnerStorage(identity, table=DynamoTable(client=dynamo, table_name="andaaz"),
                        s3=S3Storage(s3_client=s3, bucket_name=BUCKET))


def repos(aws):
    scope = owner(aws)
    scope.register_source("video", KEY)
    repository = DynamoClarificationRepository(scope)
    clarify = ClarificationService(
        repository, clock=lambda: NOW,
        authorize=lambda actor, draft, op: draft == "recipe" and op in POLICY.get(actor, set()),
    )
    publish = RecipePublicationService(
        repository, clock=lambda: NOW,
        authorize=lambda actor, draft, op: draft == "recipe" and op in POLICY.get(actor, set()),
    )
    return repository, clarify, publish


def claim(key, kind, text, links=(), *, quantity=None):
    ref = EvidenceReference(id=f"ref-{key}", source_id="video", source_kind="speech",
                            uri=f"s3://{BUCKET}/audio/video/{key}.wav", start_seconds=1, end_seconds=2, excerpt=text)
    return ExtractedClaim(
        id=key, kind=kind, basis="stated", source_text=text, evidence_ids=[ref.id], evidence=[ref],
        related_claim_ids=list(links), source_event_ids=[f"source-{key}"], start_seconds=1, end_seconds=2,
        quantity=quantity,
    )


def extraction(*, needs_review=False):
    claims = [claim("stir", "action", "Stir the rice")]
    if needs_review:
        claims = [
            claim("rice", "ingredient", "rice"),
            claim("measure", "quantity", "2", ["rice"], quantity=Quantity(amount=2, qualifier="exact", source_text="2")),
            claim("add", "action", "Add rice", ["rice"]),
        ]
    return ExtractionOutcome(job_id="job", source_video_id="video", status="draft", claims=claims,
                             evidence=[ref for item in claims for ref in item.evidence])


def open_question(clarify, text="2 cups"):
    draft = clarify.create_draft("recipe", extraction(needs_review=True), actor_id="owner")
    case, = draft.cases
    clarify.submit_answer("recipe", case.revision_id, case.id, actor_id="cook",
                          answer={"kind": "quantity", "text": text}, reason="Family cook confirmed.")
    return draft, case


def approved(clarify, case):
    return clarify.review_answer("recipe", case.revision_id, case.id, actor_id="reviewer", approved=True,
                                 reason="Reviewed answer.")


def test_jobs_hold_stage_history_and_lazy_outcomes(aws):
    scope = owner(aws)
    scope.register_source("video", KEY)
    jobs = DynamoProcessingJobRepository(scope)
    job = ProcessingJob(id="job", source_video_id="video", created_at=NOW, updated_at=NOW)
    queued = jobs.save(job)
    ref = extraction().evidence[0]
    event = SpeechEvent(id="speech", start_seconds=1, end_seconds=2, original_text="Stir the rice", evidence=[ref])
    align = AlignmentResult(source_video_id="video", aligned_events=[
        AlignedEvent(id="align", start_seconds=1, end_seconds=2, speech_event_ids=["speech"],
                     confidence=0.8, evidence=[ref]),
    ])
    final = job.model_copy(update={"updated_at": NOW + timedelta(seconds=1), "status": ProcessingJobStatus.COMPLETED,
                                   "stage": ProcessingStage.COMPLETED, "progress_percent": 100})
    # Construct through the shared contract so status and stage use the schema enums.
    outcome = ProcessingOutcome(
        source_key=KEY, job=ProcessingJob.model_validate(final.model_dump()),
        stages=["preprocessing", "transcribing", "aligning", "completed"], alignment=align,
        transcription=TranscriptionResult(
            source_video_id="video", audio_sha256="audio-hash", language="en-IN", job_name="transcribe",
            audio_s3_key="audio/video/staged.wav", result_s3_key="transcriptions/sha.json", cache_hit=False,
            speech_events=[event],
        ),
    )
    done = jobs.save_outcome(outcome, expected_version=queued.version)
    assert done.stages == ["queued", "preprocessing", "transcribing", "aligning", "completed"]
    replay = DynamoProcessingJobRepository(owner(aws))
    assert replay.get("job") == done and not aws[1].gets
    assert replay.get("job", version=1) == queued
    assert replay.get_outcome("job") == outcome
    assert replay.save_outcome(outcome, expected_version=1) == done
    assert len(aws[1].puts) == 1
    with pytest.raises(PersistenceConflict):
        replay.save(job)


def test_draft_graph_validation_and_history_are_read_after_restart(aws):
    repository, clarify, _ = repos(aws)
    draft, case = open_question(clarify)
    before = draft.current_revision
    decision = approved(clarify, case)
    restarted, fresh_service, _ = repos(aws)
    assert restarted.approved_corrections("recipe") == [decision]
    revised = fresh_service.apply_approved("recipe", before.id, [case.id], actor_id="owner")
    snapshot = restarted.load("recipe")
    assert snapshot.revisions == [before, revised] and snapshot.current_revision == revised
    assert revised.validation.status == "passed"
    assert restarted.get_validation("recipe", revised.id) == revised.validation
    graph = restarted.get_graph("recipe", revised.id)
    assert graph == revised.graph
    human = [node.reference for node in graph.nodes if node.type == "evidence" and node.reference.source_kind == "human"]
    assert len(human) == 1 and human[0].excerpt == "2 cups" and human[0].start_seconds is None
    assert revised.corrections[0].expert_id == "cook" and revised.corrections[0].reviewer_id == "reviewer"
    assert restarted.pending_requests("recipe") == []
    assert repository.get_revision("recipe", before.id) == before
    assert fresh_service.apply_approved("recipe", before.id, [case.id], actor_id="owner") == revised


def test_metadata_and_pending_case_queries_do_not_fetch_other_artifacts(aws):
    repository, clarify, _ = repos(aws)
    draft = clarify.create_draft("recipe", extraction(needs_review=True), actor_id="owner")
    before = len(aws[1].gets)
    assert repository.get_metadata("recipe").current_revision_id == draft.current_revision_id
    assert len(repository.list_recipes()) == 1 and len(aws[1].gets) == before
    assert repository.pending_requests("recipe") == draft.cases
    acquired = aws[1].gets[before:]
    assert len(acquired) == 1 and "/clarification/" in acquired[0]


def test_immutable_historical_revision_rejects_overwrite(aws):
    repository, clarify, _ = repos(aws)
    draft = clarify.create_draft("recipe", extraction(), actor_id="owner")
    attempted = draft.model_copy(deep=True)
    attempted.version += 1
    attempted.current_revision.extraction.claims[0].source_text = "Replace history"
    with pytest.raises(PersistenceConflict, match="immutable"):
        repository.save(attempted, expected_version=draft.version)
    assert repository.load("recipe") == draft


def test_recipe_cas_rejects_stale_writer_after_concurrent_change(aws):
    repository, clarify, _ = repos(aws)
    first = clarify.create_draft("recipe", extraction(needs_review=True), actor_id="owner")
    stale = first.model_copy(deep=True)
    stale.version += 1
    clarify.submit_answer("recipe", first.current_revision_id, first.cases[0].id,
                          actor_id="cook", answer={"kind": "unknown", "reason": "I do not know"},
                          reason="Recorded family answer")
    with pytest.raises(ConcurrentDraftUpdate):
        repository.save(stale, expected_version=1)
    assert repository.load("recipe").cases[0].submission.answer.kind == "unknown"


@pytest.mark.parametrize("failure", ["s3", "before", "after"])
def test_partial_failures_do_not_expose_incomplete_draft_and_exact_retry_is_safe(aws, failure):
    repository, clarify, _ = repos(aws)
    # Capture the intended first snapshot without AWS so its timestamps/IDs stay fixed across retries.
    from app.processing.clarification import InMemoryClarificationRepository
    local = ClarificationService(InMemoryClarificationRepository(), authorize=lambda *_: True, clock=lambda: NOW)
    draft = local.create_draft("recipe", extraction(), actor_id="owner")
    if failure == "s3":
        aws[1].fail_scope = "/validation/"
    else:
        aws[0].failure = failure
    with pytest.raises((PersistenceError, S3StorageError)):
        repository.save(draft, expected_version=None)
    if failure == "after":
        assert repository.load("recipe") == draft
    else:
        assert repository.get_metadata("recipe") is None
        assert repository.get_revision("recipe", draft.current_revision_id) is None
    aws[1].fail_scope = None
    repository.save(draft, expected_version=None)
    assert repository.load("recipe") == draft
    assert len(aws[1].puts) == len(set(aws[1].puts)) == 4


def test_read_refuses_corrupt_or_missing_committed_artifact(aws):
    repository, clarify, _ = repos(aws)
    draft = clarify.create_draft("recipe", extraction(), actor_id="owner")
    key = repository.get_revision_metadata("recipe", draft.current_revision_id).graph.key
    content, headers = aws[1].objects[key]
    aws[1].objects[key] = (b"x" * len(content), headers)
    with pytest.raises(S3StorageError, match="digest"):
        repository.get_graph("recipe", draft.current_revision_id)
    del aws[1].objects[key]
    with pytest.raises(S3ObjectNotFoundError):
        repository.get_graph("recipe", draft.current_revision_id)


def test_artifact_writes_never_overwrite_existing_keys(aws):
    storage = owner(aws).s3
    storage.put_immutable_json("example/item", b'{"first": true}')
    with pytest.raises(S3StorageError, match="different content"):
        storage.put_immutable_json("example/item", b'{"second": true}')
    assert aws[1].objects["example/item"][0] == b'{"first": true}'


@pytest.mark.parametrize("uri", [
    "https://signed.example.com/object?signature=short-lived", "s3://other-bucket/audio/video/file.wav",
    "s3://private-kitchen/audio/other-video/file.wav", "local.wav",
])
def test_private_reference_isolation_and_owner_queries(aws, uri):
    repository, clarify, _ = repos(aws)
    draft = clarify.create_draft("recipe", extraction(), actor_id="owner")
    other = owner(aws, "other-owner")
    other_repo = DynamoClarificationRepository(other)
    assert other_repo.get_revision("recipe", draft.current_revision_id) is None
    assert other_repo.list_recipes() == []
    with pytest.raises(PermissionError):
        other.register_source("video", KEY)
    with pytest.raises(PermissionError):
        other_repo.save(draft, expected_version=None)
    escaped = extraction()
    escaped.evidence[0].uri = uri
    escaped.claims[0].evidence[0].uri = uri
    uploaded = len(aws[1].puts)
    with pytest.raises(PermissionError):
        repository.owner.check_evidence("video", KEY, escaped)
    assert len(aws[1].puts) == uploaded


def test_publication_requires_authorized_approval_and_remains_private(aws):
    repository, clarify, publish = repos(aws)
    draft = clarify.create_draft("recipe", extraction(), actor_id="owner")
    revision = draft.current_revision_id
    with pytest.raises(PublicationNotReady, match="explicit"):
        publish.publish("recipe", revision, "unknown", actor_id="owner")
    with pytest.raises(PermissionError):
        publish.approve("recipe", revision, actor_id="cook", title="Family rice")
    approval = publish.approve("recipe", revision, actor_id="owner", title="Family rice")
    with pytest.raises(PermissionError):
        publish.publish("recipe", revision, approval.id, actor_id="cook")
    before = list(aws[1].puts)
    published = publish.publish("recipe", revision, approval.id, actor_id="owner")
    assert published.visibility == "private"
    assert published.approved_by == published.published_by == "owner"
    assert published.graph_artifact == repository.get_revision_metadata("recipe", revision).graph
    assert before == aws[1].puts
    _, _, restarted = repos(aws)
    assert restarted.get_published("recipe", actor_id="owner") == published
    assert restarted.get_published("recipe", actor_id="owner", revision_id=revision) == published
    assert restarted.get_published_revision("recipe", actor_id="owner").graph == draft.current_revision.graph
    assert restarted.publish("recipe", revision, approval.id, actor_id="owner") == published
    assert restarted.list_authorized_recipes(actor_id="cook") == []
    with pytest.raises(PermissionError):
        restarted.get_published("recipe", actor_id="reviewer")


def test_pending_clarification_blocks_publication_until_approved_correction(aws):
    _, clarify, publish = repos(aws)
    draft, case = open_question(clarify)
    with pytest.raises(PublicationNotReady, match="successful validation"):
        publish.approve("recipe", draft.current_revision_id, actor_id="owner", title="Rice")
    approved(clarify, case)
    revised = clarify.apply_approved("recipe", case.revision_id, [case.id], actor_id="owner")
    with pytest.raises(PublicationNotReady, match="current"):
        publish.approve("recipe", case.revision_id, actor_id="owner", title="Rice")
    approval = publish.approve("recipe", revised.id, actor_id="owner", title="Rice")
    assert publish.publish("recipe", revised.id, approval.id, actor_id="owner").revision_id == revised.id


def test_forged_pass_and_wrong_graph_cannot_be_published(aws):
    repository, _, publish = repos(aws)
    from app.processing.clarification import InMemoryClarificationRepository
    local = ClarificationService(InMemoryClarificationRepository(), authorize=lambda *_: True, clock=lambda: NOW)
    draft = local.create_draft("recipe", extraction(needs_review=True), actor_id="owner")
    draft.cases = []
    draft.current_revision.validation.status = TacitVerifyStatus.PASSED
    draft.current_revision.validation.clarification_requests = []
    draft.current_revision.validation.issues = []
    repository.save(draft, expected_version=None)
    with pytest.raises(PublicationNotReady, match="does not match"):
        publish.approve("recipe", draft.current_revision_id, actor_id="owner", title="Rice")


def test_modified_graph_with_old_passing_validation_is_rejected(aws):
    repository, _, publish = repos(aws)
    from app.processing.clarification import InMemoryClarificationRepository
    local = ClarificationService(InMemoryClarificationRepository(), authorize=lambda *_: True, clock=lambda: NOW)
    draft = local.create_draft("recipe", extraction(), actor_id="owner")
    original_graph_id = draft.current_revision.graph.id
    draft.current_revision.graph.nodes[0].claim.source_text = "Change the recorded instruction"
    assert draft.current_revision.validation.graph_id == original_graph_id
    repository.save(draft, expected_version=None)
    with pytest.raises(PublicationNotReady, match="does not match"):
        publish.approve("recipe", draft.current_revision_id, actor_id="owner", title="Rice")


def test_published_receipt_survives_later_draft_metadata_changes(aws):
    repository, clarify, publish = repos(aws)
    draft = clarify.create_draft("recipe", extraction(), actor_id="owner")
    approval = publish.approve("recipe", draft.current_revision_id, actor_id="owner", title="Rice")
    receipt = publish.publish("recipe", draft.current_revision_id, approval.id, actor_id="owner")

    draft.version += 1
    repository.save(draft, expected_version=1)
    replacement = publish.approve("recipe", draft.current_revision_id, actor_id="owner", title="Changed title")
    with pytest.raises(PublicationNotReady, match="already published"):
        publish.publish("recipe", draft.current_revision_id, replacement.id, actor_id="owner")
    assert publish.get_published("recipe", actor_id="owner") == receipt
    assert publish.get_published("recipe", actor_id="owner", revision_id=draft.current_revision_id) == receipt
    assert publish.publish("recipe", draft.current_revision_id, approval.id, actor_id="owner") == receipt


def test_atomic_publication_does_not_advance_pointer_after_head_races(aws):
    repository, clarify, publish = repos(aws)
    draft = clarify.create_draft("recipe", extraction(), actor_id="owner")
    approval = publish.approve("recipe", draft.current_revision_id, actor_id="owner", title="Rice")

    def bump_head():
        fresh = repository.load("recipe")
        fresh.version += 1
        repository.save(fresh, expected_version=fresh.version - 1)

    aws[0].before_commit = bump_head
    with pytest.raises(PublicationNotReady, match="changed"):
        publish.publish("recipe", draft.current_revision_id, approval.id, actor_id="owner")
    assert publish.get_published("recipe", actor_id="owner") is None
    with pytest.raises(PublicationNotReady, match="stale"):
        publish.publish("recipe", draft.current_revision_id, approval.id, actor_id="owner")


def test_pipeline_extraction_clarification_revalidation_and_publication_with_fake_agent(aws):
    repository, clarify, publish = repos(aws)
    ref = extraction().evidence[0].model_copy(update={"excerpt": "Add some rice"})
    speech = SpeechEvent(id="speech", start_seconds=1, end_seconds=2, original_text=ref.excerpt, evidence=[ref])
    outcome = ProcessingOutcome(
        source_key=KEY,
        job=ProcessingJob(id="job", source_video_id="video", status="completed", stage="completed",
                          created_at=NOW, updated_at=NOW, progress_percent=100),
        stages=["preprocessing", "transcribing", "aligning", "completed"],
        transcription=TranscriptionResult(source_video_id="video", audio_sha256="example", language="en-IN",
                                          job_name="transcribe", audio_s3_key="audio/video/audio.wav",
                                          result_s3_key="transcriptions/example.json", cache_hit=False, speech_events=[speech]),
        alignment=AlignmentResult(source_video_id="video", aligned_events=[
            AlignedEvent(id="align", start_seconds=1, end_seconds=2, speech_event_ids=["speech"],
                         evidence=[ref], confidence=0.7),
        ]),
    )

    def fake_agent(message, *, limits):
        assert limits == {"turns": 1}
        return {"claims": [
            {"id": "rice", "kind": "ingredient", "basis": "stated", "source_text": "rice", "evidence_ids": [ref.id]},
            {"id": "qty", "kind": "quantity", "basis": "unresolved", "source_text": "some",
             "evidence_ids": [ref.id], "related_claim_ids": ["rice"]},
            {"id": "add", "kind": "action", "basis": "stated", "source_text": "Add some rice",
             "evidence_ids": [ref.id], "related_claim_ids": ["rice"]},
        ]}

    jobs = DynamoProcessingJobRepository(repository.owner)
    jobs.save_outcome(outcome)
    extracted = ExtractionService(agent_factory=lambda _: fake_agent).extract(jobs.get_outcome("job"))
    draft = clarify.create_draft("recipe", extracted, actor_id="owner")
    case, = draft.cases
    clarify.submit_answer("recipe", case.revision_id, case.id, actor_id="cook",
                          answer={"kind": "quantity", "text": "1 cup"}, reason="Confirmed by cook")
    approved(clarify, case)
    revised = clarify.apply_approved("recipe", case.revision_id, [case.id], actor_id="owner")
    approval = publish.approve("recipe", revised.id, actor_id="owner", title="Rice")
    publish.publish("recipe", revised.id, approval.id, actor_id="owner")
    _, _, restarted = repos(aws)
    final = restarted.get_published_revision("recipe", actor_id="owner")
    assert final.validation.status == "passed"
    assert final.extraction.aligned_events == extracted.aligned_events
    assert final.corrections[0].expert_id == "cook"
