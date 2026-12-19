# AWS setup

See [durable persistence and private publication](PERSISTENCE.md) for the configured DynamoDB table, private artifact layout, and repository permissions.

AWS calls are optional for local tests. This repository does not create buckets, IAM policies, roles, budgets, or other AWS resources. The commands below never ask for AWS access keys. Configure IAM Identity Center (SSO) access with an administrator if the `andaaz-se` profile is not already available.

## 1. Check the existing S3 bucket

1. Sign in to the AWS Console with the project account and set the console region to **Asia Pacific (Sydney) `ap-southeast-2`**.
2. Open **S3 → Buckets** and locate `andaaz-se-hackathon-first-s3-bucket`.
3. Open **Properties** and confirm the region is Sydney, **Block all public access** is enabled, and Object Ownership is **Bucket owner enforced**.
4. In **Permissions**, keep public access blocked. For browser-based frontend uploads, configure CORS for the actual development/deployment origins. Example development CORS JSON:

```json
[
  {
    "AllowedOrigins": ["http://localhost:3000"],
    "AllowedMethods": ["POST", "GET", "HEAD"],
    "AllowedHeaders": ["*"],
    "ExposeHeaders": ["ETag", "Accept-Ranges", "Content-Range", "Content-Length"],
    "MaxAgeSeconds": 3000
  }
]
```

5. Do not make the bucket public. The authenticated API returns short-lived signed requests and Transcribe output is stored under `transcriptions/`. Allow only the actual app origin and the methods/headers the browser uses. CORS does not grant object access. Keep bucket policy, ownership checks, and private object ACL/ownership settings enabled.

## 2. IAM permissions

Ask the account administrator to assign the following least-privilege permissions to the SSO permission set/role used by this application. Replace `ACCOUNT_ID` where shown. Do not attach `AdministratorAccess`. Transcribe documents that caller and service-role S3 access is required for batch jobs. If the account uses a customer-managed KMS key, additional key permissions and key policy are required. [AWS Transcribe IAM policy guidance](https://docs.aws.amazon.com/transcribe/latest/dg/security_iam_id-based-policy-examples.html).

In the AWS Console, open **IAM Identity Center → Permission sets**, select the permission set assigned to the project account, and add the administrator-approved inline policy below. Save changes and provision/update the permission set for the account if the console requests it. If using an IAM runtime role instead, open **IAM → Roles → [application role] → Add permissions → Create inline policy → JSON**, paste the policy, review, and save it. Use the account's existing identity setup and organization policies. Do not create an IAM user or access keys for local development.

Application identity policy for S3 objects and Transcribe batch APIs:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:PutObject", "s3:GetObject"],
      "Resource": [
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
      "Action": ["s3:ListBucket"],
      "Resource": "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket"
    },
    {
      "Effect": "Allow",
      "Action": ["transcribe:StartTranscriptionJob", "transcribe:GetTranscriptionJob"],
      "Resource": "arn:aws:transcribe:ap-southeast-2:ACCOUNT_ID:transcription-job/andaaz-se-*"
    }
  ]
}
```

The job request does not enable deferred execution, so it does not pass `JobExecutionSettings.DataAccessRoleArn`. The calling identity must have the S3 input/output permissions and the bucket policy must permit the job to use the selected output location. If your account's bucket policy or cross-account setup requires a Transcribe service role, have the administrator configure that role and bucket policy. Do not add deferred execution until a role ARN is configured. The application uses `HeadObject` for existence checks, so its bucket-level `s3:ListBucket` permission is included below. [Transcribe job output permissions](https://docs.aws.amazon.com/transcribe/latest/APIReference/API_StartTranscriptionJob.html).

The application uses `HeadObject` to determine whether deterministic cache objects already exist. S3 returns an unambiguous missing-object response to identities with `s3:ListBucket`; without it, a missing object can appear as `403` and prevent first-time uploads/cache misses. The bucket-level statement above grants this check. The optional `head-bucket` diagnostic command also uses `s3:ListBucket`.

## 3. Configure AWS CLI v2 on Windows

Install AWS CLI v2 from the official AWS installer if `aws --version` is not recognized. Use the organization’s IAM Identity Center start URL and SSO region. From PowerShell:

```powershell
aws configure sso --profile andaaz-se
aws sso login --profile andaaz-se
aws sts get-caller-identity --profile andaaz-se
```

`aws configure sso` prompts for the organization’s SSO start URL, SSO region, account, and role. Those values must come from the AWS administrator. No access keys are needed. Expected `get-caller-identity` output is JSON with the intended account and an assumed-role ARN. AWS CLI stores the profile in `%USERPROFILE%\.aws\config` and an SSO token in its local cache.

The repository root `.env` selects `AWS_PROFILE=andaaz-se`; `.env.example` contains only non-secret settings. Confirm that `.env` remains ignored:

```powershell
git check-ignore .env
```

Expected output is `.env`. Never paste credential values into `.env`.

## 4. Test S3 connectivity

```powershell
aws s3api head-bucket --bucket andaaz-se-hackathon-first-s3-bucket --region ap-southeast-2 --profile andaaz-se
```

Success returns no response text and exit code 0. `403` indicates missing bucket access or a bucket/identity policy restriction. `404` or `NoSuchBucket` indicates a wrong bucket or region/account. `ExpiredToken` means run `aws sso login --profile andaaz-se` again.

## 5. Upload a single file manually or through the application

### Manual operator upload

This is a direct, non-presigned upload by the configured CLI identity. It does not use the application's upload size policy. Choose one permitted file, check its size and permission/license, and use a unique key:

```powershell
$VideoPath = "C:\data\TacitBench\dish.mp4"
$Video = Get-Item -LiteralPath $VideoPath
$ObjectKey = "videos/manual/$($Video.Name)"
aws s3 cp $Video.FullName "s3://andaaz-se-hackathon-first-s3-bucket/$ObjectKey" --region ap-southeast-2 --profile andaaz-se
aws s3api head-object --bucket andaaz-se-hackathon-first-s3-bucket --key $ObjectKey --region ap-southeast-2 --profile andaaz-se
```

Expected `aws s3 cp` output ends in `upload: ... to s3://...`. `head-object` prints JSON with content length/type and metadata. Keep the object private. Before any processing, download the object and use FFprobe/media preprocessing to validate actual content. Do not use a recursive `aws s3 cp` for the dataset.

