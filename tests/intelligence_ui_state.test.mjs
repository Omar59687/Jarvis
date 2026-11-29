import test from "node:test";
import assert from "node:assert/strict";
import {
  applyIntelligenceStatus,
  applyTurnIntelligence,
  beginIntelligenceLoad,
  clearIntelligenceState,
  createIntelligenceState,
  formatBytesGiB,
  formatLifecycleLabel,
} from "../prototypes/m03_b1/intelligence-ui-state.mjs";

test("generation fencing ignores stale intelligence status responses", () => {
  const state = createIntelligenceState();
  const g1 = beginIntelligenceLoad(state);
  const g2 = beginIntelligenceLoad(state);
  assert.equal(applyIntelligenceStatus(state, g1, {
    configured_model: "qwen3.5-4b",
    lifecycle: { state: "ready", active_model: "qwen3.5-4b" },
  }), false);
  assert.equal(applyIntelligenceStatus(state, g2, {
    configured_model: "qwen3.5-4b",
    lifecycle: {
      state: "ready",
      active_model: "qwen3.5-4b",
      auto_switch_enabled: false,
      machine_wide_exclusivity_enforceable: false,
      installed_models: [{ model_id: "qwen3.5-4b", state: "loaded" }],
      telemetry: { ram_telemetry_available: true, ram_used_bytes: 8 * (1024 ** 3), ram_total_bytes: 16 * (1024 ** 3), vram_telemetry_available: false },
    },
  }), true);
  assert.equal(state.activeModel, "qwen3.5-4b");
  assert.equal(state.lifecycleState, "ready");
  assert.equal(state.autoSwitchEnabled, false);
  assert.equal(state.machineWideExclusivityEnforceable, false);
});

test("logout clears intelligence state and invalidates pending loads", () => {
  const state = createIntelligenceState();
  const gen = beginIntelligenceLoad(state);
  clearIntelligenceState(state);
  assert.equal(applyIntelligenceStatus(state, gen, {
    configured_model: "qwen3.5-4b",
    lifecycle: { state: "ready", active_model: "qwen3.5-4b" },
  }), false);
  assert.equal(state.activeModel, null);
  assert.equal(state.loaded, false);
});

test("turn intelligence updates classification, budget, validation, and uncertainty", () => {
  const state = createIntelligenceState();
  applyTurnIntelligence(state, {
    task_classification: { category: "python_debugging", complexity: "moderate" },
    validation_status: "needs_review",
    evidence_quality: "partial",
    uncertainty: ["Static AST only; not executed."],
    inference_budget: { used_calls: 2, max_calls: 3 },
  });
  assert.equal(state.lastClassification.category, "python_debugging");
  assert.equal(state.lastValidationStatus, "needs_review");
  assert.equal(state.inferenceBudget.used_calls, 2);
  assert.equal(state.lastUncertainty.length, 1);
});

test("bilingual formatting handles Arabic, English, and unavailable telemetry", () => {
  assert.equal(formatBytesGiB(null, "en"), "Unavailable");
  assert.equal(formatBytesGiB(null, "ar"), "غير متوفر");
  assert.equal(formatBytesGiB(2 * (1024 ** 3), "en"), "2.00 GiB");
  assert.match(formatLifecycleLabel("external_conflict", "en"), /External/i);
  assert.match(formatLifecycleLabel("external_conflict", "ar"), /تعارض/);
});
