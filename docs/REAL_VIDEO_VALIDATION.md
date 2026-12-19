# First authorized real-video validation

## Current readiness

The production processing path already connects private S3 upload/sealing, FFmpeg preprocessing, Amazon Transcribe, selected Bedrock or explicitly consented Gemini perception, RecipeAlign, bounded adaptive retrieval, Strands extraction, CookGraph, TacitVerify, expert clarification, owner approval/publication, and DynamoDB persistence. Automated tests exercise that path with synthetic media and mocked cloud/model clients.

This repository does not identify a deployed frontend/API URL or a configured production owner identity. Therefore a complete real-video run is **not ready to dispatch from GitHub Actions**. The manual Gemini workflow validates one synthetic image only. The manual Transcribe workflow validates one existing S3 video and AWS transcription only. Neither is an end-to-end production run, and neither claims the downstream stages succeeded. Do not upload private family footage to a GitHub runner as a workaround.

## Enable the existing manual workflows safely

The repository default branch is `main`. GitHub requires a `workflow_dispatch` definition to exist on the default branch before the manual **Run workflow** button and dispatch are available. The existing manual workflows are currently only on `vineet`, so they cannot yet be dispatched through the Actions UI. See [GitHub's `workflow_dispatch` requirements](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#workflow_dispatch).

The smallest promotion is a reviewed workflow-only pull request into `main` containing these existing files copied unchanged from the reviewed `vineet` revision:

- `.github/workflows/gemini-free-smoke.yml`
- `.github/workflows/transcribe-smoke.yml`
- `.github/workflows/aws-persistence-smoke.yml`

Do not include application code, secrets, environment files, media, or unrelated docs. Do not merge without explicit approval. The permanent branch rule keeps implementation writes on `vineet`, so this task does not create or push a separate PR branch. A repository maintainer can prepare the PR using GitHub's web editor or another approved review mechanism. Before merging, confirm the PR diff contains only those three workflow files, inspect their authorization guards and permissions, and confirm every live workflow defaults approvals to false. No smoke workflow should trigger on push or pull request.

After that workflow-only PR is explicitly approved and merged, open **Actions** on the repository, select the relevant workflow, select `vineet` as the run ref, and review all inputs before dispatch. The workflow job checks the ref and repository and checks out the selected ref, so it runs the `vineet` implementation. A default-branch copy alone does not authorize or execute any cloud request. Do not run the Transcribe or persistence workflows under the current zero-inference-budget instruction unless the owner separately confirms any AWS charges and authorizes the operation. Gemini additionally requires external-inference consent and verified account free quota.

The current PR is not created or merged, and `main` remains unchanged. Until a maintainer promotes these three files through the approved review process, use the existing mocked CI only. There is no secure way to dispatch these manual workflows from the current default branch state.

## Secure no-checkout procedure after a private app is deployed

An authorized operator can use the deployed browser app and repository Actions UI. The user does not need a local repository checkout.

1. Have an administrator verify private S3 settings, `ap-southeast-2`, the existing `andaaz-se` DynamoDB table with string `PK`/`SK`, runtime S3/DynamoDB/Transcribe permissions, Transcribe output access, bucket CORS, HTTPS, and the production API's configured token-hash registry. Follow [AWS_SETUP.md](AWS_SETUP.md), [PERSISTENCE.md](PERSISTENCE.md), and [API.md](API.md). Do not place access keys or bearer tokens in workflow input fields.
2. Deploy the existing backend/frontend to an access-controlled HTTPS origin. Configure a server-side bearer-token hash for the owner and any separately authorized expert. Configure the backend's `AWS_REGION=ap-southeast-2`, S3 bucket, DynamoDB table, `AI_PROVIDER=gemini`, Gemini secret, and a temporary `AWS_TRANSCRIBE_MAX_AUDIO_DURATION_SECONDS=60` limit for the first run. Use the IAM role/standard credential chain. Do not enable a paid model fallback.
3. In AI Studio, verify that the exact selected Gemini model is currently available as Free for this account, review its active quota and data-use terms, and confirm that billing/paid tiers will not be used. A public model catalog does not prove account quota. If the account requires billing or has no free quota, stop.
4. Choose one family recording no longer than 60 seconds, verify the owner has consented to this processing, and upload it only through the authenticated private application. The browser sends its presigned POST to private S3. Do not copy the video to GitHub, issue comments, artifacts, or logs.
5. In Recipe Studio, explicitly authorize Gemini for that job only after the owner understands the provider terms. The job runs the existing orchestrator. Confirm that stage history and evidence retain source IDs, original speech, visual frame IDs, and actual media timestamps. Verify all model evidence and unresolved uncertainties before proceeding.
6. An authorized family expert responds to each clarification with only information confirmed by the cook. The owner applies approved changes, reruns validation, approves the exact current revision, and explicitly publishes it privately. Do not automate or fabricate expert answers. Check the private recipe and provenance through Recipe Overview.
7. Record the run's AWS job IDs, masked AWS account/region, model ID, result stage, and test evidence without transcript text, bearer tokens, signed URLs, API keys, or private media. Inspect the private owner-scoped S3/DynamoDB records through authorized console access. Confirm no unintended external sharing and stop after this one run.

The app's authenticated upload and processing endpoints are documented in [API.md](API.md). A hosted deployment, production auth identity, runtime IAM role, free Gemini quota, S3 bucket, and DynamoDB table have not been checked live in this milestone. The procedure above is consequently conditional on those prerequisites and on a separate, explicit operator decision to incur AWS Transcribe/S3/DynamoDB charges. No live calls were performed for this change.