### Authenticated application uploads

Private upload, confirmation, job, recipe, and media playback endpoints are implemented with bearer authentication and owner checks. See [API.md](API.md) for the complete request flow. For local development, run `uvicorn app.main:app --app-dir backend --reload`, configure an `API_TOKEN_HASHES` entry and matching server-side token privately, and use the frontend's signed-in upload flow. A successful upload obtains a size-limited presigned POST, sends the object directly to private S3, then confirms it through FastAPI. The backend verifies and seals the object to the authenticated owner before creating the processing job. Do not upload directly to a guessed original key or treat an S3 object key as proof of ownership. For production, terminate TLS, keep bearer tokens in a secret manager, restrict app origins, and configure the corresponding bucket CORS origin. Local dev CORS is not a production allowlist.

## 6. Amazon Transcribe configuration

The integration uses batch transcription from S3. The selected region is `ap-southeast-2`. Indian English (`en-IN`) and Hindi (`hi-IN`) are supported batch languages. Automatic identification is configured with these two language choices. Verify AWS feature/region availability before use. [Regions](https://docs.aws.amazon.com/transcribe/latest/dg/), [supported languages](https://docs.aws.amazon.com/transcribe/latest/dg/supported-languages.html), [batch language identification](https://docs.aws.amazon.com/transcribe/latest/dg/lang-id-batch.html).

In the AWS Console, open **Amazon Transcribe → Transcription jobs → Create job** to inspect the workflow without submitting it. Batch jobs read media from S3 and can place output in a selected bucket. The application instead submits jobs programmatically, polls until terminal status or timeout, and uses deterministic job names and result keys to avoid repeat paid work. [Console walkthrough](https://docs.aws.amazon.com/transcribe/latest/dg/getting-started-console.html).

Root `.env` configuration defaults:

```text
AWS_REGION=ap-southeast-2
AWS_PROFILE=andaaz-se
AWS_S3_BUCKET=andaaz-se-hackathon-first-s3-bucket
AWS_TRANSCRIBE_POLL_INTERVAL_SECONDS=5
AWS_TRANSCRIBE_TIMEOUT_SECONDS=900
AWS_TRANSCRIBE_MAX_AUDIO_DURATION_SECONDS=300
```

The `transcribe_video()` entry point locally extracts a synchronized WAV through FFmpeg, uploads the audio, and then uses Transcribe. The optional hosted workflow below accepts only an existing `videos/` key, validates both video and audio duration at no more than 60 seconds before Transcribe, and reuses deterministic audio/result keys and job names. A repeated identical job is looked up and reused. Live jobs incur charges and have not been executed as part of repository tests.

### Bounded GitHub Actions Transcribe check

This manual action does not create buckets or tables and is not part of CI. An AWS administrator can prepare it in the console:

1. In **IAM → Identity providers**, confirm `token.actions.githubusercontent.com` exists with audience `sts.amazonaws.com`. If it already exists for the persistence smoke workflow, reuse it.
2. Open **IAM → Roles → Create role → Web identity**, select the GitHub provider and `sts.amazonaws.com`, then create a role such as `AndaazSeTranscribeSmoke`.
3. Edit its trust relationship to allow only this repository's `vineet` branch. Replace the AWS account ID and check the repository's configured GitHub OIDC subject format before saving.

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

4. Attach a narrowly scoped permissions policy for the existing bucket. Replace the account ID; review object prefix permissions and Transcribe's supported resource scoping for the account.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/videos/*"},
    {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject"], "Resource": [
      "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/audio/*",
      "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/transcriptions/*"
    ]},
    {"Effect": "Allow", "Action": ["transcribe:StartTranscriptionJob", "transcribe:GetTranscriptionJob"], "Resource": "arn:aws:transcribe:ap-southeast-2:ACCOUNT_ID:transcription-job/andaaz-se-*"}
  ]
}
```

The Transcribe service must also be able to read the uploaded WAV and write the requested output object. Confirm the account's existing Transcribe service-linked role and bucket/KMS policy before testing. Do not add a broad permission or auto-create resources to work around a missing role. This workflow does not need DynamoDB or IAM administration.

5. In GitHub **Settings → Secrets and variables → Actions → Variables**, set `AWS_TRANSCRIBE_SMOKE_ROLE_ARN`, `AWS_REGION=ap-southeast-2`, and the existing `AWS_S3_BUCKET`. The role uses short-lived GitHub OIDC credentials, not access keys. Restrict Actions access to trusted maintainers.

To run, open **Actions → Bounded Amazon Transcribe smoke test → Run workflow**, select `vineet`, enter the exact existing private `videos/.../original.mp4` key and a unique opaque smoke ID, and check the approval only after verifying the owner consents to processing and reviewing the current AWS cost. The workflow downloads one object to an ephemeral GitHub runner, uses FFmpeg, rejects video or audio over 60 seconds, uploads only the extracted WAV, and starts/reuses one deterministic Transcribe job. The transcript report remains on the runner and is deleted without being logged or uploaded as an artifact. Expect a short status summary only. A duration, authorization, region, or quota error is reported by category. The workflow has not been triggered. The app's actual account access, IAM role, existing input, and billing are unverified.

## 7. TacitBench data handling

Keep the existing `TacitBench` directory in place. The repository accepts any local path. Add one manifest row to `datasets/tacitbench-manifest.csv` per approved video. `filename` may be a path relative to the dataset folder; `duration` is seconds. Record permission/license and intended use before a real AWS upload. The helper never uploads a folder automatically. Dataset file examples:

```text
TacitBench/                   existing local raw videos (ignored by Git)
datasets/tacitbench-manifest.csv  tracked header-only metadata template
.cache/smoke-media/           generated local WAV/cache (ignored)
.cache/transcription-smoke-report.json local run report (ignored)
```

## Expected errors

- `AWS credentials were not found` or `ProfileNotFound`: run `aws configure sso --profile andaaz-se`, then `aws sso login --profile andaaz-se`.
- S3 `AccessDenied`: ask the administrator to check `s3:GetObject`/`s3:PutObject`, bucket policy, and any encryption key policy.
- Transcribe `AccessDeniedException`: check `transcribe:StartTranscriptionJob`, `transcribe:GetTranscriptionJob`, the caller's S3 permissions, and bucket policy. For cross-account access, confirm the configured Transcribe role trust and its S3 permissions.
- `ConflictException`: the deterministic job already exists. The integration looks it up and reuses it.
- `LimitExceededException` or throttling: account concurrency/rate quotas are reached. The client retries transient throttles and reports persistent errors; avoid resubmission loops.
- `TranscriptionTimeoutError`: bounded polling expired. Inspect Transcribe job status in the selected region before a manual retry.
- Unsupported media/codec errors: use the existing FFmpeg path to produce the expected 16 kHz mono, 16-bit PCM WAV.
- Media endpoint `401`/`403`/`404`: check that a configured bearer token matches its server-side hash and that the caller owns or has an explicit grant for that resource. Private resources may intentionally appear as `404`.
- Media endpoint `429`/`503`: respect `Retry-After`, inspect worker capacity, and avoid duplicate upload/job starts. Confirming the same upload is idempotent; a job must be explicitly retryable before retrying.

## 5. Amazon Bedrock vision and GitHub OIDC smoke role

Normal tests mock AWS. The vision service defaults to Amazon Nova Lite (`amazon.nova-lite-v1:0`) in `ap-southeast-2` and calls the Bedrock Runtime Converse API. No model call is made just by importing the module. Check the current [Nova Lite model card and regional support](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-lite.html). In the AWS Console, switch to **Asia Pacific (Sydney) ap-southeast-2**, open **Amazon Bedrock → Model access** (or the current model access page), locate **Amazon Nova Lite**, and confirm the account is allowed to invoke it. Model availability and account approval can differ by region.

### Create the GitHub OIDC provider and role

1. In the AWS Console, open **IAM → Identity providers**. If `token.actions.githubusercontent.com` is absent, add an OpenID Connect provider with provider URL `https://token.actions.githubusercontent.com` and audience `sts.amazonaws.com`.
2. Open **IAM → Roles → Create role → Web identity**. Choose the GitHub provider and audience. Give the role a clear name such as `AndaazSeBedrockVisionSmoke`.
3. Before saving, edit the trust policy so only this repository's `vineet` branch can assume it. Replace `ACCOUNT_ID` with the account number. The common GitHub subject format is shown below. Verify the subject format used by this repository because GitHub can use immutable owner/repository IDs for newer repositories or opt-in configurations. GitHub recommends an exact `sub` condition rather than a wildcard. [GitHub OIDC for AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws).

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

