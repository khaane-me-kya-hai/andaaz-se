# Finalized architecture

This document follows the locked project flow in `context.txt` and `architecture.png`. The implementation is incremental and does not remove or replace planned components.

## End-to-end flow

1. React/Next.js presents upload and interactive recipe experiences.
2. FastAPI issues a private S3 presigned upload policy for a source video.
3. A future processing orchestrator resolves the stored source and runs local FFmpeg preprocessing.
4. The resulting audio is transcribed in Amazon Transcribe. In parallel, adaptive frame sampling will select images for Bedrock vision analysis.
5. RecipeAlign aligns timestamped speech and visual/gesture events. Evidence sufficiency checks identify gaps and adaptive retrieval may request at most two extra frames.
6. The Strands extraction agent turns supported evidence into CookGraph. CookGraph uses NetworkX for ingredient state changes, action ordering, conditional and parallel steps, and evidence edges.
7. TacitVerify performs deterministic support and contradiction checks. Human clarification resolves unresolved details.
8. Validated recipe graph metadata is planned for DynamoDB. Original media, transcription audio, and evidence remain private S3 objects.

## Component responsibilities and status

| Component | Responsibility | Status |
|---|---|---|
| Next.js frontend | Upload and interactive player | Foundation landing page only |
| FastAPI | Health and media URL endpoints | Implemented |
| Shared Pydantic schemas | IDs, timestamps, provenance, recipe graph, jobs | Implemented |
| S3 storage | Private URLs, object keys, local transfers, metadata | Implemented, mocked tests |
| FFmpeg/FFprobe | Metadata, synchronized 16 kHz mono PCM WAV, requested frames | Implemented, local synthetic integration test |
| Amazon Transcribe | Batch job, Hindi/Indian English/auto ID, cached JSON, word events | Implemented, mocked tests only |
| Adaptive sampler / Bedrock vision | Sparse frame selection and visual events | Pending |
| RecipeAlign | Multimodal alignment and evidence sufficiency/retrieval | Pending |
| Strands extraction | Evidence-grounded extraction | Pending |
| CookGraph | Procedural graph semantics and query support | Contracts present, algorithms pending |
| TacitVerify | Deterministic validation | Contracts present, algorithms pending |
| Human clarification | Questions and response capture | Contracts present, workflow pending |
| DynamoDB | Recipe/job metadata | Pending |
| Orchestrator | End-to-end job lifecycle | Pending |

## Shared data contracts

`backend/app/schemas/` defines `ContractId`, `MediaSeconds` (seconds), bounded `Confidence`, `SpeechEvent`, `VisualEvent`, `AlignedEvent`, `EvidenceReference`, retrieval and sufficiency results, ingredient/action/graph contracts, validation issues, clarification contracts, validated recipes, and processing job status. Transcription creates `SpeechEvent` instances and `EvidenceReference` instances with original text, word timestamps, confidence when supplied by AWS, detected/source language, audio URI, and source video ID. No measurement is inferred by the speech module.

## Module dependencies

```text
FastAPI media route ──> S3 storage ──> Boto3 S3
processing.media ──> FFmpeg / FFprobe subprocesses
processing.transcription ──> processing.media (video entry point)
                         ├──> storage.S3Storage
                         ├──> Boto3 Transcribe (lazy client)
                         └──> schemas.SpeechEvent / EvidenceReference
future orchestrator ──> media + transcription + sampling + alignment + agents + graph + verification
```

Transcribe WAV keys are based on video ID and content hash. Transcription output keys and job names are derived from audio content hash and language settings. Existing output is reused before a paid job is submitted. The output JSON is stored in the configured S3 bucket. Clients are created on first operation using `AWS_REGION` and `AWS_PROFILE` with Boto3's credential provider behavior.

## Preserved constraints

- Preserve original speech and timestamp/evidence provenance.
- Keep processing deterministic where possible and cache reusable artifacts.
- Keep objects private and do not store AWS credentials in source control.
- Never invent measurements or evidence.
- Adaptive evidence retrieval remains capped at two additional attempts.
- Do not change the finalized architecture without approval.
