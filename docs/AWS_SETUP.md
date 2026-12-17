# AWS setup guide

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
    "AllowedMethods": ["POST", "GET"],
    "AllowedHeaders": ["*"],
    "ExposeHeaders": ["ETag"],
    "MaxAgeSeconds": 3000
  }
]
```

5. Do not make the bucket public. The API returns short-lived signed requests and the Transcribe output is stored under `transcriptions/`.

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
        "arn:aws:s3:::andaaz-se-hackathon-first-s3-bucket/transcriptions/*"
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

The job request does not enable deferred execution, so it does not pass `JobExecutionSettings.DataAccessRoleArn`. The calling identity must have the S3 input/output permissions and the bucket policy must permit the job to use the selected output location. If your account's bucket policy or cross-account setup requires a Transcribe service role, have the administrator configure that role and bucket policy. Do not add deferred execution until a role ARN is configured. S3 bucket/list actions are not needed by application code for these operations. [Transcribe job output permissions](https://docs.aws.amazon.com/transcribe/latest/APIReference/API_StartTranscriptionJob.html).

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

## 5. Amazon Transcribe configuration

The integration uses batch transcription from S3. The selected region is `ap-southeast-2`. AWS lists that region for batch Transcribe. Indian English (`en-IN`) and Hindi (`hi-IN`) are supported batch languages. Automatic identification is configured with these two language choices. Verify AWS feature/region availability before use. [Regions](https://docs.aws.amazon.com/transcribe/latest/dg/), [supported languages](https://docs.aws.amazon.com/transcribe/latest/dg/supported-languages.html), [batch language identification](https://docs.aws.amazon.com/transcribe/latest/dg/lang-id-batch.html).

In the AWS Console, open **Amazon Transcribe → Transcription jobs → Create job** to inspect the workflow without submitting it. Batch jobs read media from S3 and can place output in a selected bucket. The application instead submits jobs programmatically, polls until terminal status or timeout, and uses deterministic job names and result keys to avoid repeat paid work. [Console walkthrough](https://docs.aws.amazon.com/transcribe/latest/dg/getting-started-console.html).

Root `.env` configuration defaults:

```text
AWS_REGION=ap-southeast-2
AWS_PROFILE=andaaz-se
AWS_S3_BUCKET=andaaz-se-hackathon-first-s3-bucket
AWS_TRANSCRIBE_POLL_INTERVAL_SECONDS=5
AWS_TRANSCRIBE_TIMEOUT_SECONDS=900
```

The `transcribe_video()` entry point locally extracts a synchronized WAV through FFmpeg, uploads the audio, and then uses Transcribe. For the first live application test, use media with no more than 60 seconds of audio. Live jobs incur charges and have not been executed as part of repository tests.

## Expected errors

- `AWS credentials were not found` or `ProfileNotFound`: run `aws configure sso --profile andaaz-se`, then `aws sso login --profile andaaz-se`.
- S3 `AccessDenied`: ask the administrator to check `s3:GetObject`/`s3:PutObject`, bucket policy, and any encryption key policy.
- Transcribe `AccessDeniedException`: check `transcribe:StartTranscriptionJob`, `transcribe:GetTranscriptionJob`, the caller's S3 permissions, and bucket policy. For cross-account access, confirm the configured Transcribe role trust and its S3 permissions.
- `ConflictException`: the deterministic job already exists. The integration looks it up and reuses it.
- `LimitExceededException` or throttling: account concurrency/rate quotas are reached. The client retries transient throttles and reports persistent errors; avoid resubmission loops.
- `TranscriptionTimeoutError`: bounded polling expired. Inspect Transcribe job status in the selected region before a manual retry.
- Unsupported media/codec errors: use the existing FFmpeg path to produce the expected 16 kHz mono, 16-bit PCM WAV.
