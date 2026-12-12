# M12-E Voice Reliability Implementation Plan

> **Superseded for V1 (2026-12-09):** Owner-approved architecture disables voice action authorization, defers the Phase F UI and acoustic pilot, and retains only the reusable evaluation helper/tests plus archived UI source. The prior checked Task 2 records implementation history; it does not mean the diagnostic UI is shipped or the pilot was run. See [M12-E](../../M12E_PERSONAL_ASSISTANT.md).

> **For agentic workers:** implement natively in this session; do not delegate.

**Goal:** Establish a small, local real-audio evaluation path for M12-E voice challenges, compare evidence-driven challenge alternatives, and preserve the existing secure click fallback.

**Architecture:** Reuse the authenticated browser microphone capture and local `/api/v1/voice/transcribe` path for evaluation, without creating or applying personal actions. Keep Faster-Whisper Small as the baseline and exact phrase matching as the only voice approval rule. Phase F collects and measures explicitly entered reference phrases in a bounded browser session; Phase A challenge generation/comparison remains separately gated.

**Tech Stack:** Existing Python standard library, existing Faster-Whisper Small runtime/model, existing browser JavaScript and authenticated local voice route. No new dependencies or model downloads.

**Spec:** Owner-approved “M12-E — Approved Voice Reliability Plan” and [M12-E Personal Assistant](../../M12E_PERSONAL_ASSISTANT.md).

## Approved Decisions

- Follow **F → A**: establish a local real-audio baseline first, then compare the current challenge with evidence-driven alternatives.
- Keep **D** as the V1 fallback: exact voice approval remains optional; authenticated click-confirm remains available.
- Preserve exact normalized phrase matching, action binding, expiry, one-use/replay protections, authentication, CSRF, and permission checks.
- Approximate transcription may be reported as a diagnostic mismatch only; it must never approve an action.
- Reuse browser microphone capture. Evaluation must not create, approve, or dispatch an action.
- Do not persist personal audio or transcripts without explicit participant consent. Keep development and independent validation recordings separate.
- Keep the scope limited to this feature; do not repeat previously passed acceptance scenarios.

## Global Constraints

- Local-first; Windows 11; target host has 16 GB RAM and RTX 5060 with 8 GB VRAM.
- Faster-Whisper Small remains the baseline.
- No new dependencies, model downloads, external requests, or cloud fallback.
- Preserve all previous acceptance evidence; write new evidence to a fresh, unique local path.
- No personal audio or transcript in normal logs or committed files.
- Do not weaken authentication, action binding, expiration, exact matching, or replay protection.

## Review Focus

- Evaluation audio accidentally reaches an action-confirmation route: test that evaluation transcribes only and never previews, approves, or dispatches an action.
- A transcript that is near but not exact is accepted: test exact match success and near-match rejection.
- Evaluation artifact contains personal audio/transcript without consent: test default non-persistence and explicit opt-in storage behavior.
- Validation data leaks into challenge/vocabulary tuning: test that validation inputs are separate and immutable during development iterations.
- STT failure or resource telemetry failure is reported as a recognition result: test distinct failure categories and unavailable-resource reporting.

---

### Task 1: Phase A — share the current challenge definition (not authorized in Phase F)

**Files:**
- Create: `jarvis_core/voice_challenge.py`
- Modify: `jarvis_core/personal_assistant.py`
- Test: `tests/test_m12e_personal_assistant.py`

- [ ] After separate owner approval, add a pure, reusable current-challenge definition/generator and exact normalization helper. Preserve the fixed prefix, six secure random draws, current vocabulary, and current normalization semantics.
- [ ] Route action-preview phrase generation and verification through the shared helper; do not alter action IDs, stored digests, expiry, one-use state, or dispatch behavior.
- [ ] Test vocabulary uniqueness, six independent secure draws, phrase format, exact normalized acceptance, near-match rejection, and unchanged snapshot/expiry/replay behavior.
- [ ] Run only the focused personal-assistant unit tests; do not run the real acceptance runner.

### Task 2: Phase F — add a lightweight, action-independent real-audio evaluation path

**Files:**
- Modify: `prototypes/m03_b1/index.html`
- Modify: `prototypes/m03_b1/app.js`
- Modify: `prototypes/m03_b1/service.py` to allowlist the UI module and add opt-in telemetry to the existing transcription route
- Create: `prototypes/m03_b1/voice-evaluation.mjs`
- Test: `tests/test_m03_c1_local_voice.py`
- Test: `tests/voice_ui_state.test.mjs`

