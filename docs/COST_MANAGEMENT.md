# AWS cost management

## Billing considerations

- Amazon Transcribe batch jobs incur charges based on audio duration and selected service/region pricing. The first optional live test should contain no more than 60 seconds of audio. Check current pricing for `ap-southeast-2` before launching any job.
- S3 storage, requests, transfer, and lifecycle-retained artifacts can incur charges. WAV is larger than compressed source audio because preprocessing standardizes it to PCM. Transcription JSON is small but retained in S3 for cache reuse.
- Presigned requests do not provision infrastructure. Upload/download traffic still uses S3 and may be billable.
- No paid AWS job was run during implementation or automated tests.

## Budgets and alerts

Use the already configured AWS Budget. Confirm its alert email and threshold in **Billing and Cost Management → Budgets**. Budget notifications are alerts and do not automatically stop requests or impose a hard spending ceiling. The application does not read or change budgets.

## Caching and duplicate protection

The transcription cache key hashes audio bytes, schema version, and language mode. The same audio/settings resolve to one deterministic job name and one S3 result key. Before submitting, the service checks for cached JSON. If a deterministic job name already exists, the service retrieves that job instead of launching another. S3 helper uploads also skip uploads when checksum metadata already matches. Do not manually delete the result object if the corresponding job may need re-use.

## Limits and failure modes

Transcribe quotas, accepted file sizes/durations, language feature availability, concurrent jobs, and prices can vary by region/account and change over time. Polling is bounded by `AWS_TRANSCRIBE_TIMEOUT_SECONDS`, default 900 seconds. A timeout does not cancel a remote AWS job. Inspect the job before manually retrying. The current code retries transient throttling during submission and polls with a bounded schedule. Persistent AWS failures are returned to the caller.

## Mock testing and live tests

Automated tests inject a fake S3 storage interface and mock Transcribe client. They do not make AWS calls and do not verify an account's IAM or bucket policy. Any actual batch job incurs potential charges. Keep initial live testing to at most 60 seconds and record the job ID, region, language selection, and outcome in the development log only after user-authorized execution.

## Cleanup

Completed jobs appear under **Amazon Transcribe → Transcription jobs** in `ap-southeast-2`. Remove only test jobs/artifacts that are no longer required by the owner. Delete test objects using the correct bucket and exact prefix, for example:

```powershell
aws s3 rm s3://andaaz-se-hackathon-first-s3-bucket/audio/TEST_SOURCE_ID/ --recursive --profile andaaz-se
aws s3 rm s3://andaaz-se-hackathon-first-s3-bucket/transcriptions/TEST_HASH.json --profile andaaz-se
```

Review each key before running deletion commands. This repository does not delete production media, S3 artifacts, or Transcribe jobs automatically.