4. Attach this least-privilege permissions policy to that role. It can read an existing original video and invoke only the configured Nova Lite foundation model. The live smoke does not upload media or persist results.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "s3:GetObject",
      "Resource": "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/videos/*"
    },
    {
      "Effect": "Allow",
      "Action": "bedrock:InvokeModel",
      "Resource": "arn:aws:bedrock:ap-southeast-2::foundation-model/amazon.nova-lite-v1:0"
    }
  ]
}
```

The implementation calls Converse, which IAM authorizes through `bedrock:InvokeModel`. Do not add S3 write permissions for the smoke role. `HeadObject` is authorized by `s3:GetObject`, it is not a separate IAM action. Keep public access blocked and do not add ACL grants.

5. In GitHub, open **Settings → Secrets and variables → Actions → Variables** for this repository. Add `AWS_BEDROCK_SMOKE_ROLE_ARN` with the role ARN. Optional variables `AWS_REGION` and `AWS_S3_BUCKET` can override the documented defaults. Do not store access keys. The workflow requests a short-lived OIDC token only when manually dispatched from `vineet` with the paid-inference approval checkbox selected. The IAM trust condition independently limits the branch.
6. Only after explicitly deciding to incur the inference cost, open **Actions → Bedrock vision smoke test → Run workflow**, select branch `vineet`, enter an existing key under `videos/`, confirm the paid inference checkbox, and start the run. The script checks the S3 object size against `AWS_S3_MAX_VIDEO_UPLOAD_BYTES` (100 MiB by default), downloads only that object, samples at most five selected frames, performs bounded inference and saves a short-lived report artifact. Do not run it as part of routine CI. This task does not execute the workflow.

If the account uses a permissions boundary, organization policy, or KMS encryption, the administrator must also allow the corresponding `sts:AssumeRoleWithWebIdentity`, S3 decrypt/read, and Bedrock invoke operations through those controls. Never broaden this smoke role to `AdministratorAccess`.
For a separate runtime that explicitly opts into `persist_evidence=True`, add only the following object and cache-miss permissions. Do not attach them to the five-frame smoke role unless evidence uploads are separately approved.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject"],
      "Resource": [
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/evidence/*",
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/intermediate/*"
      ]
    },
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket",
      "Condition": {"StringLike": {"s3:prefix": ["evidence/*", "intermediate/*"]}}
    }
  ]
}
```

