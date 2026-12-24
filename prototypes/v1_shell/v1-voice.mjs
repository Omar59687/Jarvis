/**
 * Dedicated local voice capture & playback controller for the Jarvis V1 shell.
 *
 * Security invariants:
 * - Zero DOM HTML injection APIs, zero dynamic code execution.
 * - Reuses the tested 16kHz mono PCM16 RIFF/WAVE encoder from /voice-ui-state.mjs.
 * - Voice transcripts are strictly returned to the caller via onTranscript for
 *   composer input; voice NEVER authorizes or confirms any approval.
 * - Synthesized audio object URLs are always revoked on end, error, stop, or dispose.
 */

import {
  DEFAULT_MAX_AUDIO_BYTES,
  DEFAULT_MAX_AUDIO_SECONDS,
  MIN_AUDIO_SECONDS,
  TARGET_SAMPLE_RATE,
  detectReplyLanguage,
  encodePcm16Wav,
  voiceErrorMessage,
  voiceLanguageUnavailableError,
} from "/voice-ui-state.mjs";

const VALID_LANGUAGES = new Set(["auto", "en", "ar"]);

function normalizeLanguage(lang) {
  const value = typeof lang === "string" ? lang.trim().toLowerCase() : "";
  return VALID_LANGUAGES.has(value) ? value : "auto";
}

/**
 * Local wrapper over voice-ui-state.mjs's detectReplyLanguage so callers can
 * resolve auto/en/ar consistently (voice-ui-state.mjs exports detectReplyLanguage,
 * not detectVoiceLanguage).
 */
export function detectVoiceLanguage(text, fallbackLanguage = "en") {
  return detectReplyLanguage(text, fallbackLanguage === "ar" ? "ar" : "en");
}

/**
 * Local helper choosing the TTS language tag ('en' | 'ar') while respecting
 * explicit selection, detected script, and server-advertised ttsLanguages.
 */
export function selectTtsLanguage(requestedLanguage, text, availableLanguages = []) {
  const normalized = normalizeLanguage(requestedLanguage);
  const resolved = normalized === "auto"
    ? detectVoiceLanguage(text, "en")
    : normalized;
  if (Array.isArray(availableLanguages) && availableLanguages.length > 0) {
    if (availableLanguages.includes(resolved)) return resolved;
    if (resolved === "ar" && !availableLanguages.includes("ar")) return "ar";
    if (availableLanguages.includes("en")) return "en";
  }
  return resolved;
}

function mixToMonoFloat32(audioBuffer) {
  const frameCount = audioBuffer.length;
  const channels = audioBuffer.numberOfChannels;
  if (channels <= 1) {
    return new Float32Array(audioBuffer.getChannelData(0));
  }
  const mono = new Float32Array(frameCount);
  for (let ch = 0; ch < channels; ch += 1) {
    const data = audioBuffer.getChannelData(ch);
    for (let i = 0; i < frameCount; i += 1) {
      mono[i] += data[i] / channels;
    }
  }
  return mono;
}

function getAudioContextConstructor() {
  return globalThis.AudioContext || globalThis.webkitAudioContext || null;
}

function safeDurationFromWavOrFallback(apiResult, fallbackSeconds) {
  if (
    apiResult
    && typeof apiResult.duration_seconds === "number"
    && Number.isFinite(apiResult.duration_seconds)
  ) {
    return apiResult.duration_seconds;
  }
  return fallbackSeconds;
}

function resolveBlobFromSynthesizeResult(result) {
  if (typeof Blob !== "undefined" && result instanceof Blob) {
    return result;
  }
  if (result && typeof result === "object") {
    if (typeof Blob !== "undefined" && result.blob instanceof Blob) return result.blob;
    if (typeof Blob !== "undefined" && result.audio instanceof Blob) return result.audio;
  }
  return null;
}

