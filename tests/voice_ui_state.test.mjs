import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  VOICE_STATES,
  applyVoiceStatus,
  canStartPushToTalk,
  createVoiceState,
  detectReplyLanguage,
  encodePcm16Wav,
  interruptVoiceState,
  resetVoiceStateForSessionEnd,
  toggleVoiceMute,
  toggleVoiceTranscript,
  transitionVoiceState,
  voiceErrorMessage,
  voiceLanguageUnavailableError,
  voiceStateLabel,
} from "../prototypes/m03_b1/voice-ui-state.mjs";
import {
  buildVoiceEvaluationReport,
  createVoiceEvaluationSample,
  summarizeVoiceEvaluation,
} from "../prototypes/m03_b1/voice-evaluation.mjs";
import {
  conversationChatPayload,
} from "../prototypes/m03_b1/chat-ui-state.mjs";

test("voice state machine covers full push-to-talk lifecycle and required states", () => {
  assert.deepEqual(VOICE_STATES, [
    "stopped",
    "requesting_permission",
    "listening",
    "transcribing",
    "thinking",
    "speaking",
    "error",
  ]);
  let state = createVoiceState();
  assert.equal(state.status, "stopped");
  assert.equal(state.mode, "push_to_talk");
  assert.equal(canStartPushToTalk(state, { authenticated: true, sending: false, workspaceServiceUnavailable: false }), false);

  state = applyVoiceStatus(state, {
    mode: "push_to_talk",
    stt_configured: true,
    stt_ready: true,
    stt_backend: "faster-whisper",
    tts_configured: true,
    tts_ready: true,
    tts_backend: "piper",
    tts_languages: ["ar", "en"],
    persona: "jarvis",
    max_audio_bytes: 2097152,
    max_audio_seconds: 30,
  });
  assert.equal(canStartPushToTalk(state, { authenticated: false, sending: false, workspaceServiceUnavailable: false }), false);
  assert.equal(canStartPushToTalk(state, { authenticated: true, sending: false, workspaceServiceUnavailable: false }), true);

  state = transitionVoiceState(state, "listening");
  assert.equal(state.status, "listening");
  state = transitionVoiceState(state, "transcribing");
  assert.equal(state.status, "transcribing");
  state = transitionVoiceState(state, "thinking", { transcript: "Hello Jarvis", replyLanguage: "en" });
  assert.equal(state.status, "thinking");
  assert.equal(state.lastTranscript, "Hello Jarvis");
  state = transitionVoiceState(state, "speaking", { replyText: "Good evening, sir.", hasReplayAudio: true });
  assert.equal(state.status, "speaking");
  assert.equal(state.hasReplayAudio, true);
  // Interruptible while speaking (user can press push-to-talk again)
  assert.equal(canStartPushToTalk(state, { authenticated: true, sending: false, workspaceServiceUnavailable: false }), true);

  state = transitionVoiceState(state, "stopped");
  assert.equal(state.status, "stopped");
  assert.equal(state.errorCode, null);
});

test("interrupt and session teardown invalidate stale async generations and clear sensitive state", () => {
  let state = createVoiceState();
  state = applyVoiceStatus(state, { stt_configured: true, stt_ready: true, tts_configured: true, tts_ready: true });
  state = transitionVoiceState(state, "speaking", {
    transcript: "Private utterance",
    replyText: "Private reply",
    hasReplayAudio: true,
  });
  const interrupted = interruptVoiceState(state, { clearReply: false });
  assert.equal(interrupted.status, "stopped");
  assert.equal(interrupted.generation, state.generation + 1);
  assert.equal(interrupted.lastReplyText, "Private reply");

  const cleared = interruptVoiceState(interrupted, { clearReply: true });
  assert.equal(cleared.lastTranscript, "");
  assert.equal(cleared.lastReplyText, "");
  assert.equal(cleared.hasReplayAudio, false);

  const muted = toggleVoiceMute(cleared);
  assert.equal(muted.muted, true);
  const hiddenTranscript = toggleVoiceTranscript(muted);
  assert.equal(hiddenTranscript.showTranscript, false);

  const afterLogout = resetVoiceStateForSessionEnd(hiddenTranscript);
  assert.equal(afterLogout.status, "stopped");
  assert.equal(afterLogout.sttConfigured, false);
  assert.equal(afterLogout.ttsConfigured, false);
  assert.equal(afterLogout.lastTranscript, "");
  assert.equal(afterLogout.lastReplyText, "");
  assert.equal(afterLogout.generation, hiddenTranscript.generation + 1);
  // UI preferences preserved across reset
  assert.equal(afterLogout.muted, true);
  assert.equal(afterLogout.showTranscript, false);
});