## 6. DynamoDB persistence table

Prompt 15 uses one existing table named `andaaz-se` in `ap-southeast-2`. No table is created by the application or tests. An AWS administrator should check or create it manually:

1. Sign in to the AWS Console with the authorized project account and choose **Asia Pacific (Sydney), ap-southeast-2**.
2. Open **DynamoDB → Tables** and search for `andaaz-se`.
3. If it already exists, select it and verify that its partition key is `PK` with type **String** and sort key is `SK` with type **String**. The implementation does not require secondary indexes.
4. If an administrator determines that the table is absent and approves its creation, choose **Create table**, enter `andaaz-se`, set partition key `PK` to **String**, add sort key `SK` as **String**, and choose **On-demand** capacity for this low-idle-use project. Leave indexes disabled. Review the estimate and account policy before submitting. This repository task did not create the table.
5. Wait until the table status is **Active**. Do not add TTL, global indexes, streams, backups, or other resources for this implementation.
6. In the IAM Identity Center permission set or existing runtime role for the application, add the narrowly scoped actions `dynamodb:GetItem`, `dynamodb:Query`, and `dynamodb:TransactWriteItems` for this table. Transaction items include conditional puts and checks. Do not grant `Scan` or table administration.
7. Add the S3 `GetObject`/`PutObject` and bucket `ListBucket` permissions for the private `artifacts/v1/` prefix, plus the application's existing original/audio/evidence/transcription prefixes. The full example and optional smoke-only policy are in [Persistence](PERSISTENCE.md#application-iam-policy).
8. In the ignored root `.env`, set `AWS_DYNAMODB_TABLE=andaaz-se`. Keep `AWS_REGION=ap-southeast-2` and use the already configured `AWS_PROFILE=andaaz-se` for local SSO if needed. Do not paste access keys into `.env`.

