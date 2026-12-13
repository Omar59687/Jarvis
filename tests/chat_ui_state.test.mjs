import test from "node:test";
import assert from "node:assert/strict";
import {
  chatInputPlaceholder,
  conversationChatPayload,
  parseIntentResponse,
  memoryProposalPayload,
  memoryProposalError,
} from "../prototypes/m03_b1/chat-ui-state.mjs";

test("chat placeholder follows pairing, general chat, workspace, and Arabic state", () => {
  assert.match(chatInputPlaceholder({ authenticated: false, workspaceId: null, language: "en" }), /Pair this browser/);
  assert.match(chatInputPlaceholder({ authenticated: true, workspaceId: null, language: "en" }), /general question/);
  assert.match(chatInputPlaceholder({ authenticated: true, workspaceId: "ws-a", language: "en" }), /general question/);
  assert.match(chatInputPlaceholder({
    authenticated: true, workspaceId: "ws-a", mode: "evidence", language: "en",
  }), /selected workspace/);
  assert.match(chatInputPlaceholder({
    authenticated: true, workspaceId: "ws-a", mode: "evidence", language: "ar",
  }), /مساحة العمل/);
  assert.match(chatInputPlaceholder({
    authenticated: true, workspaceId: null, mode: "evidence", language: "en",
  }), /Select an authorized workspace/);
  assert.match(chatInputPlaceholder({ authenticated: true, workspaceId: "ws-a", language: "ar" }), /سؤالًا عامًا/);
});

test("conversation payload explicitly binds selected mode for typed and voice chat", () => {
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
    message: "What did my notes say?",
    mode: "evidence",
    voiceMode: true,
  }), { message: "What did my notes say?", mode: "evidence", voice_mode: true });
});

test("tool response accepts only a valid digest-bound folder preview for click review", () => {
  const intent = {
    schema_version: 1,
    intent: "action",
    tool: "personal.folder.create_preview",
    arguments: { root_id: "a".repeat(32), relative_path: "reports/new" },
    clarification: null,
  };
  const response = {
    reply: "Nothing has been created.",
    intent_proposal: intent,
    tool_proposal: { ...intent, status: "approval_required" },
    action_preview: {
      preview: {
        id: "b".repeat(32), kind: "file", state: "pending",
        sha256: "c".repeat(64),
        request: JSON.stringify({
          root_id: intent.arguments.root_id,
          relative_path: intent.arguments.relative_path,
          operation: "mkdir",
          before_exists: false,
          before_sha256: null,
          before_content: null,
          after_content: null,
        }),
      },
      file_preview: {
        root_id: intent.arguments.root_id,
        relative_path: intent.arguments.relative_path,
        operation: "mkdir",
      },
    },
  };
  const parsed = parseIntentResponse(response);
  assert.equal(parsed.toolProposal.status, "approval_required");
  assert.equal(parsed.actionPreview.preview.id, "b".repeat(32));

  const mutationBeforeApproval = structuredClone(response);
  mutationBeforeApproval.action_preview.file_preview.operation = "rmdir";
  assert.equal(parseIntentResponse(mutationBeforeApproval), null);
  assert.deepEqual(parseIntentResponse({ reply: "Conversational answer." }), {
    proposal: null, toolProposal: null, actionPreview: null,
  });
});

test("clarification proposal is rendered without a tool result or action preview", () => {
  const proposal = {
    schema_version: 1,
    intent: "information_retrieval",
    tool: null,
    arguments: {},
    clarification: "Which authorized project do you mean?",
  };
  const parsed = parseIntentResponse({
    reply: proposal.clarification,
    intent_proposal: proposal,
    tool_proposal: { ...proposal, status: "clarification_required" },
  });
  assert.equal(parsed.proposal.clarification, proposal.clarification);
  assert.equal(parsed.actionPreview, null);

  const cancelledProposal = {
    schema_version: 1,
    intent: "action",
    tool: null,
    arguments: {},
    clarification: null,
  };
  const parsedCancelled = parseIntentResponse({
    reply: "Cancelled. No action preview was prepared.",
    intent_proposal: cancelledProposal,
    tool_proposal: { ...cancelledProposal, status: "cancelled" },
  });
  assert.equal(parsedCancelled.toolProposal.status, "cancelled");
  assert.equal(parsedCancelled.actionPreview, null);
  assert.equal(parseIntentResponse({
    reply: "Cancelled.",
    intent_proposal: cancelledProposal,
    tool_proposal: { ...cancelledProposal, status: "cancelled" },
    tool_result: { unexpected: true },
  }), null);
});

test("memory proposal payload sends the exact selected D label and evidence handle", () => {
  assert.deepEqual(memoryProposalPayload({
    content: "Atlas Lantern launches April 12, 2031.",
    userAuthored: false,
    workspaceId: "ws-atlas-acceptance",
    evidenceRequestId: "opaque-handle",
    citationLabels: ["D1"],
  }), {
    content: "Atlas Lantern launches April 12, 2031.",
    user_authored: false,
    expected_workspace_id: "ws-atlas-acceptance",
    evidence_request_id: "opaque-handle",
    citation_labels: ["D1"],
  });
  assert.equal(memoryProposalPayload({
    content: "My note.", userAuthored: true, workspaceId: "ws-a",
    evidenceRequestId: "ignored", citationLabels: ["D1"],
  }).evidence_request_id, undefined);
});

test("memory proposal errors are actionable and localized", () => {
  assert.match(memoryProposalError("authentication_required", "en"), /Pair this browser/);
  assert.match(memoryProposalError("evidence_request_expired", "ar"), /انتهت صلاحية/);
  assert.match(memoryProposalError("evidence_source_changed", "en"), /Ask Jarvis again/);
  assert.equal(memoryProposalError("unknown_internal_error", "en"), null);
});