test("localized EN/AR voice states, errors, and language detection", () => {
  for (const status of VOICE_STATES) {
    assert.ok(voiceStateLabel(status, "en").length > 0);
    assert.ok(voiceStateLabel(status, "ar").length > 0);
  }
  assert.match(voiceErrorMessage("mic_permission_denied", "en"), /Microphone permission/);
  assert.match(voiceErrorMessage("mic_permission_denied", "ar"), /الميكروفون/);
  assert.match(voiceErrorMessage("stt_model_unavailable", "en"), /faster-whisper/);
  assert.match(voiceErrorMessage("tts_model_unavailable", "ar"), /الرد النصي/);
  assert.match(voiceErrorMessage("arabic_tts_unavailable", "en"), /Arabic voice output is temporarily unavailable/);
  assert.match(voiceErrorMessage("arabic_tts_unavailable", "ar"), /غير متاح مؤقتًا/);
  assert.equal(detectReplyLanguage("Good morning, sir.", "en"), "en");
  assert.equal(detectReplyLanguage("Good morning, sir.", "ar"), "en");
  assert.equal(detectReplyLanguage("123", "ar"), "ar");
  assert.equal(detectReplyLanguage("صباح الخير يا سيدي", "en"), "ar");
  assert.equal(detectReplyLanguage("The Arabic word الطقس means weather.", "ar"), "en");
  assert.equal(detectReplyLanguage("تعني كلمة weather حالة الطقس.", "en"), "ar");
});

test("English-only TTS status prevents Arabic synthesis requests without changing reply language", () => {
  const state = applyVoiceStatus(createVoiceState(), {
    tts_configured: true,
    tts_ready: true,
    tts_backend: "piper",
    tts_languages: ["en"],
  });
  assert.equal(detectReplyLanguage("أهلاً بك.", "en"), "ar");
  assert.equal(voiceLanguageUnavailableError(state, "ar"), "arabic_tts_unavailable");
  assert.equal(voiceLanguageUnavailableError(state, "en"), null);

  const bilingualState = applyVoiceStatus(state, { tts_languages: ["ar", "en"] });
  assert.equal(voiceLanguageUnavailableError(bilingualState, "ar"), null);
});

test("encodePcm16Wav downsamples cleanly and enforces duration and size limits", () => {
  // 0.5 seconds at 48 kHz -> 8000 samples at 16 kHz -> 16044 bytes WAV
  const input = new Float32Array(24000);
  for (let i = 0; i < input.length; i += 1) {
    input[i] = 0.25 * Math.sin((2 * Math.PI * 440 * i) / 48000);
  }
  const encoded = encodePcm16Wav([input.subarray(0, 12000), input.subarray(12000)], 48000);
  assert.equal(encoded.sampleRate, 16000);
  assert.ok(Math.abs(encoded.durationSeconds - 0.5) < 0.01);
  assert.equal(encoded.wavBytes.length, 44 + 8000 * 2);
  // RIFF / WAVE header check
  assert.equal(String.fromCharCode(...encoded.wavBytes.slice(0, 4)), "RIFF");
  assert.equal(String.fromCharCode(...encoded.wavBytes.slice(8, 12)), "WAVE");

  // Too short rejected
  assert.throws(
    () => encodePcm16Wav([new Float32Array(100)], 16000),
    (err) => err.code === "audio_too_short",
  );
  // Too long rejected
  assert.throws(
    () => encodePcm16Wav([new Float32Array(32000)], 16000, { maxSeconds: 1 }),
    (err) => err.code === "audio_too_long",
  );
  // Too large rejected
  assert.throws(
    () => encodePcm16Wav([new Float32Array(16000)], 16000, { maxBytes: 1000 }),
    (err) => err.code === "audio_too_large",
  );
});