From PowerShell, refresh the short-lived SSO session and inspect the table:

```powershell
aws sso login --profile andaaz-se
aws dynamodb describe-table --table-name andaaz-se --region ap-southeast-2 --profile andaaz-se
```

Expected output includes `TableStatus` set to `ACTIVE` and string key definitions for `PK` and `SK`. `ResourceNotFoundException` means the table is absent or the selected account/region is wrong. `AccessDeniedException` means the permission set lacks `dynamodb:DescribeTable` for this optional diagnostic or the table permissions. The runtime repository itself does not require `DescribeTable`.

The authenticated workflow persists large processing snapshots, frames, audio artifacts, and recipe revisions in private S3 before updating bounded DynamoDB metadata. It verifies source ownership and registers the sealed original before processing. Check [Persistence](PERSISTENCE.md) for current keys, conditional writes, checksum checks, recovery, and owner isolation.

### Optional storage-only GitHub OIDC smoke test

The manual `.github/workflows/aws-persistence-smoke.yml` workflow was added but has not been executed. It requires the operator's approval checkbox, repository `khaane-me-kya-hai/andaaz-se`, and branch `vineet` before requesting OIDC credentials. Configure the exact-branch trust policy and scoped role in [Persistence](PERSISTENCE.md#optional-manual-github-oidc-storage-smoke-test), then add the role ARN as the GitHub Actions variable `AWS_PERSISTENCE_SMOKE_ROLE_ARN`. No long-lived credential is used. The smoke makes one small S3 round trip and one DynamoDB item round trip, with bounded cleanup calls. It makes no Bedrock or Transcribe request. It can incur small request charges and was deliberately not triggered for this task.
## Independent Bedrock region, profile, and cross-account role

Vision configuration is separate from the S3/Transcribe identity settings:

```dotenv
AWS_REGION=ap-southeast-2
AWS_PROFILE=andaaz-se
AWS_BEDROCK_REGION=ap-southeast-2
AWS_BEDROCK_MODEL_ID=amazon.nova-lite-v1:0
AWS_BEDROCK_PROFILE=andaaz-se
AWS_BEDROCK_ROLE_ARN=
AWS_BEDROCK_ROLE_EXTERNAL_ID=
AWS_BEDROCK_ROLE_SESSION_NAME=AndaazSeBedrockVision
```

`AWS_BEDROCK_PROFILE` selects a Boto3 source profile only for Bedrock. Leave it blank in hosted environments that supply an IAM role through the standard credential provider chain. If `AWS_BEDROCK_ROLE_ARN` is set, the application uses the Bedrock profile or standard provider chain to call STS `AssumeRole`, then uses only the temporary returned credentials for the Bedrock Runtime client. The optional external ID must match the target role trust policy. Temporary values are memory-only and never logged or saved. Do not configure access keys.

### Same-account setup

