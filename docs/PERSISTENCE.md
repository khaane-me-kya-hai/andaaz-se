# Durable processing and private recipe persistence

Prompt 15 adds owner-scoped DynamoDB repositories and private, content-addressed S3 artifacts. It provisions no AWS resources and adds no public HTTP routes. A caller must build `OwnerStorage` from an authenticated owner identity. The existing development upload routes are loopback-only and do not yet register ownership. A future authenticated upload handler must call `OwnerStorage.register_source()` after validating the issued original-video key.

## Configuration and region

Use the existing S3 bucket and one DynamoDB table in `ap-southeast-2`.

```dotenv
AWS_REGION=ap-southeast-2
AWS_S3_BUCKET=andaaz-se-hackathon-first-s3-bucket
AWS_DYNAMODB_TABLE=andaaz-se
AWS_PROFILE=andaaz-se
```

`AWS_DYNAMODB_TABLE` is configurable. `AWS_PROFILE` is optional and intended for local AWS CLI SSO. When it is unset, Boto3 uses the standard credential provider chain. Hosted jobs use temporary GitHub OIDC credentials. Neither DynamoDB nor S3 clients are created at module import. Tests inject fake SDK clients and use no AWS credentials.

## One-table key design

The table has only a partition key `PK` (String) and sort key `SK` (String). No secondary indexes, scans, extra tables, or resource provisioning are used. Owner partitions are `OWNER#{sha256(owner_id)}`.

| PK | SK | Stored information |
| --- | --- | --- |
| `SOURCE#{sha256(source_video_id)}` | `OWNER` | Immutable owner hash, source ID, configured bucket, and original video key. This global binding prevents another owner from registering the same source ID. |
| `OWNER#{owner_hash}` | `JOB#{sha256(job_id)}` | Bounded current processing status, stage, version, source ID, idempotency hash, timestamp, and S3 snapshot reference. Stage history and large contracts are kept in S3. |
| `OWNER#{owner_hash}` | `JOBHISTORY#{job_hash}#{version:020d}` | Immutable pointer to a processing checkpoint snapshot. |
| `OWNER#{owner_hash}` | `IDEMP#{sha256(idempotency_key)}` | Owner-scoped mapping from an idempotency key to the durable job ID. |
| `OWNER#{owner_hash}` | `RECIPE#{sha256(recipe_id)}` | Current recipe revision pointer, workflow and write versions, validation status, and current clarification-ledger reference. |
| `OWNER#{owner_hash}` | `REV#{recipe_hash}#{sha256(revision_id)}` | Immutable revision metadata and S3 artifact pointer with draft, graph, and validation digests. |
| `OWNER#{owner_hash}` | `CLARIFICATION#{recipe_hash}#{workflow_version:020d}` | Immutable pointer to a versioned question, answer, edit, and reviewer-decision ledger. |
| `OWNER#{owner_hash}` | `APPROVAL#{recipe_hash}#{sha256(approval_id)}` | Explicit owner approval tied to one immutable draft, graph, validation result, and revision. |
| `OWNER#{owner_hash}` | `PUBLICATION#{recipe_hash}#{sha256(revision_id)}` | Immutable private publication receipt for one revision. |
| `OWNER#{owner_hash}` | `PUBLISHED#{sha256(recipe_id)}` | Current private cookbook publication pointer. It can advance while older receipts remain readable. |

Point reads are strongly consistent. Owner listings use paginated `Query` calls restricted to the owner's partition and a sort-key prefix. The DynamoDB head never contains a transcript, frame, graph, or full clarification ledger. Processing/job and recipe writes use conditional transactions with version checks. S3 objects are written and verified before DynamoDB metadata can reference them.

## S3 object layout and integrity

Original videos keep the existing `videos/{video_id}/{upload_id}/original.ext` key. Existing transcription audio/results and evidence frame keys remain supported. New owner-scoped artifacts use:

```text
artifacts/v1/{owner_hash}/jobs/{job_hash}/snapshots/{sha256}.json
artifacts/v1/{owner_hash}/jobs/{job_hash}/files/{sha256}.{extension}
artifacts/v1/{owner_hash}/drafts/{recipe_hash}/clarification/{sha256}.json
artifacts/v1/{owner_hash}/drafts/{recipe_hash}/revisions/{revision_hash}/{sha256}.json
```

Processing snapshots contain `ProcessingRun`, `ProcessingArtifacts`, `ProcessingUsage`, job state, stage history, errors, visual observations, RecipeAlign/retrieval results, extraction, CookGraph, TacitVerify, and clarification results. Local audio and sampled-frame paths are replaced by permanent `s3://` references in the stored snapshot. File objects use content hashes and conditional create. When a resumed orchestration run needs local files, the repository verifies size and SHA-256, restores them into that run's temporary workspace, and rewrites its in-memory paths. Workspace copies are removed when processing ends. The original is referenced by its existing private object key and is never copied or deleted by persistence.

