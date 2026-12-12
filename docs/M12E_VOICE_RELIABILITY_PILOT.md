# M12-E Voice Reliability Pilot

**Status: Deferred for V1 by owner decision (2026-12-09).** The Phase F UI is not shipped and the four-person acoustic pilot has not been run. This file preserves the proposed procedure only; it is not authorization to collect recordings or enable voice authorization. See [M12-E](M12E_PERSONAL_ASSISTANT.md) and the [post-V1 roadmap](ROADMAP.md#post-v1-voice-authorization-research).

## Requirements

- Use the existing Windows local Jarvis service and its configured Faster-Whisper Small model. Do not install packages, download models, or change model settings for this pilot.
- Use consenting speakers only. Do not retain personal audio or transcripts without explicit consent.
- Keep development and held-out recordings in separate local folders and use the matching sample-set selector for every sample.
- Do not use action preview, action confirmation, or the real acceptance runner. Evaluation calls only the authenticated `/api/v1/voice/transcribe` route and never approves or applies an action.
- The current UI does not generate action-bound challenge phrases. Enter the expected test phrase in the evaluation panel; do not invent replacement vocabulary or interpret pilot phrases as approved Phase A alternatives.
- The Phase F exact comparison is for the current English/ASCII challenge format; broader multilingual evaluation is out of scope.

## Start the Existing Local Service

The steps below describe the archived panel. The current dashboard does not
expose that panel, and this procedure cannot be run as written in V1.

Start Jarvis as you normally do, with the already-configured local Faster-Whisper Small path and existing device/compute settings. The established service options are documented in [Local Voice](M03C1_LOCAL_VOICE.md); for example, the relevant settings are:

```powershell
--stt-backend faster-whisper `
--stt-model-path "C:\AI Models\whisper\faster-whisper-small" `
--stt-device cpu `
--stt-compute-type int8
```

Use the model path, device, and compute type already approved for your production voice configuration. Do not run a full or resumed M12-E acceptance.

Open the local dashboard (default service URL: `http://127.0.0.1:8765`), pair normally, and select an authorized workspace if the dashboard requires one. Open **Local voice controls → Local voice reliability evaluation**.

## Small Pilot Procedure

1. Ask four consenting participants to take part. Assign two to **Development** and two to **Held out** before recording; do not move samples between sets after seeing results.
2. For each participant, record six positive target phrases and six negative utterances, split across two ordinary microphone/noise conditions. This gives 24 samples per partition (12 positive, 12 negative). Keep participant names out of the UI labels and exported report.
3. In the panel, set the partition, test type, design ID (`current` for this Phase F baseline), and exact expected phrase.
4. For a **Positive** sample, speak the expected phrase as written. For a **Negative** sample, speak a different phrase and leave the expected phrase as the target that must not be recognized. An exact result on a negative sample is counted as a false accept.
5. Press the existing **Talk** button to capture and stop as usual. Evaluation displays the exact-match result, failure category, transcription latency, and available resource measurements. It does not send the transcript to chat or an action route.
6. Review development results only when deriving future challenge alternatives. Freeze any candidate design and the held-out sample set before viewing held-out results. Phase A requires separate owner approval.
7. Use **Export aggregate report** to download sample counts, rates, categories, latency, and resource data. By default, transcripts are omitted. Check the transcript-consent box only if the participant explicitly agrees to include them.
8. Audio remains transient in page memory unless the participant explicitly consents to retention. With that consent checked before capture, use **Save latest WAV** to download the last recording. Move it only to the appropriate development or held-out local folder. Never put recordings in Git or the normal acceptance evidence directory.
9. At the end, click **Clear in-memory results**, then close the dashboard. Delete retained WAV/report files when no longer needed under the consent given.

The expected phrase, transcript, samples, and temporary WAV bytes stay in page memory by default. They are not written to browser storage, SQLite, or normal logs. The optional WAV and transcript report downloads are explicit user actions.

## Reading the Measurements

- **Exact phrase success:** positive samples whose normalized transcript exactly matches the expected phrase, divided by positive samples. No approximate match is accepted.
- **False accepts:** negative samples whose normalized transcript exactly matches the expected phrase. This small pilot cannot establish a very low false-accept probability.
- **Failure categories:** distinguish empty/mismatched transcription, invalid audio, microphone permission/device failure, transcription timeout/model unavailable, request/authentication errors, and recognized-but-wrong phrases.
- **Latency:** server-side transcription elapsed milliseconds on a successful local transcription; for request failures, the page reports elapsed request time.
- **RAM/VRAM:** maximum system-used RAM and VRAM from before/after samples around the transcription, when telemetry is available. These are sparse system-wide snapshots, not process-specific or guaranteed transient peaks. Missing VRAM telemetry is shown as unavailable; do not install a tool solely for this pilot.

Review the pilot report before setting numeric acceptance thresholds. The development set is for analysis; the held-out set is for one independent comparison after thresholds and candidate designs are frozen.
