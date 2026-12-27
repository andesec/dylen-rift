import { Channel, invoke } from "@tauri-apps/api/core";
import type {
  AiCall,
  AiConnection,
  AiTotals,
  AppSettings,
  ApprovedDispatch,
  Asset,
  AssetCounts,
  AssetKind,
  AuditEntry,
  CapabilityTier,
  ChatThread,
  ChatTurn,
  ContainerProvisionStatus,
  CreateEngagementInput,
  Engagement,
  FirewallSelfTestReport,
  LaunchLabResponse,
  Mention,
  OwnModelFacts,
  PendingApproval,
  PermissionDecision,
  PermissionGrant,
  PlanCheck,
  PlanCheckStatus,
  PracticeLabRecord,
  PrepareToolRunResult,
  RuntimeDiscoveryStatus,
  SaveAiConnectionInput,
  ScopeCheckResult,
  ScopePolicy,
  SecretKind,
  TerminalCommandBlock,
  TerminalEventPayload,
  TerminalSessionRecord,
  ThinkingLevel,
  ToolInventoryItem,
  UploadWorkspaceFileResult,
  VaultBackendStatus,
  VaultSecretMeta,
} from "./types";

/**
 * Formats backend errors into calm, plain-English messages for the UI
 * while preserving full diagnostics in console.error.
 */
export function toUserError(err: unknown, fallback: string): string {
  console.error("[Dylen Rift]", err);
  if (typeof err === "string" && err.trim().length > 0 && !err.includes("stack backtrace")) {
    return err;
  }
  if (err && typeof err === "object" && "message" in err) {
    const msg = String((err as { message: unknown }).message);
    if (msg.trim().length > 0 && !msg.includes("stack backtrace")) {
      return msg;
    }
  }
  return fallback;
}

/**
 * Raw binary channel helper paired with Rust `Channel<InvokeResponseBody>`
 * (`InvokeResponseBody::Raw`) so binary streams arrive as native ArrayBuffers.
 */
export function createBinaryChannel(
  onChunk: (bytes: Uint8Array) => void,
): Channel<ArrayBuffer> {
  const channel = new Channel<ArrayBuffer>();
  channel.onmessage = (buf: ArrayBuffer) => {
    onChunk(new Uint8Array(buf));
  };
  return channel;
}

