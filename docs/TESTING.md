# Testing guide

## Unit tests

From the repository root after activating the virtual environment:

```powershell
python -m pytest backend/tests -q
```

Expected output is a pytest summary with passing tests. The S3 and Transcribe tests use mocks/fakes; they do not contact AWS. If the synthetic media integration test is skipped, pytest reports that FFmpeg and FFprobe are unavailable.

Targeted Transcribe tests:

```powershell
python -m pytest backend/tests/test_transcription.py -q
```

The tests cover cache reuse, language modes, timestamps, evidence, upload, conflicts, throttling, terminal failure, timeout and missing audio.

Other local checks:

```powershell
python -m compileall -q backend/app backend/tests
git diff --check
git check-ignore .env
```

The final command should print `.env`.

## Adaptive sampler checks

`backend/tests/test_sampling.py` covers histogram/hash scoring, deterministic hard-budget selection, temporal anchors, near-duplicate suppression, bounded candidate analysis, result cache hits, shared evidence references, targeted windows, and a synthetic variable-frame-rate video. The synthetic integration test generates and removes its video under pytest's temporary directory. It never opens TacitBench files or uses AWS.

CI installs FFmpeg/FFprobe with `sudo apt-get install --yes ffmpeg` on Ubuntu and runs:

```yaml
python -m pip install -e "./backend[test]"
python -m pytest backend/tests -q
python -m compileall -q backend/app backend/tests scripts
cd frontend; npm ci; npm run build
```

The workflow is `.github/workflows/ci.yml`, triggered by pushes to `vineet` and pull requests targeting `vineet`. It does not receive AWS credentials and tests do not contact AWS. The local WinGet install used for the current verification is:

```powershell
winget install --id Gyan.FFmpeg.Shared --exact --source winget --silent --accept-package-agreements --accept-source-agreements
Get-Command ffmpeg
Get-Command ffprobe
ffmpeg -version
ffprobe -version
```

## Adaptive sampling statistics

On the current 4-second synthetic variable-frame-rate fixture, using a 0.4-second candidate interval and a 5-frame budget, the sampler analyzed 11 candidates and selected 5 frames. Its returned statistics showed a 3.9-second probed duration, 2 endpoint/baseline frames, 0 potential scene transitions, 0 near-duplicate suppressions, mean selected importance 0.177, and a cache miss on the first pass. Requested timestamps were 0.0, 1.2, 2.4, 2.8, and 3.9 seconds, with actual decoded timestamps 0.0, 1.2, 2.4, 2.8, and 3.8 seconds. A 1–2 second targeted window at 0.25-second density selected 3 frames at 1.25, 1.75, and 2.0 seconds while excluding the requested 1.0-second timestamp. These are observations from the encoded fixture, not expected counts or offsets for cooking videos.

For the verified execution in this repository, `python -m pytest backend/tests -q --basetemp .pytest-tmp` reported 66 passed with FFmpeg 9.1 and FFprobe 9.1 installed. `python -m compileall -q backend/app backend/tests scripts`, `git diff --check`, and ignored-file checks for `.env` and `.pytest-tmp` passed. A clean `npm ci --no-audit --no-fund` followed by `npm run build` completed successfully. Re-run after changes because fixture and test counts can evolve.

## FFmpeg installation and verification

On Windows with WinGet available, inspect and install the Gyan shared FFmpeg build from the WinGet community source:

```powershell
winget show --id Gyan.FFmpeg.Shared --exact
winget install --id Gyan.FFmpeg.Shared --exact --source winget
```

Expected output ends with a successful install status. Close and reopen PowerShell so the updated PATH is loaded. Verify both binaries:

```powershell
Get-Command ffmpeg
Get-Command ffprobe
ffmpeg -version
ffprobe -version
```

`Get-Command` prints each executable path and both version commands print build information. The WinGet package is published as [`Gyan.FFmpeg.Shared`](https://github.com/microsoft/winget-pkgs/tree/master/manifests/g/Gyan/FFmpeg/Shared); check the package source and license before installing. If WinGet is unavailable, use the Windows build link from [ffmpeg.org/download](https://ffmpeg.org/download.html), extract the archive, add its `bin` folder to the user PATH, then open a fresh terminal. `backend/tests/test_media_preprocessing.py` creates a synthetic variable-frame-rate video with offset audio and tests metadata, timestamps, near-EOF fallback, audio, and requested frames when both binaries are available. No TacitBench media is used for that test.

## Optional AWS smoke test

Dry-run a local TacitBench item first. It uses FFmpeg only, produces a JSON report, and makes no AWS calls:

```powershell
python scripts/transcribe_smoke.py --video-path "C:\data\TacitBench\dish.mp4" --video-id dish-001 --report ".cache\dish-001-report.json"
```

Expected report status is `dry_run_succeeded`, with actual probed video metadata and extracted WAV format/duration. Audio longer than 60 seconds fails before AWS. To explicitly permit S3 access and separately a paid Transcribe job, run:

```powershell
python scripts/transcribe_smoke.py --video-path "C:\data\TacitBench\dish.mp4" --video-id dish-001 --language auto --allow-aws --allow-paid-transcription --report ".cache\dish-001-report.json"
```

For an already uploaded original use its exact object key:

```powershell
python scripts/transcribe_smoke.py --s3-key "videos/dish-001/unique/original.mp4" --video-id dish-001 --language auto-multi --allow-aws --allow-paid-transcription --report ".cache\dish-001-report.json"
```

Both opt-ins are required for paid transcription; `--allow-aws` alone downloads/validates an S3 input and uploads its extracted audio but does not start a paid job. The script writes a local JSON result report. A successful paid report has status `transcription_succeeded`, S3 keys, cache status, word timestamps, segmented speech events, and source evidence. Repeat only if a fresh paid run is intended. AWS smoke tests are not run by this repository suite and remain unverified. Never include keys, tokens, credentials, or signed URLs in shared logs.

## Skipped tests and limitations

The synthetic media tests skip when FFmpeg or FFprobe is absent locally. CI installs both tools, so an unexpected skip there should be investigated. All Transcribe unit tests are mock-only. Live IAM permissions, regional job quotas, bucket policy, transcription quality, and charges have not been verified. Adaptive sampling tests are local and make no Bedrock calls.