test("voice evaluation requires exact positive matches and rejects negative phrase matches", () => {
  const positive = createVoiceEvaluationSample({
    partition: "development",
    kind: "positive",
    expected: "Confirm action lemon pencil",
    transcript: "confirm action lemon pencil",
    latencyMs: 410,
    resources: { ramUsedBytes: 1000, vramUsedBytes: 2000 },
  });
  const nearMatch = createVoiceEvaluationSample({
    partition: "development",
    kind: "positive",
    expected: "confirm action lemon pencil",
    transcript: "confirm action lemon pickle",
    latencyMs: 500,
  });
  const negativeFalseAccept = createVoiceEvaluationSample({
    partition: "held_out",
    kind: "negative",
    expected: "confirm action lemon pencil",
    transcript: "confirm action lemon pencil",
    latencyMs: 450,
  });
  const negativeRejected = createVoiceEvaluationSample({
    partition: "held_out",
    kind: "negative",
    expected: "confirm action lemon pencil",
    transcript: "confirm action lemon",
    latencyMs: 300,
  });

  assert.equal(positive.outcome, "exact_match");
  assert.equal(nearMatch.outcome, "mismatch");
  assert.equal(negativeFalseAccept.outcome, "false_accept");
  assert.equal(negativeRejected.outcome, "rejected");
  assert.deepEqual(summarizeVoiceEvaluation([
    positive, nearMatch, negativeFalseAccept, negativeRejected,
  ]), {
    development: {
      samples: 2,
      positiveSamples: 2,
      exactPhraseSuccesses: 1,
      exactPhraseSuccessRate: 0.5,
      negativeSamples: 0,
      falseAccepts: 0,
      failures: { mismatch: 1 },
      latencyMs: { median: 455, p95: 500 },
      resources: { maxRamUsedBytes: 1000, maxVramUsedBytes: 2000 },
    },
    held_out: {
      samples: 2,
      positiveSamples: 0,
      exactPhraseSuccesses: 0,
      exactPhraseSuccessRate: null,
      negativeSamples: 2,
      falseAccepts: 1,
      failures: {},
      latencyMs: { median: 375, p95: 450 },
      resources: { maxRamUsedBytes: null, maxVramUsedBytes: null },
    },
  });
});

test("voice evaluation records transcription failure categories without counting them as recognition", () => {
  const failed = createVoiceEvaluationSample({
    partition: "development",
    kind: "positive",
    expected: "known phrase",
    failureCategory: "transcription_timeout",
    latencyMs: 90000,
  });

  assert.equal(failed.outcome, "transcription_timeout");
  assert.equal(failed.transcript, "");
  assert.deepEqual(summarizeVoiceEvaluation([failed]).development, {
    samples: 1,
    positiveSamples: 1,
    exactPhraseSuccesses: 0,
    exactPhraseSuccessRate: 0,
    negativeSamples: 0,
    falseAccepts: 0,
    failures: { transcription_timeout: 1 },
    latencyMs: { median: 90000, p95: 90000 },
    resources: { maxRamUsedBytes: null, maxVramUsedBytes: null },
  });
});

test("voice evaluation report omits transcripts unless explicitly consented and never contains audio", () => {
  const sample = createVoiceEvaluationSample({
    partition: "development",
    kind: "positive",
    expected: "test phrase",
    transcript: "test phrase",
  });
  const withoutConsent = buildVoiceEvaluationReport([sample], {
    includeTranscripts: false,
    exportedAt: "2026-12-09T00:00:00.000Z",
  });
  const withConsent = buildVoiceEvaluationReport([sample], {
    includeTranscripts: true,
    exportedAt: "2026-12-09T00:00:00.000Z",
  });

  assert.equal(withoutConsent.samples[0].transcript, "");
  assert.equal(withConsent.samples[0].transcript, "test phrase");
  assert.equal("audio" in withoutConsent.samples[0], false);
  assert.equal("wav" in withConsent.samples[0], false);
});

