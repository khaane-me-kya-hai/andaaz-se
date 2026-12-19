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

Google's unpaid-service terms state that submitted inputs and generated outputs may be used to improve Google products and may be reviewed/annotated by human reviewers. The terms advise against submitting sensitive, confidential, or personal information. Family cooking recordings and live kitchen camera frames may contain personal information. Evaluate that policy before opting in and do not send private family recordings or camera images without the owner's explicit authorization. CookSync camera inference requires a separate per-session provider consent for selected frames. The browser preview stays local, raw frames are temporary, and camera observations are cached as private structured output. Consent does not change Google's data terms.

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

### Hosted, one-request check (no local checkout)

The manually triggered `.github/workflows/gemini-free-smoke.yml` workflow runs only from `vineet`. In the repository, open **Settings → Secrets and variables → Actions → Secrets → New repository secret**, add `GEMINI_API_KEY`, then open **Actions → Gemini free-tier smoke test → Run workflow**. Select `vineet`, review Google's current data terms, set `authorize_external_inference` and `confirm_free_tier_quota`, and enter the model ID that your account currently shows as free. The workflow runs the synthetic PNG only, uses at most one request and 128 output tokens, disables SDK and application retries, and has no provider fallback. It prints provider/model and count metadata only. It never uploads an artifact. A missing secret, exhausted quota, invalid response, or blocked account fails the run without switching providers. The workflow has not been run, and account quota remains unverified.

#### Free-model comparison before changing configuration

Test Gemini first with the bounded workflow above. For each candidate that is currently explicitly marked free in the account, compare one synthetic image and one synthetic Hindi/Hinglish evidence prompt. Record the account's displayed model quota, whether image input works, whether schema-constrained JSON validates against the existing contract, whether Hindi/Hinglish claims remain evidence-grounded, request latency, remaining free-tier quota, and whether the official Strands provider supports that exact model. Do not use a private recording for comparison without owner consent. Test extraction with mocked inputs first. Record the model ID and provider in every result. Do not infer free-tier eligibility from a catalog alone, and do not add another provider unless Gemini fails an essential criterion or is unavailable in the account. Google documents structured output using JSON Schema and Pydantic, but this does not imply that every model/account pairing supports the same schema or language quality.

Official references are [Gemini models](https://aistudio.google.com/docs/models), [current Gemini pricing/free-tier table](https://aistudio.google.com/docs/pricing#gemini-3.5-flash-lite), [account rate limits](https://aistudio.google.com/docs/rate-limits), [structured output](https://aistudio.google.com/docs/structured-output), and the [Strands Gemini provider](https://strandsagents.com/docs/user-guide/sdk/model-providers/google/). Catalog and pricing checks were done against current official documentation. Actual model availability and quota for this Google account have not been tested.

## Recipe-question synthesis status

Recipe-question answers currently use deterministic composition from validated CookGraph claims and authorized read-only CookSync progress. Optional language-model synthesis is disabled. The question route does not send user questions, recipes, transcripts, or family video content to an inference provider. Re-enabling synthesis would require a separate product decision, explicit per-question consent, a privacy review, provider configuration, and tests. This change makes no provider calls and incurs no inference spend.
