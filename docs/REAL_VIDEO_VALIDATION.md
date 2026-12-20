# Real-video verification and recovery

This is the operator-reported hackathon demonstration record, not a new live test. The release code is integrated on `main`. Earlier setup milestones and failed provider checks remain in [DEVELOPMENT_LOG.md](DEVELOPMENT_LOG.md).

## Observed demo progression

| Stage | Observed result |
| --- | --- |
| S3 / DynamoDB | Private S3 object access and download, region and encryption checks, DynamoDB active table and successful round-trip smoke checks; browser access configured for the local origin. |
| Original recording | Gajar Halwa, approximately 406.73 s, H.264 1280×720 and AAC audio. Original media remains outside Git. |
| Local preprocessing | 45-second clip and mono 16 kHz PCM WAV successfully generated and inspected. |
| Amazon Transcribe | Live Hindi transcript reused for the short-clip evidence stage. |
| Gemini | Direct model access and text response verified; synthetic vision initially failed because of schema complexity, then passed after schema simplification. Real three-frame batch returned seven visual observations in one request. |
| RecipeAlign / retrieval | Initial sparse speech/vision matches were absent; deterministic multilingual matching and retrieval recommendation logic were improved, then existing evidence was replayed and additional targeted evidence retained. |
| Strands / CookGraph / TacitVerify | Initial response validation and unavailable/partial extraction failures were investigated. Grounded partial claims were retained. An offline replay recovered compatible earlier action claims without additional inference, producing eight claims, a graph with 237 nodes and 18 edges, no rejected claims, and a passed validation on that short-clip revision. This was not a complete recipe. |
| Full recording | Initial full-video extraction resulted in an incomplete draft blocked from publication. Eligible extraction-only recovery was implemented using saved evidence, not retranscribing the video. The operator subsequently reported the full application and CookSync working; no independent accuracy benchmark is claimed. |
| Hosting | Local frontend/backend health and UI worked with AWS and Gemini. The EC2 installation succeeded through import checks, but runtime IAM/STS access was not completed. No public app URL is claimed. |

The short-clip evidence and results above are demonstration-specific, not expected counts for every recipe. A passed validation is a rule-based result on a particular graph, not proof of a complete or accurate recipe.

## Reproduce without repeating paid stages

1. Configure your own private AWS resources and access key registry following [README](../README.md), [AWS setup](AWS_SETUP.md) and [API](API.md).
2. Use only a recording you are authorized to process. Verify provider entitlement/quota and external processing consent; configure the exact duration, frame, request and token bounds before starting.
3. In the local Recipe Studio, upload/confirm the source and start processing once. Keep the private artifacts and job identity. Inspect the stage history and draft.
4. If an eligible incomplete extraction is retryable and the successful processing artifacts still exist, use the existing job retry flow. It reuses saved evidence and skips speech, vision and retrieval. A blocked validation or missing evidence must not be bypassed. For an offline development investigation see `scripts/extraction_replay.py --help` and `scripts/recipealign_replay.py --help`; replay flags for actual model calls are explicit opt-ins.
5. Review the grounded claims and any clarification. Approve and publish the exact validated revision, then open CookSync. If uncertain, use manual confirmation or correction rather than interpreting camera evidence as verified progress.
6. Inspect the private summary; use an invited, consented Relay proposal only when an expert can review the proposed change.

## Hosted smoke workflows

The final main branch includes the existing manual Gemini, Transcribe, persistence and Bedrock smoke definitions. Select a permitted branch according to each workflow's guards and read [testing](TESTING.md) / [AI providers](AI_PROVIDERS.md) before dispatch. These are isolated smoke checks, not full real-video end-to-end tests. Normal CI uses mocked clients and synthetic media. Live smoke workflows require explicit authorization, any required OIDC/IAM setup and cost/consent checks. The audited repository had no live smoke workflow runs at the release baseline.

Never put private media, transcripts, credentials, signed URLs or live access keys in workflow inputs, logs or Git. No actual AWS or external inference calls were made during the documentation update.