Clarification ledgers retain questions, original expert answers, edits, reviewer approvals/rejections, and human evidence provenance. Each `RecipeRevision` separately stores its draft, evidence, CookGraph, and TacitVerify result in an immutable, content-addressed S3 artifact. The current revision pointer changes only in a conditional DynamoDB transaction. Historical revisions remain readable. Publication receipts point to the selected immutable revision. They are private and do not grant Recipe Relay sharing consent.

Each S3 artifact reference carries the bucket, object key, byte count, and SHA-256. Reads verify the content before parsing Pydantic contracts. Immutable retries recognize the same bytes. A failed metadata transaction can leave an unreferenced content-addressed object. The implementation does not delete those staged objects or user originals. Missing/corrupted committed artifacts raise a persistence error and never become empty/mock results.

## Public Python interfaces

```python
DynamoTable(*, client=None, config=None, table_name=None)
get_dynamo_table() -> DynamoTable
OwnerStorage(owner_id: str, *, table: DynamoTable, s3: S3Storage)
OwnerStorage.register_source(source_video_id: str, original_key: str) -> None
OwnerStorage.original_key(source_video_id: str) -> str
DynamoProcessingRepository(owner: OwnerStorage)
DynamoProcessingRepository.create(run: ProcessingRun) -> tuple[ProcessingRun, bool]
DynamoProcessingRepository.get(job_id: str, *, owner_id: str | None = None) -> ProcessingRun | None
DynamoProcessingRepository.get_by_idempotency_key(key: str, *, owner_id: str | None = None) -> ProcessingRun | None
DynamoProcessingRepository.save(run: ProcessingRun, *, expected_updated_at=None) -> ProcessingRun
DynamoProcessingRepository.restore_for_workspace(run, workspace, *, original_video_path) -> ProcessingRun
DynamoProcessingRepository.list_jobs(*, owner_id=None, limit=50, after=None) -> ProcessingCheckpointPage
DynamoRecipeRepository(owner: OwnerStorage)
DynamoRecipeRepository.save(session: ClarificationSession, *, expected_workflow_version=None) -> ClarificationSession
DynamoRecipeRepository.get(recipe_id: str) -> ClarificationSession | None
DynamoRecipeRepository.get_revision(recipe_id: str, revision_id: str) -> RecipeRevision | None
DynamoRecipeRepository.list_revisions(recipe_id: str, *, limit=100) -> list[RecipeRevision]
DynamoRecipeRepository.list_recipes(*, limit=50, after=None) -> RecipeHeadPage
RecipePublicationService(recipes: DynamoRecipeRepository, *, clock=...)
RecipePublicationService.approve(recipe_id, revision_id, *, owner_id, actor_id) -> RecipePublicationApproval
RecipePublicationService.publish(recipe_id, revision_id, approval_id, *, owner_id, actor_id, title) -> PublishedRecipe
RecipePublicationService.get_published(recipe_id, *, owner_id, revision_id=None) -> PublishedRecipe | None
```

The durable processing repository is bound to one `OwnerStorage` capability. A repository per authenticated owner is required. Passing an explicit different `owner_id` is rejected. The orchestration service still enforces ownership, while the durable repository independently scopes its table partition, source binding, idempotency mapping, S3 prefix, and artifact reads. These internal checks are not a replacement for API authentication. No route exposes this data yet.

`create()` is idempotent across repository instances. `save()` uses a repository write version and conditional transaction. If a caller has stale state, it receives `PersistenceConflict` and must reload rather than overwrite a newer checkpoint. DynamoDB lost responses are checked against committed owner-scoped metadata. The S3-before-DynamoDB order can create harmless orphaned content-addressed objects on failure. No automatic cleanup job has been added.

`DynamoRecipeRepository.save()` persists each answer, edit, review, and newly applied recipe revision as its own checkpoint. Updates require the expected clarification workflow version and an unchanged current revision. Prior draft/graph/validation snapshots remain immutable. `RecipePublicationService.approve()` requires current deterministic validation to be `validated` and rechecks the graph and validation. `publish()` is a separate owner-authorized operation bound to the same draft, graph, validation, and revision digests. Essential unresolved issues block both actions. Published visibility is always `private`; sharing remains a separate future consent workflow.

## AWS Console setup

This setup uses existing AWS services and creates no resources automatically.

1. In the AWS Console choose **Asia Pacific (Sydney), `ap-southeast-2`**.
2. Open **DynamoDB → Tables** and inspect the existing `andaaz-se` table. It must have partition key `PK` with type **String** and sort key `SK` with type **String**. No indexes are needed. If the table is absent, ask the account administrator to create exactly this one approved table. The implementation does not create it.
3. Open the S3 bucket `andaaz-se-hackathon-first-s3-bucket`. Keep **Block all public access** enabled. Existing bucket configuration should retain private object ownership and encryption.
4. For local SSO configuration, set `AWS_DYNAMODB_TABLE=andaaz-se` and `AWS_PROFILE=andaaz-se` in the ignored root `.env`. Never place access keys in project files.
5. From PowerShell, verify the table and bucket with the authorized SSO profile:

