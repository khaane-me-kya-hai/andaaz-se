# AI provider setup

## Supported providers

The backend selects one provider for visual perception and Strands extraction through `AI_PROVIDER`.

| Provider | Setting | Visual inference | Strands extraction | Default |
| --- | --- | --- | --- | --- |
| Amazon Bedrock | `AI_PROVIDER=bedrock` | Bedrock Runtime Converse | Strands BedrockModel | Yes |
| Google Gemini | `AI_PROVIDER=gemini` | Google GenAI SDK | Official Strands Gemini provider | No |

There is no automatic provider or model switching. `backend/app/processing/model_providers.py` exposes `provider_identity(config)`, `create_strands_model(config, max_output_tokens, *, bedrock_factory=None)`, and `inference_slot(config)`. Existing `VisionAnalysisResult`, `VisualEvent`, and `ModelDraft` contracts remain in place. Results include provider/model provenance, and provider/model identity isolates caches.

## Model and free-tier availability

Google AI Studio's official model catalog and pricing pages currently list `gemini-3.5-flash-lite` and show a Free tier for that model. Free-tier access depends on the user's account, region, active quota, and current Google offering. This implementation did not make a live request, so account availability is unverified. Check the active rate limits in AI Studio before enabling a job. The existence of a Free tier does not guarantee this account is eligible or that capacity is available.

Official references:

- [Google AI Studio model catalog](https://aistudio.google.com/docs/models)
- [Google AI Studio pricing and limits](https://aistudio.google.com/docs/pricing#gemini-3.5-flash-lite)
- [Google AI Studio terms and data use for unpaid services](https://aistudio.google.com/docs/terms#data-use-unpaid)
- [Strands official Google Gemini provider](https://strandsagents.com/docs/user-guide/sdk/model-providers/google/)

Google's unpaid-service terms state that submitted inputs and generated outputs may be used to improve Google products and may be reviewed/annotated by human reviewers. The terms advise against submitting sensitive, confidential, or personal information. Family cooking recordings may contain personal information. Evaluate that policy before opting in and do not send private family recordings without the owner's explicit authorization. The application records explicit per-job consent when Gemini is selected. Consent does not change Google's data terms.

## Local configuration

Install the optional official Strands provider extra along with project dependencies.

```powershell
python -m pip install -e ".\backend[test,gemini]"
```

Set configuration in a local ignored `.env` or secret manager. Keep the API key on the backend only.

```dotenv
AI_PROVIDER=gemini
GEMINI_API_KEY=your-key-from-google-ai-studio
GEMINI_MODEL=gemini-3.5-flash-lite
AI_MAX_CONCURRENT_REQUESTS=1
```

Never commit `.env`, put `GEMINI_API_KEY` in `NEXT_PUBLIC_*`, return it from an API, or log it. The backend setting uses `SecretStr`. Bedrock remains the default when `AI_PROVIDER` is omitted.

## Limits and failure behavior

The existing sampler/vision settings cap selected frames at 30, requests and retries are bounded, and extraction retains its existing input/output and turn limits. `AI_MAX_CONCURRENT_REQUESTS` defaults to one and is bounded to four per process. Adaptive evidence retrieval still permits at most two additional attempts. Successful results are cached by content/evidence and provider/model identity. A Gemini quota response stops the selected job with a quota status. The application does not enable billing, switch to a paid model, or fall back to Bedrock automatically. A different provider requires an explicit configuration change and new owner consent.

These are application bounds, not proof of a zero-dollar account. Google can change availability, quotas, and terms. Bedrock live access remains separately blocked by `ValidationException: Operation not allowed` in the development record. No AWS resource or live inference is needed for CI.

## Optional one-request smoke test

The smoke utility creates a synthetic image and sends one visual prompt, capped to one request and 128 output tokens. It refuses to run unless the operator explicitly sets the provider, confirms the free tier, and passes both authorization flags. It has not been run for this milestone.

```powershell
$env:AI_PROVIDER = "gemini"
$env:GEMINI_API_KEY = "<key from your secret manager>"
$env:GEMINI_SMOKE_FREE_TIER_CONFIRMED = "1"
python scripts/gemini_smoke.py --help
python scripts/gemini_smoke.py --allow-external-ai --confirm-free-tier
```

The final command contacts Google. Run it only after reviewing the current terms, verifying account quota, and authorizing that external request. Do not provide private media to this tool. A quota response is reported as a failure and does not trigger another model or paid fallback.
