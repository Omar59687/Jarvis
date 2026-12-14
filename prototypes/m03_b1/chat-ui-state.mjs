export function chatInputPlaceholder({ authenticated, workspaceId, mode = "general", language }) {
  const locale = language === "ar" ? "ar" : "en";
  if (!authenticated) {
    return locale === "ar"
      ? "اربط هذا المتصفح لبدء دردشة محلية"
      : "Pair this browser to start a local chat";
  }
  if (mode === "evidence" && !workspaceId) {
    return locale === "ar"
      ? "اختر مساحة عمل مصرحًا بها لأسئلة المعرفة"
      : "Select an authorized workspace for knowledge questions";
  }
  if (workspaceId && mode === "evidence") {
    return locale === "ar"
      ? "اسأل عن أدلة مساحة العمل المحددة"
      : "Ask about evidence in the selected workspace";
  }
  return locale === "ar"
    ? "اسأل جارفس سؤالًا عامًا"
    : "Ask Jarvis a general question";
}

export function conversationChatPayload({ message, mode, voiceMode = false }) {
  if (mode !== "general" && mode !== "evidence") {
    throw new TypeError("conversation chat mode must be general or evidence");
  }
  return {
    message,
    mode,
    ...(voiceMode ? { voice_mode: true } : {}),
  };
}

export function parseIntentResponse(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const proposal = value.intent_proposal;
  const toolProposal = value.tool_proposal;
  const actionPreview = value.action_preview;
  if (proposal === undefined && toolProposal === undefined && actionPreview === undefined) {
    return { proposal: null, toolProposal: null, actionPreview: null };
  }
  const proposalKeys = ["arguments", "clarification", "intent", "schema_version", "tool"];
  if (!proposal || typeof proposal !== "object" || Array.isArray(proposal)
      || Object.keys(proposal).sort().join(",") !== proposalKeys.join(",")
      || proposal.schema_version !== 1
      || !["conversation", "information_retrieval", "planning", "action", "workflow"].includes(proposal.intent)
      || !(proposal.tool === null || [
        "workspace.current", "project.list", "project.get", "repository.analyze", "mission.plan",
        "personal.folder.create_preview", "workflow.run",
      ].includes(proposal.tool))
      || !proposal.arguments || typeof proposal.arguments !== "object"
      || Array.isArray(proposal.arguments)
      || !(proposal.clarification === null
        || (typeof proposal.clarification === "string"
          && proposal.clarification.trim().length > 0
          && proposal.clarification.length <= 500))) {
    return null;
  }
  const toolKeys = ["arguments", "clarification", "intent", "schema_version", "status", "tool"];
  const proposalArgumentKeys = Object.keys(proposal.arguments).sort();
  const toolArgumentsObject = toolProposal && toolProposal.arguments
    && typeof toolProposal.arguments === "object"
    && !Array.isArray(toolProposal.arguments)
  const toolArgumentKeys = toolArgumentsObject ? Object.keys(toolProposal.arguments).sort() : [];
  const argumentsMatch = Boolean(toolArgumentsObject)
    && proposalArgumentKeys.length === toolArgumentKeys.length
    && proposalArgumentKeys.every((key, index) =>
      key === toolArgumentKeys[index]
      && proposal.arguments[key] === toolProposal.arguments[key]);
  if (!toolProposal || typeof toolProposal !== "object" || Array.isArray(toolProposal)
      || Object.keys(toolProposal).sort().join(",") !== toolKeys.join(",")
      || toolProposal.schema_version !== proposal.schema_version
      || toolProposal.intent !== proposal.intent || toolProposal.tool !== proposal.tool
      || !argumentsMatch
      || toolProposal.clarification !== proposal.clarification
      || !["executed_read_only", "proposal_only", "approval_required",
        "clarification_required", "cancelled", "workflow_dispatched"].includes(toolProposal.status)) {
    return null;
  }
  if (toolProposal.status === "clarification_required") {
    if (proposal.tool !== null || proposal.intent === "conversation"
        || proposal.clarification === null || actionPreview !== undefined
        || value.tool_result !== undefined) return null;
    return { proposal, toolProposal, actionPreview: null };
  }
  if (toolProposal.status === "cancelled") {
    if (proposal.tool !== null || proposal.intent === "conversation"
        || proposal.clarification !== null || actionPreview !== undefined
        || value.tool_result !== undefined) return null;
    return { proposal, toolProposal, actionPreview: null };
  }
  if (proposal.intent === "conversation") return null;
  if (proposal.tool === "personal.folder.create_preview") {
    if (toolProposal.status !== "approval_required"
        || !actionPreview || typeof actionPreview !== "object" || Array.isArray(actionPreview)
        || Object.keys(actionPreview).sort().join(",") !== "file_preview,preview") {
      return null;
    }
    const preview = actionPreview.preview;
    const file = actionPreview.file_preview;
    if (!preview || typeof preview !== "object" || preview.kind !== "file"
        || preview.state !== "pending" || !/^[0-9a-f]{32}$/.test(preview.id || "")
        || !/^[0-9a-f]{64}$/.test(preview.sha256 || "")
        || typeof preview.request !== "string"
        || !file || typeof file !== "object" || file.operation !== "mkdir"
        || file.root_id !== proposal.arguments.root_id
        || file.relative_path !== proposal.arguments.relative_path) {
      return null;
    }
    let request;
    try {
      request = JSON.parse(preview.request);
    } catch (_error) {
      return null;
    }
    const requestKeys = [
      "after_content", "before_content", "before_exists", "before_sha256",
      "operation", "relative_path", "root_id",
    ];
    if (!request || request.operation !== "mkdir"
        || request.root_id !== proposal.arguments.root_id
        || request.relative_path !== proposal.arguments.relative_path
        || request.before_exists !== false || request.before_sha256 !== null
        || request.before_content !== null || request.after_content !== null
        || Object.keys(request).sort().join(",") !== requestKeys.join(",")) {
      return null;
    }
    return { proposal, toolProposal, actionPreview };
  }
  if (proposal.tool === "workflow.run") {
    if (toolProposal.status !== "workflow_dispatched" || actionPreview !== undefined
        || !value.workflow || typeof value.workflow !== "object" || Array.isArray(value.workflow)
        || typeof value.workflow.id !== "string" || !Array.isArray(value.workflow.steps)) {
      return null;
    }
    return { proposal, toolProposal, actionPreview: null, workflow: value.workflow };
  }
  if (actionPreview !== undefined || toolProposal.status === "approval_required") return null;
  if (proposal.tool === "mission.plan") {
    if (toolProposal.status !== "proposal_only" || !value.tool_result) return null;
  } else if (toolProposal.status !== "executed_read_only" || !value.tool_result) {
    return null;
  }
  return { proposal, toolProposal, actionPreview: null };
}