- [x] Add an explicit evaluation mode that reuses existing microphone capture/WAV encoding and the authenticated `/api/v1/voice/transcribe` route.
- [x] Keep expected text and interim transcripts in memory by default; evaluation mode does not call action preview, voice-confirm, click-confirm, chat, or action dispatch.
- [x] Implement exact positive/negative classification, separate development/held-out summaries, failure categories, transcription latency, and opt-in before/after RAM/VRAM measurements. Bound each in-memory session to 128 samples.
- [x] Export aggregate reports without transcripts by default. WAV and transcript persistence require separate explicit consent and user-initiated local downloads.
- [x] Add tests for exact/near-match outcomes, negative false accepts, failure classification, consent-gated report contents, authenticated transcription telemetry, and static module serving.
- [x] Run focused voice UI, voice HTTP, M12-E HTTP, and personal-assistant contract tests; do not run the real acceptance runner.

### Task 3: Run the small pilot and derive challenge alternatives from evidence (owner task)

**Files:**
- Create: a unique ignored local development dataset/report under `eval/` (never commit it)
- Use: the in-browser voice evaluation panel and [M12-E Voice Reliability Pilot](../../M12E_VOICE_RELIABILITY_PILOT.md)

- [ ] Before collecting data, obtain explicit consent for any recording retention; otherwise process clips in memory and discard them after the run.
- [ ] Pilot proposal: four consenting speakers, two assigned to development and two held out for independent validation; each records six positive target phrases and six negative utterances split across two ordinary microphone/noise conditions. Keep speaker identity out of reports.
- [ ] Run the current phrase set first. Use development results to produce candidate vocabularies/formats from observed substitution/confusion categories; do not hand-pick words by intuition.
- [ ] Freeze candidate definitions and the validation recording/phrase set before evaluating candidates. Do not use validation errors to tune candidates.
- [ ] Report exact whole-phrase success rate, exact-match false accept count on a predefined negative set, category counts, median/p95 latency, before/after system RAM and VRAM snapshots where available, sample counts, and telemetry gaps. A small pilot is directional evidence, not proof of a very low false-accept probability.
- [ ] Keep all new results separate from existing M12-E acceptance evidence.

### Task 4: Independent validation, fallback, and decision documentation

**Files:**
- Modify: `docs/DECISIONS.md`
- Modify: `docs/M12E_PERSONAL_ASSISTANT.md`
- Test: focused tests from Tasks 1–2; no real acceptance scenarios

- [ ] Before opening the held-out validation set, have the owner approve numeric minimum exact-phrase success, maximum false-accept, latency, and resource criteria based on the development pilot. Record thresholds and candidate versions in the validation report.
- [ ] Evaluate the frozen candidates once against independent validation recordings. No tuning or replacement of failed validation recordings after results are visible; any new attempt uses fresh, separately approved validation data and retains prior results.
- [ ] Verify authenticated click-confirm still requires the existing session, CSRF, exact preview digest, explicit user click, current permissions, expiry, and one-use state. Verify failed voice attempts leave the action pending and do not dispatch.
- [ ] Document the approved F → A sequence, D fallback, measured results, threshold decision, limitations, and V1 outcome in `docs/DECISIONS.md` and `docs/M12E_PERSONAL_ASSISTANT.md`.
- [ ] Run focused regression tests for the touched voice and approval contracts. Do not rerun Chromium, Windows fixture, reminders, folder acceptance, or the previous M12-E real acceptance suite.

## V1 Closure Criteria

- Voice remains a V1 option only if the owner-approved independent validation thresholds pass and resource measurements are available and acceptable on the target host.
- A failed voice attempt never approves, changes, or dispatches an action.
- If voice misses any approved threshold, or the data/resource evidence is insufficient, declare voice confirmation unreliable for V1 and leave it unavailable or clearly marked experimental. Use the existing authenticated click-confirm path; do not lower thresholds or permit approximate approval to meet the gate.
- Preserve all previous acceptance evidence and report the exact scope of the new pilot separately.

## Post-V1

- Broader accent, language, microphone, noise, and device coverage.
- Re-evaluate stronger local models only if separately approved and supported by local license, resource, and comparative accuracy evidence.
- Revisit constrained decoding or additional authorization factors only with a separate security and architecture decision.
- Do not turn this feature into a general speech-recognition benchmark platform.

## Owner Approval Gate

This is a proposed implementation plan, not authorization to implement or run the pilot. Owner approval is required before Task 1 or any subsequent task begins. The numeric validation thresholds remain intentionally unset until the development pilot is reviewed and the owner approves them.
