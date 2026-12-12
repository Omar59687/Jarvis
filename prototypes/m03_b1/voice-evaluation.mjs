const PARTITIONS = new Set(["development", "held_out"]);
const SAMPLE_KINDS = new Set(["positive", "negative"]);
const FAILURE_CATEGORIES = new Set([
  "empty_transcript",
  "invalid_audio",
  "mic_unavailable",
  "mic_permission_denied",
  "transcription_timeout",
  "stt_model_unavailable",
  "transcription_failed",
  "voice_in_progress",
  "rate_limited",
  "authentication_required",
  "csrf_rejected",
]);

function normalizePhrase(value) {
  return (String(value ?? "").toLowerCase().match(/[a-z0-9]+/g) || []).join(" ");
}

function finiteNonNegative(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? value
    : null;
}

export function createVoiceEvaluationSample({
  partition,
  kind,
  designId = "current",
  expected,
  transcript = "",
  failureCategory = null,
  latencyMs = null,
  resources = {},
}) {
  if (!PARTITIONS.has(partition)) throw new TypeError("invalid voice evaluation partition");
  if (!SAMPLE_KINDS.has(kind)) throw new TypeError("invalid voice evaluation sample kind");
  if (typeof designId !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(designId)) {
    throw new TypeError("invalid voice evaluation design ID");
  }
  if (typeof expected !== "string" || !normalizePhrase(expected)) {
    throw new TypeError("expected phrase is required");
  }

  const safeTranscript = typeof transcript === "string" ? transcript.trim() : "";
  const safeFailure = failureCategory
    ? (FAILURE_CATEGORIES.has(failureCategory) ? failureCategory : "transcription_failed")
    : null;
  const exactMatch = !safeFailure && Boolean(safeTranscript)
    && normalizePhrase(expected) === normalizePhrase(safeTranscript);
  const outcome = safeFailure || (!safeTranscript
    ? "empty_transcript"
    : kind === "negative"
      ? (exactMatch ? "false_accept" : "rejected")
      : (exactMatch ? "exact_match" : "mismatch"));

  return {
    partition,
    kind,
    designId,
    expected: expected.trim(),
    transcript: safeTranscript,
    outcome,
    latencyMs: finiteNonNegative(latencyMs),
    resources: {
      ramUsedBytes: finiteNonNegative(resources.ramUsedBytes),
      vramUsedBytes: finiteNonNegative(resources.vramUsedBytes),
    },
  };
}

function percentile(sortedValues, fraction) {
  if (!sortedValues.length) return null;
  return sortedValues[Math.max(0, Math.ceil(fraction * sortedValues.length) - 1)];
}

function median(sortedValues) {
  if (!sortedValues.length) return null;
  const middle = Math.floor(sortedValues.length / 2);
  return sortedValues.length % 2
    ? sortedValues[middle]
    : (sortedValues[middle - 1] + sortedValues[middle]) / 2;
}

function summarizePartition(samples) {
  const positives = samples.filter((sample) => sample.kind === "positive");
  const negatives = samples.filter((sample) => sample.kind === "negative");
  const latencies = samples
    .map((sample) => sample.latencyMs)
    .filter((value) => value !== null)
    .sort((a, b) => a - b);
  const ram = samples.map((sample) => sample.resources.ramUsedBytes)
    .filter((value) => value !== null);
  const vram = samples.map((sample) => sample.resources.vramUsedBytes)
    .filter((value) => value !== null);
  const failures = {};

  for (const sample of samples) {
    if (["exact_match", "rejected", "false_accept"].includes(sample.outcome)) continue;
    failures[sample.outcome] = (failures[sample.outcome] || 0) + 1;
  }

  const successes = positives.filter((sample) => sample.outcome === "exact_match").length;
  return {
    samples: samples.length,
    positiveSamples: positives.length,
    exactPhraseSuccesses: successes,
    exactPhraseSuccessRate: positives.length ? successes / positives.length : null,
    negativeSamples: negatives.length,
    falseAccepts: negatives.filter((sample) => sample.outcome === "false_accept").length,
    failures,
    latencyMs: {
      median: median(latencies),
      p95: percentile(latencies, 0.95),
    },
    resources: {
      maxRamUsedBytes: ram.length ? Math.max(...ram) : null,
      maxVramUsedBytes: vram.length ? Math.max(...vram) : null,
    },
  };
}

export function summarizeVoiceEvaluation(samples) {
  if (!Array.isArray(samples)) throw new TypeError("voice evaluation samples must be an array");
  return {
    development: summarizePartition(samples.filter((sample) => sample.partition === "development")),
    held_out: summarizePartition(samples.filter((sample) => sample.partition === "held_out")),
  };
}

export function buildVoiceEvaluationReport(samples, {
  includeTranscripts = false,
  exportedAt = new Date().toISOString(),
} = {}) {
  if (!Array.isArray(samples)) throw new TypeError("voice evaluation samples must be an array");
  return {
    format: "jarvis-m12e-voice-evaluation-v1",
    exported_at: exportedAt,
    summary: summarizeVoiceEvaluation(samples),
    samples: samples.map((sample) => ({
      partition: sample.partition,
      kind: sample.kind,
      designId: sample.designId,
      expected: sample.expected,
      transcript: includeTranscripts ? sample.transcript : "",
      outcome: sample.outcome,
      latencyMs: sample.latencyMs,
      resources: { ...sample.resources },
    })),
  };
}