export function memoryProposalPayload({ content, userAuthored, workspaceId, evidenceRequestId, citationLabels }) {
  return {
    content,
    user_authored: userAuthored,
    expected_workspace_id: workspaceId,
    ...(userAuthored ? {} : {
      evidence_request_id: evidenceRequestId,
      citation_labels: [...citationLabels],
    }),
  };
}

export function memoryProposalError(code, language) {
  const messages = {
    authentication_required: ["Your local session expired. Pair this browser with Jarvis again.", "انتهت جلستك المحلية. أعد ربط هذا المتصفح بجارفس."],
    evidence_request_expired: ["These citations expired. Ask Jarvis again to generate fresh citations.", "انتهت صلاحية هذه الاستشهادات. اسأل جارفس مجددًا لإنشاء استشهادات جديدة."],
    evidence_source_changed: ["The source changed after this answer. Ask Jarvis again before proposing a memory.", "تغيّر المصدر بعد هذه الإجابة. اسأل جارفس مجددًا قبل اقتراح ذاكرة."],
    evidence_selection_required: ["Select an active document citation or mark this as your own note.", "اختر استشهادًا من مستند نشط أو حدّد أنها ملاحظتك الشخصية."],
    evidence_selection_invalid: ["Choose active document citations from the latest answer.", "اختر استشهادات مستندات نشطة من أحدث إجابة."],
    workspace_selection_changed: ["The workspace changed. Select it again and retry your proposal.", "تغيّرت مساحة العمل. اخترها مجددًا ثم أعد إرسال المقترح."],
    write_permission_required: ["Memory creation is not authorized in this workspace.", "إنشاء الذاكرة غير مصرح به في مساحة العمل هذه."],
    candidate_changed: ["The candidate changed. Reopen the latest review snapshot.", "تغيّر المقترح. أعد فتح أحدث نسخة للمراجعة."],
    csrf_rejected: ["The local session check failed. Reload and pair again if needed.", "فشل التحقق من الجلسة المحلية. أعد التحميل والربط إذا لزم الأمر."],
    memory_service_unavailable: ["The memory service is temporarily unavailable. Try again shortly.", "خدمة الذاكرة غير متاحة مؤقتًا. حاول مجددًا بعد قليل."],
  };
  const value = messages[code];
  return value ? value[language === "ar" ? 1 : 0] : null;
}
