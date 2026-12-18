# Durable persistence and private publication

## Configuration

Use the existing private S3 bucket and one DynamoDB table in the configured AWS region. Set the following in the app environment or ignored `.env` file.

```dotenv
AWS_REGION=ap-southeast-2
AWS_S3_BUCKET=<existing-private-bucket>
AWS_DYNAMODB_TABLE=<existing-table>
AWS_PROFILE=<optional-local-profile>
```

In the AWS console, verify that the selected table's partition key is `PK` (String) and its sort key is `SK` (String). No secondary indexes are required. Verify the bucket's Block Public Access settings. The runtime role needs `dynamodb:GetItem`, `dynamodb:Query`, `dynamodb:PutItem`, and `dynamodb:ConditionCheckItem` on the configured table, plus `s3:GetObject` and `s3:PutObject` on the app's artifact prefix, alongside existing media permissions. DynamoDB transactions use the permissions of the underlying item operations. S3 uses conditional creation for immutable artifacts. [DynamoDB IAM](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html) · [S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)

Andaaz Translator stores each personal utensil in its owner's partition under `UTENSIL#<uuid>`. Replacement checks the current version. Removal writes a minimal tombstone so a stale write cannot restore the mapping. Publication approval checks the referenced calibration versions atomically and embeds their confirmed capacities and provenance in the approval record. The published receipt carries the approved copies. Earlier receipt records can be read with an empty source mapping list. This uses the existing DynamoDB table, IAM operations, and transactional read and write capacity. [Translator API](API.md#andaaz-translator)

CookSync uses `COOKSYNC#<session-uuid>` in the cook's partition. The session stores its publication ID, revision, graph ID, target calibration, and ordered event log under a conditional write version. An identical request ID can recover after a lost response. Each log has a 320 KiB serialized size budget in the existing DynamoDB item, with 2 KiB reserved to close the session. CookSync reads the committed recipe graph and validation from their existing S3 artifacts and uses the stored publication receipt for source calibrations. [CookSync API](API.md#cooksync-manual-sessions)

FastAPI constructs `OwnerStorage` from trusted ownership context. The upload handler uses `register_source(source_video_id, original_key)` after checking the issued S3 key and conditionally copying it to a separate private original. The browser's POST cannot overwrite that registered object. The source binding remains fixed to the owner, bucket, and original key. The runtime role needs S3 read and write permission for the staging and original keys and bucket listing permission for S3 to distinguish missing keys from denied reads. Staged uploads may remain in the bucket after confirmation. The API does not delete them. [Upload and authentication contract](API.md)

## DynamoDB key layout

All `{id}` tokens in the key patterns below are SHA-256 hashes of the corresponding identifiers.

| PK | SK | Contents and access |
| --- | --- | --- |
| `SOURCE#{video}` | `OWNER` | Immutable owner, bucket, and original key. Strongly consistent point read. |
| `OWNER#{owner}` | `UPLOAD#{video}` | Issued staging and original keys, declared media type, size, and optional digest metadata. Owner point read. |
| `OWNER#{owner}` | `JOB#{job}` | Current job, stage history, write version, and optional evidence and extraction artifacts. Point read or owner prefix query. |
| `OWNER#{owner}` | `JOBHISTORY#{job}#{version:020d}` | Immutable job checkpoint and optional artifact reference. Point read by version. |
| `OWNER#{owner}` | `RECIPE#{draft}` | Current revision, write version, case lifecycle index, and clarification ledger reference. Point read or prefix `Query` to list recipes without S3 reads. |
| `OWNER#{owner}` | `REV#{draft}#{revision}` | Immutable revision metadata, graph and validation IDs, correction case IDs, and S3 references. Point read or prefix `Query` for draft history. |
| `OWNER#{owner}` | `APPROVAL#{draft}#{approval}` | Explicit approval bound to the draft version, graph digest, and validation digest. Point read. |
| `OWNER#{owner}` | `PUBLISHED#{draft}` | Current private publication metadata. Point read. |
| `OWNER#{owner}` | `PUBLICATION#{draft}#{revision}` | Immutable private publication receipt. Point read by published revision. |

The case index has request, submission, and review identity and lifecycle data. Full questions, audit timestamps, expert answers, and evidence references are in the private S3 ledger. Human claim changes live in the immutable revision body. The full legacy clarification repository API loads an aggregate to preserve history and replay semantics. Use the targeted current revision, graph, validation, job, and case methods when an aggregate is unnecessary. Pending and approved case queries use the index to avoid downloading a ledger with no matching cases. The draft head rejects lifecycle metadata above its bounded single-item budget.

## S3 artifact layout

Original videos and existing audio and frame evidence retain their existing keys. Persistent references can use same-bucket S3 URIs or source-scoped keys. Expiring links, local paths, other sources, and other buckets are rejected when storing evidence.

```text
artifacts/v1/{owner}/jobs/{job}/processing-outcome/{digest}.json
artifacts/v1/{owner}/jobs/{job}/extraction/{digest}.json
artifacts/v1/{owner}/drafts/{draft}/clarification/{digest}.json
artifacts/v1/{owner}/drafts/{draft}/revisions/{revision}/extraction/{digest}.json
artifacts/v1/{owner}/drafts/{draft}/revisions/{revision}/cookgraph/{digest}.json
artifacts/v1/{owner}/drafts/{draft}/revisions/{revision}/validation/{digest}.json
```

The processing outcome holds timestamped speech and visual results, RecipeAlign, retrieval history, and failure details. The job extraction checkpoint preserves partial claims and model failures. Extraction artifacts attached to draft revisions also preserve correction provenance. CookGraph and validation retain their typed JSON contracts. Existing video and frame objects are referenced through those contracts. Exact content retries reuse the same keys. Every artifact read checks its expected digest and size.

S3 writes complete before the DynamoDB transaction exposes a revision or checkpoint. The transaction compares the head version, preserves historical metadata, and advances the current pointer atomically. Exact retries recognize the committed fingerprint. If S3 staging succeeds and the metadata commit fails, the staged objects may remain unreferenced. This implementation has no automatic cleanup or deletion path. A lost response after commit can be retried against the stored metadata.

## Publication boundary

`RecipePublicationService.approve()` records an explicit authorization decision for the current persisted graph, validation digest, and draft version. `publish()` requires that approval and a separately authorized action. The service rebuilds the graph from the stored extraction and compares fresh TacitVerify output with the committed validation. Pending expert work, unresolved blocking issues, draft changes after approval, and missing correction approval provenance prevent publication.

A transaction verifies the current draft version and the approval and writes the publication receipt and latest published pointer together. Draft edits use a separate head. Publication records private cookbook metadata, the exact CookGraph reference, actor, and timestamp. Media access and public sharing are separate operations.

Run the local AWS fake tests from the repo root.

```powershell
python -m pytest backend/tests/test_aws_persistence.py -q
```

The expected result is 21 passing tests. No live AWS calls or resource provisioning ran in this task.
