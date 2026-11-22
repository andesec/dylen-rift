export interface EngineEvent {
  event: string;
  data: Record<string, unknown>;
}

export type RendererEngineMessageType =
  | 'action' | 'ready' | 'get_catalogs' | 'get_sessions' | 'refresh_sessions' | 'policy_edit' | 'help' | 'status'
  | 'workspace_files' | 'workspace_read' | 'workspace_save' | 'script_question' | 'workspace_run' | 'policy_propose'
  | 'resume_session' | 'new_session' | 'set_thinking_level' | 'set_model' | 'set_permission' | 'set_mode' | 'set_experience'
  | 'pause' | 'stop' | 'resume_state' | 'response' | 'restart_engine' | 'terminal_submit' | 'terminal_input_request'
  | 'terminal_resize' | 'terminal_control' | 'rate_policy_review' | 'rate_exception_review' | 'terminal_shell_input';

export interface RendererEngineMessage extends Record<string, unknown> {
  type: RendererEngineMessageType;
}

export type TerminalJobState = 'preparing' | 'running' | 'stopping' | 'completed' | 'failed' | 'timed_out' | 'interrupted' | 'blocked' | 'error' | 'canceled';
export type TerminalOwner = 'agent' | 'operator';
export type RatePeriod = 'second' | 'minute';

export interface RuntimeReadiness {
  readonly state: 'ready' | 'docker_stopped' | 'docker_missing' | 'image_stale' | 'error';
  readonly message: string;
  readonly recoverable: boolean;
}

export interface TerminalRateView {
  readonly count: string;
  readonly per: RatePeriod;
  readonly label: string;
}

export interface RequestBudgetView {
  readonly state: 'ready' | 'unavailable' | 'error';
  readonly limit: number;
  readonly used: number;
  readonly sent: number;
  readonly confirmed: number;
  readonly reserved: number;
  readonly uncertain: number;
  readonly remaining: number;
  readonly label: string;
}

export interface TerminalJobView {
  readonly jobId: string;
  readonly engagementId: string;
  readonly sessionId: string;
  readonly actionId: number;
  readonly command: string;
  readonly generation: string;
  readonly state: TerminalJobState;
  readonly owner: TerminalOwner;
  readonly ownerRevision: number;
  readonly manualHandoff: boolean;
  readonly seq: number;
  readonly cursor: number;
  readonly terminalSnapshot: string;
  readonly snapshotTruncated: boolean;
  readonly screenStateAvailable: boolean;
  readonly plainTextFallback: string;
  readonly exitCode: number | null;
  readonly durationMs: number | null;
  readonly outputTruncated: boolean;
  readonly evidenceId: number | null;
}

export interface TerminalQueueView {
  readonly queued: number;
  readonly active: number;
}

export interface TerminalPendingExceptionView {
  readonly destinations: readonly string[];
  readonly protocols: readonly string[];
  readonly ports: readonly number[];
  readonly expiresUnix: number;
  readonly waivedControls: readonly string[];
  readonly jobId: string;
}

export interface TerminalWorkspaceView {
  readonly protocolVersion: number;
  readonly generation: string;
  readonly readiness: RuntimeReadiness;
  readonly suspended: boolean;
  readonly rate: TerminalRateView | null;
  readonly budget: RequestBudgetView;
  readonly jobs: readonly TerminalJobView[];
  readonly secretRefs: readonly string[];
  readonly queue: TerminalQueueView | null;
  readonly pendingException: TerminalPendingExceptionView | null;
  readonly waiting: 'idle' | 'native_decision' | 'policy_apply' | 'request';
  readonly error: string | null;
}

export interface TerminalInputDraft {
  readonly text?: string;
  readonly secretRef?: string;
  readonly purpose: string;
}

export interface RateExceptionRequest {
  readonly jobId: string;
  readonly generation: string;
  readonly actionId: number;
  readonly destinations: readonly string[];
  readonly protocols: readonly string[];
  readonly ports: readonly number[];
  readonly timeoutSeconds: number;
  readonly waiveRequestCount: boolean;
}

export type TerminalOutputSubscriber = (frame: { readonly jobId: string; readonly generation: string; readonly seq: number; readonly cursor: number; readonly text: string }) => void;
export type TerminalSnapshotSubscriber = (job: TerminalJobView) => void;

export interface TerminalWorkspaceActions {
  submit(command: string, purpose: string, timeoutSeconds?: number): void;
  stageInput(jobId: string, input: TerminalInputDraft): void;
  resize(jobId: string, rows: number, cols: number): void;
  takeControl(jobId: string): void;
  returnToAgent(jobId: string): void;
  interrupt(jobId: string): void;
  stop(jobId: string): void;
  startShell(): void;
  refresh(): void;
  reviewRate(count: string, per: RatePeriod): void;
  reviewException(request: RateExceptionRequest): void;
  sendShellInput(jobId: string, data: string): void;
  subscribeOutput(jobId: string, subscriber: TerminalOutputSubscriber): () => void;
  subscribeSnapshot(jobId: string, subscriber: TerminalSnapshotSubscriber): () => void;
}

export interface TerminalWorkspaceController {
  readonly view: TerminalWorkspaceView;
  readonly actions: TerminalWorkspaceActions;
  handleEngineEvent(event: EngineEvent): void;
}

export interface MessageItem {
  id: string;
  sender: 'user' | 'agent' | 'system' | 'coach';
  text: string;
  isMarkdown?: boolean;
  thinking?: string;
  kind?: 'message' | 'plan' | 'step_result';
  title?: string;
  ordinal?: number;
  actionId?: number;
  status?: string;
  collapsed?: boolean;
  timestamp: string;
}

export interface ChoiceOption {
  key: string;
  label: string;
}

export interface PendingPrompt {
  id: string;
  prompt: string;
  default?: string;
  placeholder?: string;
  secret?: boolean;
}

export interface PendingChoice {
  id: string;
  question: string;
  options: ChoiceOption[];
  default?: string;
}

export interface WorkspaceFileSelection {
  name: string;
  content: string;
  image_data_url?: string;
}

export interface StatusState {
  model?: string;
  thinking_level?: string;
  phase?: string;
  permissions?: string;
  coverage?: string;
  usage?: string;
  experience?: 'professional' | 'learning';
  policy_version?: string;
  now?: {
    objective?: string;
    hypothesis?: string;
    expected_signal?: string;
    current_action?: string;
    last_evidence?: string;
    next_proposed_step?: string;
    next_checkpoint?: string;
    scope?: string;
    status?: string;
    evidence_refs?: number[];
    unresolved_questions?: string[];
  };
  coverage_matrix?: Array<{ ref: string; title: string; category: string; status: string; notes: string; evidence_id: number | null }>;
}
