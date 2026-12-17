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

The synthetic FFmpeg integration test is conditionally skipped when FFmpeg or FFprobe is absent. All Transcribe unit tests are mock-only. Live IAM permissions, regional job quotas, bucket policy, transcription quality, and charges have not been verified.