test("pending microphone permission can be cancelled and invalidates the acquisition generation", () => {
  let state = createVoiceState();
  state = transitionVoiceState(state, "requesting_permission");
  assert.equal(voiceStateLabel(state.status, "en"), "Waiting for microphone permission…");
  assert.equal(voiceStateLabel(state.status, "ar"), "بانتظار إذن الميكروفون…");
  assert.equal(canStartPushToTalk(state, { authenticated: true, sending: false, workspaceServiceUnavailable: false }), false);
  const cancelled = interruptVoiceState(state);
  assert.equal(cancelled.status, "stopped");
  assert.equal(cancelled.generation, state.generation + 1);
});
test("dashboard markup includes #voice-panel controls and app.js has no unguarded missing-ID listeners", () => {
  const html = readFileSync(new URL("../prototypes/m03_b1/index.html", import.meta.url), "utf8");
  const appJs = readFileSync(new URL("../prototypes/m03_b1/app.js", import.meta.url), "utf8");

  const htmlIds = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]));
  for (const requiredId of [
    "voice-panel",
    "voice-ptt",
    "voice-state",
    "voice-posture",
    "voice-play",
    "voice-stop",
    "voice-mute",
    "voice-transcript-toggle",
  ]) {
    assert.ok(htmlIds.has(requiredId), `Missing required voice element #${requiredId} in index.html`);
  }

  // Every const varName = $("#id") bound via top-level unguarded varName.addEventListener(...)
  // must exist in index.html so app.js cannot crash before pairing/voice initialization.
  const bindings = new Map();
  for (const match of appJs.matchAll(/^const\s+([A-Za-z_$][\w$]*)\s*=\s*\$\("#([^"]+)"\);/gm)) {
    bindings.set(match[1], match[2]);
  }
  const missingListeners = [];
  for (const match of appJs.matchAll(/^([A-Za-z_$][\w$]*)\.addEventListener\(/gm)) {
    const id = bindings.get(match[1]);
    if (id && !htmlIds.has(id)) {
      missingListeners.push(`${match[1]} -> #${id}`);
    }
  }
  assert.deepEqual(missingListeners, []);
});

test("Phase F UI is deferred while reusable evaluation helpers remain preserved", () => {
  const html = readFileSync(new URL("../prototypes/m03_b1/index.html", import.meta.url), "utf8");
  const appJs = readFileSync(new URL("../prototypes/m03_b1/app.js", import.meta.url), "utf8");

  assert.doesNotMatch(html, /voice-evaluation/);
  assert.doesNotMatch(html, /personal-action-voice-confirm/);
  assert.doesNotMatch(appJs, /voice-evaluation|personal-action-voice-confirm|voice-confirm/);
  assert.match(appJs, /fetch\("\/api\/v1\/voice\/transcribe"/);
  assert.match(appJs, /sendChatMessage\(transcript, \{ fromVoice: true/);
});

test("chat modes are explicit, workspace-independent, and voice replies complete", () => {
  const html = readFileSync(new URL("../prototypes/m03_b1/index.html", import.meta.url), "utf8");
  const appJs = readFileSync(new URL("../prototypes/m03_b1/app.js", import.meta.url), "utf8");

  assert.match(html, /<select id="chat-mode"/);
  assert.match(html, /<option value="general" selected/);
  assert.match(html, /<option value="evidence"/);
  assert.match(appJs, /const chatModeSelect = \$\("#chat-mode"\)/);
  assert.match(appJs, /conversationChatPayload\(\{[\s\S]*mode: chatModeSelect\.value,[\s\S]*voiceMode: fromVoice/);
  assert.match(appJs, /if \(!authenticated\) \{\s+chatModeSelect\.value = "general"/);

  const workspaceSelection = appJs.match(/async function selectWorkspace\(\) \{([\s\S]*?)\n\}/);
  assert.ok(workspaceSelection);
  assert.doesNotMatch(workspaceSelection[1], /chatModeSelect/);

  assert.deepEqual(conversationChatPayload({
    message: "Hello Jarvis",
    mode: "general",
  }), { message: "Hello Jarvis", mode: "general" });
  assert.deepEqual(conversationChatPayload({
    message: "Hello Jarvis",
    mode: "general",
    voiceMode: true,
  }), { message: "Hello Jarvis", mode: "general", voice_mode: true });
  assert.deepEqual(conversationChatPayload({
    message: "What is in my notes?",
    mode: "evidence",
    voiceMode: true,
  }), { message: "What is in my notes?", mode: "evidence", voice_mode: true });

  assert.match(appJs, /voiceState = transitionVoiceState\(voiceState, "stopped", \{\s+replyText: value\.reply/);
  assert.match(appJs, /\|\| voiceState\.status === "error"\) \{\s+voiceState = transitionVoiceState\(voiceState, "stopped", \{\s+replyText: value\.reply/);
  assert.match(appJs, /const errPayload = await responseJson\(response\);\s+if \(!isVoiceOperationCurrent\(voiceGeneration, sessionToken, workspaceId\)\) return;/);
  assert.match(appJs, /await audio\.play\(\);\s*\}\s*catch \(_error\) \{\s*if \(voiceAudioElement === audio && voiceGeneration === voiceState\.generation\)/);
});