For a role in the same AWS account, use **IAM → Roles → [the application role] → Add permissions** and attach the least-privilege `bedrock:InvokeModel` policy shown in section 5. Set `AWS_BEDROCK_ROLE_ARN` to that role ARN if the caller should assume it. Otherwise leave the field blank and grant the Bedrock permission to the source identity. Select a supported model in the configured `AWS_BEDROCK_REGION` and keep the exact `AWS_BEDROCK_MODEL_ID` unchanged unless an operator deliberately changes configuration.

### Cross-account role setup in the AWS Console

1. In the target AWS account, open **IAM → Roles → Create role → Custom trust policy**. Trust only the specific source account role that your local profile or GitHub OIDC workflow assumes. Replace the placeholders below. If you set `AWS_BEDROCK_ROLE_EXTERNAL_ID`, add the matching external ID condition and substitute the configured value. If it is unset, omit the `Condition` block. The source principal is an IAM role, never a user access key.

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"AWS": "arn:aws:iam::SOURCE_ACCOUNT_ID:role/SOURCE_ROLE_NAME"},
    "Action": "sts:AssumeRole",
    "Condition": {"StringEquals": {"sts:ExternalId": "REPLACE_WITH_CONFIGURED_EXTERNAL_ID"}}
  }]
}
```

2. Attach the target role's permissions policy for `bedrock:InvokeModel` on the selected model ARN in `AWS_BEDROCK_REGION`. For the default model and region, use the Nova Lite resource policy in section 5. Do not grant S3 access to this target role unless it is separately needed.
3. In the source account, attach `sts:AssumeRole` for only the target role ARN to the source role used by `AWS_BEDROCK_PROFILE` or GitHub Actions. If the target account also requires an external ID, configure the same value in `AWS_BEDROCK_ROLE_EXTERNAL_ID`. Preserve the GitHub source role's branch-scoped OIDC trust from section 5.
4. Set `AWS_BEDROCK_ROLE_ARN` and, if configured, `AWS_BEDROCK_ROLE_EXTERNAL_ID`. Set `AWS_BEDROCK_PROFILE` for local use. In GitHub, set repository variable `AWS_BEDROCK_ROLE_ARN` and optional secret `AWS_BEDROCK_ROLE_EXTERNAL_ID`. The existing `AWS_BEDROCK_SMOKE_ROLE_ARN` variable remains the GitHub OIDC source role. That source role needs S3 `GetObject` on `videos/*` and `sts:AssumeRole` on the target role. The target role needs only Bedrock invocation.
5. To verify the credential chain without invoking a model, inspect the IAM role trust/permission policies in the Console. Automated tests mock both STS and Converse. There is deliberately no Bedrock connectivity probe because it would send a model request.

### Current live access blocker

The operator reported this live response from Amazon Bedrock:

```text
ValidationException: Operation not allowed
```

This remains an AWS-side access blocker. The code provides `VisionAccessBlockedError` for that exact response, explains the checks to make, and does not retry the validation error or switch models. Check the chosen model's account access, model and region compatibility, organization-level service controls, and any source/target role trust and `bedrock:InvokeModel` policy. The blocker has not been diagnosed with live requests during this task. Mocked tests do not verify the AWS account, model access, role trust, or billing behavior. Do not run the paid smoke workflow until the access issue is resolved and a separate live run is explicitly approved.

## Strands extraction configuration

The draft extraction agent uses the same independently configured Bedrock identity and model as vision. No new bucket, table, access key, or AWS resource is required. In the AWS Console, use the Bedrock region and model access checks above, then verify that the chosen source role or approved cross-account target role has `bedrock:InvokeModel` for the configured Nova Lite model ARN. If using a cross-account role, follow the trust policy and `sts:AssumeRole` steps above. Keep `AWS_BEDROCK_MODEL_ID=amazon.nova-lite-v1:0` unless an operator explicitly selects another supported model; the code does not switch automatically. Locally, `AWS_BEDROCK_PROFILE` selects only Bedrock identity; in hosted CI leave it blank and use the provider chain. For a read-only local configuration check in PowerShell, run `Get-Content .env.example | Select-String 'AWS_BEDROCK_'`; expect the region, model, optional profile and role fields. This reads example values only and makes no AWS request. Automated extraction tests use a fake Bedrock client through the actual Strands SDK. No live Strands/Bedrock extraction job has been run, and `ValidationException: Operation not allowed` remains unresolved.