export const api = {
  getSettings(): Promise<AppSettings> {
    return invoke<AppSettings>("get_settings");
  },

  saveSettings(settings: AppSettings): Promise<AppSettings> {
    return invoke<AppSettings>("save_settings", { settings });
  },

  getVaultStatus(): Promise<VaultBackendStatus> {
    return invoke<VaultBackendStatus>("get_vault_status");
  },

  discoverRuntime(socketOverride?: string | null): Promise<RuntimeDiscoveryStatus> {
    return invoke<RuntimeDiscoveryStatus>("discover_runtime", {
      socketOverride: socketOverride ?? null,
    });
  },

  /* --- AI connections --- */

  listAiConnections(): Promise<AiConnection[]> {
    return invoke<AiConnection[]>("list_ai_connections");
  },

  /** Loads the server's models first, and saves nothing when that fails. */
  saveAiConnection(input: SaveAiConnectionInput): Promise<AiConnection[]> {
    return invoke<AiConnection[]>("save_ai_connection", { input });
  },

  reloadAiModels(connectionId: string): Promise<AiConnection[]> {
    return invoke<AiConnection[]>("reload_ai_models", { connectionId });
  },

  deleteAiConnection(connectionId: string): Promise<AiConnection[]> {
    return invoke<AiConnection[]>("delete_ai_connection", { connectionId });
  },

  setAiModelChosen(
    connectionId: string,
    modelId: string,
    chosen: boolean,
  ): Promise<AiConnection[]> {
    return invoke<AiConnection[]>("set_ai_model_chosen", { connectionId, modelId, chosen });
  },

  setDefaultAiModel(connectionId: string, modelId: string): Promise<AiConnection[]> {
    return invoke<AiConnection[]>("set_default_ai_model", { connectionId, modelId });
  },

  setOwnModelFacts(
    connectionId: string,
    modelId: string,
    own: OwnModelFacts,
  ): Promise<AiConnection[]> {
    return invoke<AiConnection[]>("set_own_model_facts", { connectionId, modelId, own });
  },

  /* --- Chat --- */

  listChatThreads(engagementId: string): Promise<ChatThread[]> {
    return invoke<ChatThread[]>("list_chat_threads", { engagementId });
  },

  getChatTurns(threadId: string): Promise<ChatTurn[]> {
    return invoke<ChatTurn[]>("get_chat_turns", { threadId });
  },

  /** Adds a message and starts the answer, which arrives as `chat-event`s. */
  sendChatMessage(input: {
    engagementId: string;
    threadId: string | null;
    messageId: string;
    text: string;
    mentions: Mention[];
    connectionId: string;
    modelId: string;
    level: ThinkingLevel | null;
  }): Promise<{ thread: ChatThread; turn: ChatTurn }> {
    return invoke("send_chat_message", { input });
  },

  retryChatAnswer(params: {
    threadId: string;
    connectionId: string;
    modelId: string;
    level: ThinkingLevel | null;
  }): Promise<ChatTurn[]> {
    return invoke<ChatTurn[]>("retry_chat_answer", params);
  },

  stopChatAnswer(threadId: string): Promise<void> {
    return invoke<void>("stop_chat_answer", { threadId });
  },

  forkChatThread(threadId: string, turnId: string): Promise<ChatThread> {
    return invoke<ChatThread>("fork_chat_thread", { threadId, turnId });
  },

  deleteChatThread(threadId: string): Promise<void> {
    return invoke<void>("delete_chat_thread", { threadId });
  },

  unlockSavedLogins(engagementId: string): Promise<void> {
    return invoke<void>("unlock_saved_logins", { engagementId });
  },

  openLink(url: string): Promise<void> {
    return invoke<void>("open_link", { url });
  },

  listAiCalls(engagementId: string, limit: number): Promise<AiCall[]> {
    return invoke<AiCall[]>("list_ai_calls", { engagementId, limit });
  },

  getAiTotals(engagementId: string): Promise<AiTotals> {
    return invoke<AiTotals>("get_ai_totals", { engagementId });
  },

  listEngagements(): Promise<Engagement[]> {
    return invoke<Engagement[]>("list_engagements");
  },

  createEngagement(input: CreateEngagementInput): Promise<Engagement> {
    return invoke<Engagement>("create_engagement", { input });
  },

  updateEngagementScope(
    engagementId: string,
    scope: ScopePolicy,
    containerMode: Engagement["containerMode"],
  ): Promise<Engagement> {
    return invoke<Engagement>("update_engagement_scope", {
      engagementId,
      scope,
      containerMode,
    });
  },

  deleteEngagement(engagementId: string): Promise<void> {
    return invoke<void>("delete_engagement", { engagementId });
  },

  provisionEngagementContainer(
    engagementId: string,
    onProgress?: (line: string) => void,
  ): Promise<ContainerProvisionStatus> {
    const decoder = new TextDecoder();
    const progressChannel = createBinaryChannel((bytes) => {
      if (onProgress) {
        onProgress(decoder.decode(bytes));
      }
    });
    return invoke<ContainerProvisionStatus>("provision_engagement_container", {
      engagementId,
      progressChannel,
    });
  },

  getContainerStatus(engagementId: string): Promise<ContainerProvisionStatus> {
    return invoke<ContainerProvisionStatus>("get_container_status", {
      engagementId,
    });
  },

  runFirewallSelfTest(engagementId: string): Promise<FirewallSelfTestReport> {
    return invoke<FirewallSelfTestReport>("run_firewall_self_test", {
      engagementId,
    });
  },

  listVaultSecrets(engagementId: string): Promise<VaultSecretMeta[]> {
    return invoke<VaultSecretMeta[]>("list_vault_secrets", { engagementId });
  },

  addVaultSecret(params: {
    engagementId: string;
    label: string;
    username: string;
    secret: string;
    kind: SecretKind;
    notes: string;
  }): Promise<VaultSecretMeta> {
    return invoke<VaultSecretMeta>("add_vault_secret", params);
  },

  revealVaultSecret(engagementId: string, secretId: string): Promise<string> {
    return invoke<string>("reveal_vault_secret", { engagementId, secretId });
  },

  deleteVaultSecret(engagementId: string, secretId: string): Promise<void> {
    return invoke<void>("delete_vault_secret", { engagementId, secretId });
  },

  listGrants(engagementId: string): Promise<PermissionGrant[]> {
    return invoke<PermissionGrant[]>("list_grants", { engagementId });
  },

  revokeGrant(engagementId: string, grantId: string): Promise<void> {
    return invoke<void>("revoke_grant", { engagementId, grantId });
  },

  revokeAllEngagementGrants(engagementId: string): Promise<number> {
    return invoke<number>("revoke_all_engagement_grants", { engagementId });
  },

  listPendingApprovals(engagementId?: string | null): Promise<PendingApproval[]> {
    return invoke<PendingApproval[]>("list_pending_approvals", {
      engagementId: engagementId ?? null,
    });
  },

  resolveApproval(params: {
    approvalId: string;
    decision: PermissionDecision;
    editedCommand?: string | null;
  }): Promise<ApprovedDispatch | null> {
    return invoke<ApprovedDispatch | null>("resolve_approval", {
      approvalId: params.approvalId,
      decision: params.decision,
      editedCommand: params.editedCommand ?? null,
    });
  },

  /* --- Shared Terminal --- */

  openTerminalSession(params: {
    engagementId: string;
    title: string;
    cols: number;
    rows: number;
    onRawBytes: (bytes: Uint8Array) => void;
    onEvent: (payload: TerminalEventPayload) => void;
  }): Promise<TerminalSessionRecord> {
    const rawChannel = createBinaryChannel(params.onRawBytes);
    const eventChannel = new Channel<TerminalEventPayload>();
    eventChannel.onmessage = params.onEvent;
    return invoke<TerminalSessionRecord>("open_terminal_session", {
      engagementId: params.engagementId,
      title: params.title,
      cols: params.cols,
      rows: params.rows,
      rawChannel,
      eventChannel,
    });
  },

  sendTerminalInput(sessionId: string, data: string): Promise<void> {
    return invoke<void>("send_terminal_input", { sessionId, data });
  },

  resizeTerminal(sessionId: string, cols: number, rows: number): Promise<void> {
    return invoke<void>("resize_terminal", { sessionId, cols, rows });
  },

  interruptTerminal(sessionId: string): Promise<void> {
    return invoke<void>("interrupt_terminal", { sessionId });
  },

  pauseTerminal(sessionId: string): Promise<void> {
    return invoke<void>("pause_terminal", { sessionId });
  },

  resumeTerminal(sessionId: string): Promise<void> {
    return invoke<void>("resume_terminal", { sessionId });
  },

  closeTerminalSession(sessionId: string): Promise<void> {
    return invoke<void>("close_terminal_session", { sessionId });
  },

  runDispatchInTerminal(params: {
    engagementId: string;
    sessionId: string;
    toolId?: string | null;
    command: string;
    secretId?: string | null;
    planCheckId?: string | null;
  }): Promise<string> {
    return invoke<string>("run_dispatch_in_terminal", {
      engagementId: params.engagementId,
      sessionId: params.sessionId,
      toolId: params.toolId ?? null,
      command: params.command,
      secretId: params.secretId ?? null,
      planCheckId: params.planCheckId ?? null,
    });
  },

  listTerminalSessions(engagementId: string): Promise<TerminalSessionRecord[]> {
    return invoke<TerminalSessionRecord[]>("list_terminal_sessions", { engagementId });
  },

  listTerminalBlocks(
    engagementId: string,
    sessionId?: string | null,
    limit = 50,
  ): Promise<TerminalCommandBlock[]> {
    return invoke<TerminalCommandBlock[]>("list_terminal_blocks", {
      engagementId,
      sessionId: sessionId ?? null,
      limit,
    });
  },

  getTerminalBlock(engagementId: string, blockId: string): Promise<TerminalCommandBlock> {
    return invoke<TerminalCommandBlock>("get_terminal_block", { engagementId, blockId });
  },

  /* --- Practice Labs --- */

  launchPracticeLab(onProgress?: (line: string) => void): Promise<LaunchLabResponse> {
    const decoder = new TextDecoder();
    const progressChannel = createBinaryChannel((bytes) => {
      if (onProgress) onProgress(decoder.decode(bytes));
    });
    return invoke<LaunchLabResponse>("launch_practice_lab", { progressChannel });
  },

  resetPracticeLab(
    engagementId: string,
    onProgress?: (line: string) => void,
  ): Promise<LaunchLabResponse> {
    const decoder = new TextDecoder();
    const progressChannel = createBinaryChannel((bytes) => {
      if (onProgress) onProgress(decoder.decode(bytes));
    });
    return invoke<LaunchLabResponse>("reset_practice_lab", {
      engagementId,
      progressChannel,
    });
  },

  getPracticeLab(engagementId: string): Promise<PracticeLabRecord | null> {
    return invoke<PracticeLabRecord | null>("get_practice_lab", { engagementId });
  },

  listPracticeLabs(): Promise<PracticeLabRecord[]> {
    return invoke<PracticeLabRecord[]>("list_practice_labs");
  },

  openLabInBrowser(url: string): Promise<void> {
    return invoke<void>("open_lab_in_browser", { url });
  },

  /* --- Tools Registry --- */

  listTools(engagementId?: string | null): Promise<ToolInventoryItem[]> {
    return invoke<ToolInventoryItem[]>("list_tools", {
      engagementId: engagementId ?? null,
    });
  },

  getToolPlaybook(toolId: string): Promise<string> {
    return invoke<string>("get_tool_playbook", { toolId });
  },

  prepareToolRun(params: {
    engagementId: string;
    toolId: string;
    target: string;
    secretId?: string | null;
    planCheckId?: string | null;
  }): Promise<PrepareToolRunResult> {
    return invoke<PrepareToolRunResult>("prepare_tool_run", {
      engagementId: params.engagementId,
      toolId: params.toolId,
      target: params.target,
      secretId: params.secretId ?? null,
      planCheckId: params.planCheckId ?? null,
    });
  },

  /* --- Plan & Checklist --- */

  listPlanChecks(engagementId: string): Promise<PlanCheck[]> {
    return invoke<PlanCheck[]>("list_plan_checks", { engagementId });
  },

  addPlanCheck(params: {
    engagementId: string;
    phaseName: string;
    title: string;
    subtitle: string;
    toolId?: string | null;
  }): Promise<PlanCheck> {
    return invoke<PlanCheck>("add_plan_check", {
      engagementId: params.engagementId,
      phaseName: params.phaseName,
      title: params.title,
      subtitle: params.subtitle,
      toolId: params.toolId ?? null,
    });
  },

  updatePlanCheckStatus(
    engagementId: string,
    checkId: string,
    status: PlanCheckStatus,
  ): Promise<PlanCheck> {
    return invoke<PlanCheck>("update_plan_check_status", {
      engagementId,
      checkId,
      status,
    });
  },

  updatePlanCheckNotes(
    engagementId: string,
    checkId: string,
    notes: string,
  ): Promise<PlanCheck> {
    return invoke<PlanCheck>("update_plan_check_notes", {
      engagementId,
      checkId,
      notes,
    });
  },

  deletePlanCheck(engagementId: string, checkId: string): Promise<void> {
    return invoke<void>("delete_plan_check", { engagementId, checkId });
  },

  runPlanCheck(params: {
    engagementId: string;
    checkId: string;
    targetOverride?: string | null;
  }): Promise<PrepareToolRunResult> {
    return invoke<PrepareToolRunResult>("run_plan_check", {
      engagementId: params.engagementId,
      checkId: params.checkId,
      targetOverride: params.targetOverride ?? null,
    });
  },

  /* --- Files, Assets & OpenAPI --- */

  listAssets(engagementId: string, kind?: AssetKind | null): Promise<Asset[]> {
    return invoke<Asset[]>("list_assets", {
      engagementId,
      kind: kind ?? null,
    });
  },

  getAssetCounts(engagementId: string): Promise<AssetCounts> {
    return invoke<AssetCounts>("get_asset_counts", { engagementId });
  },

  uploadWorkspaceFile(params: {
    engagementId: string;
    filename: string;
    contentB64: string;
  }): Promise<UploadWorkspaceFileResult> {
    return invoke<UploadWorkspaceFileResult>("upload_workspace_file", params);
  },

  checkTargetScope(engagementId: string, target: string): Promise<ScopeCheckResult> {
    return invoke<ScopeCheckResult>("check_target_scope", {
      engagementId,
      target,
    });
  },

  requestToolApprovalPreview(params: {
    engagementId: string;
    toolId: string;
    tier: CapabilityTier;
    destructiveCeiling: boolean;
    summary: string;
    commandPreview: string;
    targetDisplay: string;
  }): Promise<PendingApproval | null> {
    return invoke<PendingApproval | null>("request_tool_approval", params);
  },

  listAuditEntries(engagementId: string, limit = 50): Promise<AuditEntry[]> {
    return invoke<AuditEntry[]>("list_audit_entries", { engagementId, limit });
  },
};