```powershell
aws sso login --profile andaaz-se
aws dynamodb describe-table --table-name andaaz-se --region ap-southeast-2 --profile andaaz-se
aws s3api head-bucket --bucket andaaz-se-hackathon-first-s3-bucket --region ap-southeast-2 --profile andaaz-se
```

The table response should show `PK` and `SK` string key attributes and `ACTIVE` status. Successful `head-bucket` returns no response text and exit code 0. These commands are optional operator checks and were not run by the automated tests.

### Application IAM policy

Ask the AWS administrator to add only required actions to the existing application role or SSO permission set. Replace account and bucket values as appropriate. Do not attach administrator access.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:TransactWriteItems"],
      "Resource": "arn:aws:dynamodb:ap-southeast-2:ACCOUNT_ID:table/andaaz-se"
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": [
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/artifacts/v1/*",
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/videos/*",
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/audio/*",
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/evidence/*",
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/intermediate/*",
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/transcriptions/*",
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/recipes/*"
      ]
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket"
    }
  ]
}
```

`HeadObject` is authorized with `s3:GetObject`. `s3:ListBucket` lets S3 distinguish a missing key from denied access. DynamoDB updates use `TransactWriteItems`, including conditional `Put`, `Delete`, and `ConditionCheck` items. The main application does not need `DeleteObject` for these persistence flows. If a customer-managed KMS key or organization permission boundary is used, the administrator must configure the matching encryption grants and policy.

## Optional manual GitHub OIDC storage smoke test

`.github/workflows/aws-persistence-smoke.yml` is manual only and was not executed for this implementation. It rejects any repository other than `khaane-me-kya-hai/andaaz-se`, any ref other than `vineet`, and any run without the explicit storage-approval checkbox. It uses short-lived OIDC credentials and makes no Transcribe or Bedrock call. The script performs at most one S3 put/get/delete and one DynamoDB put/get/delete for unique sentinels, then removes both. A runner interruption can leave the run-scoped sentinel for manual cleanup.

Create an IAM role only if this optional test is approved. Configure GitHub Actions variable `AWS_PERSISTENCE_SMOKE_ROLE_ARN` with its role ARN and `AWS_S3_BUCKET` with the existing bucket name. Optional variables `AWS_REGION` and `AWS_DYNAMODB_TABLE` default to `ap-southeast-2` and `andaaz-se`. Do not store credentials in GitHub secrets.

The role's trust relationship must require the repository and branch subject below. The workflow itself repeats these checks before requesting OIDC credentials.

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"Federated": "arn:aws:iam::ACCOUNT_ID:oidc-provider/token.actions.githubusercontent.com"},
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {"StringEquals": {
      "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
      "token.actions.githubusercontent.com:sub": "repo:khaane-me-kya-hai/andaaz-se:ref:refs/heads/vineet"
    }}
  }]
}
```

Use a separate least-privilege smoke policy. The smoke test's temporary objects use only `artifacts/smoke/*` and the `SMOKE#*` partition key. Its three DynamoDB operations are covered by item actions on the existing table.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:DeleteItem"],
     "Resource": "arn:aws:dynamodb:ap-southeast-2:ACCOUNT_ID:table/andaaz-se"},
    {"Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
     "Resource": "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/artifacts/smoke/*"}
  ]
}
```

Only an operator should select **Actions → Optional AWS persistence smoke → Run workflow**, select `vineet`, and check the storage approval box. This action can incur small request and temporary storage charges. No such workflow execution is part of routine CI or this task.

## Failure handling and operational limits

- S3 artifacts are checksum- and size-verified. A corrupted artifact fails closed.
- S3 upload failure prevents the DynamoDB pointer from committing. A later retry may reuse exact immutable content.
- DynamoDB conditional failure is reported as `PersistenceConflict`. Reload before retrying a stale checkpoint.
- A lost transaction response is resolved by strongly consistent reads of the owner's idempotency/head record.
- An S3 object staged before a failed transaction may be unreferenced. There is no cleanup/garbage-collection worker.
- Original recordings are never overwritten or deleted by this persistence layer.
- No public recipe/media/authentication API has been added. Current upload URLs are not a user identity binding, so they cannot by themselves authorize durable processing.
- Bedrock live access remains blocked by `ValidationException: Operation not allowed`. Persistence tests and this smoke test do not invoke models. Live AWS access was not tested.

Run the local fake-client persistence tests with:

```powershell
python -m pytest backend/tests/test_aws_persistence.py -q
```

The complete backend suite remains `python -m pytest backend/tests -q`. No live AWS resource or credential is required for either command.