export function createVoiceController({
  api,
  onStateChange = () => {},
  onTranscript = () => {},
  onError = () => {},
  maxAudioBytes = DEFAULT_MAX_AUDIO_BYTES,
  maxAudioSeconds = DEFAULT_MAX_AUDIO_SECONDS,
  minAudioSeconds = MIN_AUDIO_SECONDS,
  targetSampleRate = TARGET_SAMPLE_RATE,
  ttsLanguages = [],
} = {}) {
  let state = {
    status: "stopped",
    recording: false,
    speaking: false,
    muted: false,
    language: "auto",
    errorCode: null,
    errorMessage: "",
    lastBackend: null,
    lastDurationSeconds: 0,
  };

  let disposed = false;
  let generation = 0;
  let mediaStream = null;
  let audioContext = null;
  let sourceNode = null;
  let processorNode = null;
  let mediaRecorder = null;
  let recorderChunks = [];
  let pcmChunks = [];
  let captureSampleRate = targetSampleRate;
  let maxDurationTimer = null;
  let activeAudio = null;
  let activeObjectUrl = null;
  let knownTtsLanguages = Array.isArray(ttsLanguages) ? [...ttsLanguages] : [];

  function emitState(patch) {
    state = { ...state, ...patch };
    if (!disposed) {
      onStateChange({ ...state });
    }
  }

  function emitError(code, explicitMessage) {
    const langForMsg = state.language === "ar" ? "ar" : "en";
    const message = explicitMessage || voiceErrorMessage(code, langForMsg);
    emitState({
      status: "error",
      recording: false,
      speaking: false,
      errorCode: code || "default",
      errorMessage: message,
    });
    if (!disposed) {
      onError({ code: code || "default", message });
    }
  }

  function clearMaxTimer() {
    if (maxDurationTimer !== null) {
      clearTimeout(maxDurationTimer);
      maxDurationTimer = null;
    }
  }

  function revokeActiveUrl() {
    if (activeObjectUrl) {
      try {
        URL.revokeObjectURL(activeObjectUrl);
      } catch {
        // Ignore revoke errors on already-released URLs
      }
      activeObjectUrl = null;
    }
  }

  function stopMediaTracks() {
    if (mediaStream) {
      try {
        mediaStream.getTracks().forEach((track) => track.stop());
      } catch {
        // Ignore track stop errors
      }
      mediaStream = null;
    }
  }

  async function releaseCaptureGraph() {
    clearMaxTimer();
    if (processorNode) {
      try {
        processorNode.onaudioprocess = null;
        processorNode.disconnect();
      } catch {
        // Ignore disconnect errors
      }
      processorNode = null;
    }
    if (sourceNode) {
      try {
        sourceNode.disconnect();
      } catch {
        // Ignore disconnect errors
      }
      sourceNode = null;
    }
    stopMediaTracks();
    if (audioContext && typeof audioContext.close === "function" && audioContext.state !== "closed") {
      try {
        await audioContext.close();
      } catch {
        // Ignore close errors
      }
    }
    audioContext = null;
  }

  function stopSpeaking({ silent = false } = {}) {
    const wasSpeaking = state.speaking || Boolean(activeAudio);
    if (activeAudio) {
      try {
        activeAudio.onended = null;
        activeAudio.onerror = null;
        activeAudio.pause();
        activeAudio.removeAttribute("src");
        activeAudio.load();
      } catch {
        // Ignore cleanup errors
      }
      activeAudio = null;
    }
    revokeActiveUrl();
    if (wasSpeaking && !silent) {
      emitState({
        status: state.recording ? "listening" : "stopped",
        speaking: false,
      });
    } else if (state.speaking) {
      state = { ...state, speaking: false };
    }
  }

  async function encodeAndTranscribe(chunks, inputRate, runGeneration) {
    if (disposed || runGeneration !== generation) return;
    emitState({ status: "transcribing", recording: false, errorCode: null, errorMessage: "" });

    let encoded;
    try {
      encoded = encodePcm16Wav(chunks, inputRate, {
        targetSampleRate,
        maxBytes: maxAudioBytes,
        minSeconds: minAudioSeconds,
        maxSeconds: maxAudioSeconds,
      });
    } catch (err) {
      if (disposed || runGeneration !== generation) return;
      emitError(err?.code || "invalid_audio");
      return;
    }

    if (!api || typeof api.transcribeVoice !== "function") {
      emitError("voice_stt_not_configured");
      return;
    }

    const wavBlob = new Blob([encoded.wavBytes], { type: "audio/wav" });
    try {
      const result = await api.transcribeVoice(wavBlob, state.language);
      if (disposed || runGeneration !== generation) return;

      const text = typeof result?.text === "string"
        ? result.text.trim()
        : typeof result?.transcript === "string"
          ? result.transcript.trim()
          : "";
      const language = typeof result?.language === "string" && result.language.trim()
        ? result.language.trim()
        : detectVoiceLanguage(text, state.language === "ar" ? "ar" : "en");
      const durationSeconds = safeDurationFromWavOrFallback(result, encoded.durationSeconds);
      const backend = typeof result?.backend === "string" ? result.backend : null;

      if (!text) {
        emitError("empty_transcript");
        return;
      }

      emitState({
        status: "stopped",
        recording: false,
        errorCode: null,
        errorMessage: "",
        lastBackend: backend,
        lastDurationSeconds: durationSeconds,
      });

      // Security: transcript is delivered strictly for composer text; NEVER triggers approvals.
      onTranscript({
        text,
        language,
        duration_seconds: durationSeconds,
        backend,
      });
    } catch (err) {
      if (disposed || runGeneration !== generation) return;
      emitError(err?.code || "transcription_failed");
    }
  }

  async function startRecording() {
    if (disposed || state.recording) return false;
    if (!globalThis.navigator?.mediaDevices?.getUserMedia) {
      emitError("mic_unavailable");
      return false;
    }

    stopSpeaking({ silent: true });
    generation += 1;
    const runGeneration = generation;
    pcmChunks = [];
    recorderChunks = [];
    emitState({
      status: "requesting_permission",
      recording: false,
      speaking: false,
      errorCode: null,
      errorMessage: "",
    });

    let stream;
    try {
      try {
        stream = await globalThis.navigator.mediaDevices.getUserMedia({
          audio: {
            channelCount: 1,
            echoCancellation: true,
            noiseSuppression: true,
          },
        });
      } catch (constraintErr) {
        if (constraintErr?.name === "NotAllowedError" || constraintErr?.name === "PermissionDeniedError") {
          throw constraintErr;
        }
        stream = await globalThis.navigator.mediaDevices.getUserMedia({ audio: true });
      }
    } catch (err) {
      if (disposed || runGeneration !== generation) return false;
      const isDenied = err?.name === "NotAllowedError" || err?.name === "PermissionDeniedError";
      emitError(isDenied ? "mic_permission_denied" : "mic_unavailable");
      return false;
    }

    if (disposed || runGeneration !== generation) {
      stream.getTracks().forEach((track) => track.stop());
      return false;
    }

    mediaStream = stream;
    const AudioCtx = getAudioContextConstructor();
    let captureStarted = false;

    if (AudioCtx) {
      try {
        audioContext = new AudioCtx();
        if (typeof audioContext.resume === "function" && audioContext.state === "suspended") {
          await audioContext.resume();
        }
        if (disposed || runGeneration !== generation) {
          await releaseCaptureGraph();
          return false;
        }
        captureSampleRate = audioContext.sampleRate || targetSampleRate;
        if (typeof audioContext.createScriptProcessor === "function") {
          sourceNode = audioContext.createMediaStreamSource(stream);
          processorNode = audioContext.createScriptProcessor(4096, 1, 1);
          processorNode.onaudioprocess = (event) => {
            if (disposed || runGeneration !== generation || !state.recording) return;
            const input = event.inputBuffer.getChannelData(0);
            pcmChunks.push(new Float32Array(input));
          };
          sourceNode.connect(processorNode);
          processorNode.connect(audioContext.destination);
          captureStarted = true;
        }
      } catch {
        await releaseCaptureGraph();
        if (disposed || runGeneration !== generation) {
          return false;
        }
        mediaStream = stream;
        captureStarted = false;
      }
    }

    if (!captureStarted) {
      if (typeof globalThis.MediaRecorder === "undefined") {
        stopMediaTracks();
        emitError("mic_unavailable");
        return false;
      }
      try {
        mediaRecorder = new globalThis.MediaRecorder(stream);
        mediaRecorder.addEventListener("dataavailable", (event) => {
          if (event.data && event.data.size > 0) recorderChunks.push(event.data);
        });
        mediaRecorder.start();
        captureStarted = true;
      } catch {
        stopMediaTracks();
        mediaRecorder = null;
        emitError("mic_unavailable");
        return false;
      }
    }

    emitState({ status: "listening", recording: true, errorCode: null, errorMessage: "" });

    clearMaxTimer();
    maxDurationTimer = setTimeout(() => {
      if (state.recording && runGeneration === generation) {
        stopRecording();
      }
    }, Math.max(1000, Math.floor(maxAudioSeconds * 1000)));

    return true;
  }

  async function stopRecording({ discard = false } = {}) {
    if (disposed) return;
    if (discard) {
      generation += 1;
      clearMaxTimer();
      const recorder = mediaRecorder;
      mediaRecorder = null;
      if (recorder && recorder.state !== "inactive") {
        try {
          recorder.stop();
        } catch {
          // Ignore stop errors while discarding capture
        }
      }
      recorderChunks = [];
      pcmChunks = [];
      await releaseCaptureGraph();
      emitState({ status: "stopped", recording: false, errorCode: null, errorMessage: "" });
      return;
    }
    if (!state.recording) return;
    const runGeneration = generation;
    clearMaxTimer();

    if (mediaRecorder && mediaRecorder.state !== "inactive") {
      const recorder = mediaRecorder;
      mediaRecorder = null;
      const recordedBlob = await new Promise((resolve) => {
        const handleStop = () => {
          const mime = recorder.mimeType || "audio/webm";
          resolve(new Blob(recorderChunks, { type: mime }));
        };
        recorder.addEventListener("stop", handleStop, { once: true });
        try {
          recorder.stop();
        } catch {
          resolve(new Blob(recorderChunks, { type: "audio/webm" }));
        }
      });
      stopMediaTracks();
      recorderChunks = [];

      const AudioCtx = getAudioContextConstructor();
      if (!AudioCtx) {
        emitError("invalid_audio");
        return;
      }
      let decodeCtx = null;
      try {
        decodeCtx = new AudioCtx();
        const arrayBuf = await recordedBlob.arrayBuffer();
        const decoded = await decodeCtx.decodeAudioData(arrayBuf);
        const mono = mixToMonoFloat32(decoded);
        await encodeAndTranscribe([mono], decoded.sampleRate, runGeneration);
      } catch {
        emitError("invalid_audio");
      } finally {
        if (decodeCtx && typeof decodeCtx.close === "function") {
          await decodeCtx.close().catch(() => {});
        }
      }
      return;
    }

    const capturedChunks = pcmChunks;
    const inputRate = captureSampleRate;
    pcmChunks = [];
    emitState({ recording: false });
    await releaseCaptureGraph();
    await encodeAndTranscribe(capturedChunks, inputRate, runGeneration);
  }

  async function speak(text, language) {
    if (disposed || state.muted) return false;
    const cleaned = typeof text === "string" ? text.trim() : "";
    if (!cleaned) return false;

    if (!api || typeof api.synthesizeVoice !== "function") {
      emitError("voice_tts_not_configured");
      return false;
    }

    stopSpeaking({ silent: true });
    generation += 1;
    const runGeneration = generation;
    const requested = language !== undefined ? language : state.language;
    const resolvedLang = selectTtsLanguage(requested, cleaned, knownTtsLanguages);
    const unavailableCode = knownTtsLanguages.length > 0
      ? voiceLanguageUnavailableError({ ttsLanguages: knownTtsLanguages }, resolvedLang)
      : null;
    if (unavailableCode) {
      emitError(unavailableCode);
      return false;
    }

    emitState({ status: "speaking", speaking: true, errorCode: null, errorMessage: "" });

    try {
      const response = await api.synthesizeVoice({ text: cleaned, language: resolvedLang });
      if (disposed || runGeneration !== generation || state.muted) {
        if (!disposed && state.speaking) emitState({ status: "stopped", speaking: false });
        return false;
      }

      const wavBlob = resolveBlobFromSynthesizeResult(response);
      if (!wavBlob || wavBlob.size === 0) {
        emitError("synthesis_failed");
        return false;
      }

      const objectUrl = URL.createObjectURL(wavBlob);
      activeObjectUrl = objectUrl;
      const audio = typeof globalThis.Audio === "function"
        ? new globalThis.Audio(objectUrl)
        : globalThis.document?.createElement?.("audio");

      if (!audio) {
        revokeActiveUrl();
        emitError("playback_failed");
        return false;
      }

      activeAudio = audio;
      if (!audio.src) audio.src = objectUrl;

      audio.onended = () => {
        if (activeAudio !== audio) return;
        activeAudio = null;
        revokeActiveUrl();
        if (!disposed && runGeneration === generation) {
          emitState({ status: state.recording ? "listening" : "stopped", speaking: false });
        }
      };
      audio.onerror = () => {
        if (activeAudio !== audio) return;
        activeAudio = null;
        revokeActiveUrl();
        if (!disposed && runGeneration === generation) {
          emitError("playback_failed");
        }
      };

      const playPromise = audio.play();
      if (playPromise && typeof playPromise.catch === "function") {
        await playPromise;
      }
      return true;
    } catch (err) {
      if (disposed || runGeneration !== generation) return false;
      revokeActiveUrl();
      activeAudio = null;
      emitError(err?.code || "synthesis_failed");
      return false;
    }
  }

  function setMuted(muted) {
    const nextMuted = Boolean(muted);
    state = { ...state, muted: nextMuted };
    if (nextMuted && (state.speaking || activeAudio)) {
      stopSpeaking({ silent: true });
      emitState({ status: state.recording ? "listening" : "stopped", speaking: false, muted: true });
      return;
    }
    emitState({ muted: nextMuted });
  }

  function setLanguage(language) {
    emitState({ language: normalizeLanguage(language) });
  }

  function setTtsLanguages(languages) {
    knownTtsLanguages = Array.isArray(languages)
      ? languages.filter((item) => typeof item === "string")
      : [];
  }

  function getState() {
    return { ...state };
  }

  function dispose() {
    if (disposed) return;
    disposed = true;
    generation += 1;
    clearMaxTimer();
    stopSpeaking({ silent: true });
    if (mediaRecorder) {
      try {
        if (mediaRecorder.state !== "inactive") mediaRecorder.stop();
      } catch {
        // Ignore stop errors during teardown
      }
      mediaRecorder = null;
    }
    recorderChunks = [];
    pcmChunks = [];
    releaseCaptureGraph().catch(() => {});
  }

  return {
    startRecording,
    stopRecording,
    speak,
    stopSpeaking,
    setMuted,
    setLanguage,
    setTtsLanguages,
    getState,
    dispose,
  };
}
