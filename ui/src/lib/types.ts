export type OrbitTheme =
  | "classic"
  | "focus"
  | "forest"
  | "ocean"
  | "cliff"
  | "library"
  | "aurora";

export type ThemeMode = "dark" | "light" | "system";

/** The mode actually on screen once "system" is resolved. */
export type ResolvedThemeMode = Exclude<ThemeMode, "system">;

export type ContainerIsolationMode = "shared" | "dedicated";

export type EngagementPreset =
  | "web_app_api"
  | "api_only"
  | "internal_ad"
  | "practice_lab";

export type AutonomyMode = "learn" | "co_pilot" | "autonomous";

export type TierPolicyDefault = "auto_approved" | "ask_first";

export type CapabilityTier =
  | "tier0_passive"
  | "tier1_discovery"
  | "tier2_active_scan"
  | "tier3_high_impact";

export type PermissionDecision =
  | "allow_once"
  | "allow_in_engagement"
  | "allow_always_in_scope"
  | "deny";

export type GrantScope = "engagement" | "global_in_scope";

export type SecretKind =
  | "target_login"
  | "api_token"
  | "session_cookie"
  | "ssh_key"
  | "provider_api_key";

export interface TestingHours {
  enabled: boolean;
  /** Minutes after midnight UTC. The end itself is outside. */
  startMinuteUtc: number;
  endMinuteUtc: number;
}

export interface ScopePolicy {
  allowedTargets: string[];
  excludedTargets: string[];
  passiveReconAllowlist: string[];
  maxRequestsPerSec: number;
  testingHours: TestingHours;
  discoveryPolicy: TierPolicyDefault;
  activeScanPolicy: TierPolicyDefault;
  localAiOnly: boolean;
  hidePersonalData: boolean;
  autoPauseSpendUsd: number | null;
  autoPauseSteps: number | null;
}

export interface Engagement {
  id: string;
  slug: string;
  name: string;
  preset: EngagementPreset;
  focusGoals: string;
  containerMode: ContainerIsolationMode;
  autonomyMode: AutonomyMode;
  scope: ScopePolicy;
  createdAt: string;
  updatedAt: string;
}

export interface InitialLoginInput {
  label: string;
  username: string;
  secret: string;
  notes: string;
}

export interface CreateEngagementInput {
  name: string;
  preset: EngagementPreset;
  focusGoals: string;
  containerMode: ContainerIsolationMode;
  autonomyMode: AutonomyMode;
  scope: ScopePolicy;
  initialLogins: InitialLoginInput[];
}

export interface AppSettings {
  orbitTheme: OrbitTheme;
  themeMode: ThemeMode;
  monochrome: boolean;
  defaultContainerMode: ContainerIsolationMode;
  containerSocketOverride: string | null;
  disableWebkitDmabuf: boolean;
  desktopAlerts: boolean;
}

export interface PermissionGrant {
  id: string;
  engagementId: string | null;
  toolId: string;
  tier: CapabilityTier;
  scope: GrantScope;
  createdAt: string;
  revokedAt: string | null;
}

export type QueueState =
  | "needs_approval"
  | "waiting"
  | "running"
  | "held_by_hours"
  /** The target stopped answering. `note` says why. */
  | "held_by_target"
  | "finished"
  | "failed"
  | "stopped"
  | "denied"
  | "blocked"
  | "removed"
  | "interrupted";

export interface QueueItem {
  id: string;
  engagementId: string;
  position: number;
  askedBy: "user" | "agent";
  threadId: string | null;
  turnId: string | null;
  callId: string | null;
  planCheckId: string | null;
  /** `null` for a command that isn't one of the tools. */
  toolId: string | null;
  tier: CapabilityTier;
  onceOnly: boolean;
  title: string;
  /** Empty for a request. */
  command: string;
  /** Set when this is a single web request of the agent. `api.previewAgentRequest` shows it whole. */
  request: { from: number | null } | null;
  /** The number under which HTTP lists what was sent. */
  sentAs: number | null;
  edited: boolean;
  target: string | null;
  loginId: string | null;
  loginLabel: string | null;
  /** Why the agent wants it. */
  reason: string | null;
  warning: string | null;
  stopAfterSeconds: number | null;
  approved: boolean;
  state: QueueState;
  note: string | null;
  /** How many requests it has sent so far. `null` when that isn't known. */
  requests: number | null;
  result: {
    outcome: "found" | "nothing_found" | "couldnt_check" | "incomplete" | "done";
    summary: string;
    text: string;
  } | null;
  /** The user lets it start beside whatever runs already. */
  alongside: boolean;
  /** Which of the Runs tabs shows it, counted from 0. Means nothing before it starts. */
  lane: number;
  createdAt: string;
  startedAt: string | null;
  finishedAt: string | null;
}

/** A request of the agent as it would go out. */
export interface RequestPreview {
  place: string;
  text: string;
  effect: "looks_around" | "tests" | "changes" | "deletes";
  /** It carries a cookie or token of the saved request that isn't one of the saved logins. */
  carriesToken: boolean;
}

export interface QueueView {
  engagementId: string;
  /** Everything that isn't over, in order. */
  open: QueueItem[];
  /** The latest that are over, newest first. */
  past: QueueItem[];
  switches: { queuePaused: boolean; pausedByRestart: boolean; agentPaused: boolean };
  /** Why nothing starts, although something waits. */
  hold:
    | { kind: "container_off" }
    | { kind: "unsafe"; reason: string }
    | { kind: "testing_hours" }
    | null;
  hoursOpen: boolean;
  hoursChangeAt: string | null;
  resumesByItself: boolean;
}

export interface UpdatedScope {
  engagement: Engagement;
  /** Why the running container doesn't enforce it yet. */
  containerProblem: string | null;
}

export type AuditOutcome =
  | "allowed"
  | "blocked_by_scope"
  | "denied_by_user"
  | "grant_created"
  | "grant_revoked"
  | "firewall_self_test_passed"
  | "firewall_self_test_failed"
  | "secret_accessed"
  | "testing_hours_changed"
  | "personal_data_changed";

export interface AuditEntry {
  id: string;
  engagementId: string;
  outcome: AuditOutcome;
  toolId: string | null;
  target: string | null;
  detail: string;
  createdAt: string;
}

export interface VaultSecretMeta {
  id: string;
  engagementId: string | null;
  handle: string;
  label: string;
  username: string;
  kind: SecretKind;
  notes: string;
  createdAt: string;
}

export interface RuntimeDiscoveryStatus {
  available: boolean;
  runtimeLabel: string;
  socketPath: string | null;
  imageReady: boolean;
  message: string;
}

export interface FirewallSelfTestReport {
  passed: boolean;
  backend: string;
  dnsScopeEnforced: boolean;
  egressDropVerified: boolean;
  uidMatchSupported: boolean;
  diagnostic: string;
}

export interface ContainerProvisionStatus {
  engagementId: string;
  containerName: string;
  mode: ContainerIsolationMode;
  running: boolean;
  runnerReachable: boolean;
  selfTest: FirewallSelfTestReport | null;
  message: string;
}

export interface ScopeCheckResult {
  allowed: boolean;
  reason: string;
}

export interface VaultBackendStatus {
  backendLabel: string;
  usingFallback: boolean;
  notice: string;
}

export interface NewEngagementDraft {
  name: string;
  preset: EngagementPreset;
  allowedTargets: string[];
  allowedDraft: string;
  excludedTargets: string[];
  excludedDraft: string;
  focusGoals: string;
  containerMode: ContainerIsolationMode;
  localAiOnly: boolean;
  logins: InitialLoginInput[];
}

/* --- Phase 1B Types --- */

export type AssetKind = "host" | "endpoint" | "service" | "uploaded_file";

export interface Asset {
  id: string;
  engagementId: string;
  kind: AssetKind;
  name: string;
  metadataJson: string;
  createdAt: string;
}

export interface AssetCounts {
  hosts: number;
  endpoints: number;
  services: number;
  uploadedFiles: number;
  savedLogins: number;
}

export type PlanCheckStatus =
  | "queued"
  | "running"
  | "needs_approval"
  | "done"
  | "skipped"
  | "dead_end"
  | "confirmed_finding";

export interface PlanCheck {
  id: string;
  engagementId: string;
  phaseName: string;
  title: string;
  subtitle: string;
  toolId: string | null;
  status: PlanCheckStatus;
  sortOrder: number;
  notes: string;
  lastBlockId: string | null;
  settledByUser: boolean;
  updatedAt: string;
}

export type TerminalBlockOrigin = "human" | "dispatch" | "agent";

export interface TerminalSessionRecord {
  id: string;
  engagementId: string;
  title: string;
  createdAt: string;
  closedAt: string | null;
}

export interface TerminalCommandBlock {
  id: string;
  sessionId: string;
  engagementId: string;
  origin: TerminalBlockOrigin;
  toolId: string | null;
  command: string;
  cwd: string;
  outputScrubbed: string;
  exitCode: number | null;
  durationMs: number | null;
  startedAt: string;
  finishedAt: string | null;
}

export type PtyEvent =
  | { event: "ready"; cwd: string; uid: number }
  | { event: "block_started"; command_id: string; command: string; cwd: string }
  | { event: "block_output_chunk"; command_id: string; chunk: string }
  | { event: "block_finished"; command_id: string; exit_code: number; duration_ms: number }
  | { event: "cwd_changed"; cwd: string }
  | { event: "interactive_changed"; interactive: boolean; reason: string }
  | { event: "snapshot"; text: string }
  | { event: "exited"; exit_code: number | null }
  | { event: "error"; message: string };

export interface TerminalEventPayload {
  sessionId: string;
  event: PtyEvent;
}

export type PracticeLabKind = "juice_shop";

export type PracticeLabStatus = "stopped" | "provisioning" | "running" | "error";

export interface PracticeLabRecord {
  id: string;
  engagementId: string;
  kind: PracticeLabKind;
  containerName: string;
  networkName: string;
  internalTarget: string;
  internalIp: string | null;
  hostPort: number | null;
  previewUrl: string | null;
  status: PracticeLabStatus;
  lastMessage: string;
  createdAt: string;
  updatedAt: string;
}

export interface LaunchLabResponse {
  engagement: Engagement;
  lab: PracticeLabRecord;
}

export type SkillTargetKind = "domain" | "host_or_url" | "host_or_cidr" | "url_with_fuzz_marker";

export interface SkillDescriptor {
  id: string;
  name: string;
  binary: string;
  versionArgs: string[];
  category: string;
  defaultRiskTier: CapabilityTier;
  outputFormat: string;
  targetKind: SkillTargetKind;
  summary: string;
  description: string;
  supportsAuthEnv: boolean;
  playbookMarkdown: string;
}

export interface ToolInventoryItem {
  skill: SkillDescriptor;
  available: boolean;
  version: string | null;
  checkedRuntime: boolean;
}

export interface UploadWorkspaceFileResult {
  asset: Asset;
  sha256: string;
  relativePath: string;
  openapiEndpointsImported: number;
  openapiMessage: string | null;
}

export type ConnectionKind = "orbit" | "open_router" | "cloud_provider" | "own_server";

export type RequestFormat = "chat_completions" | "messages" | "responses";

export type RunsOn = "cloud" | "own_device";

/** What a server says about one of its models. `null` means it didn't say. */
export interface ReportedModel {
  id: string;
  requestModel: string | null;
  name: string | null;
  format: RequestFormat | null;
  context: number | null;
  maxOutput: number | null;
  tools: boolean | null;
  thinking: Thinking | null;
  reads: string[] | null;
  /** USD per million tokens. */
  prices: {
    input: number | null;
    output: number | null;
    cacheRead: number | null;
    cacheWrite: number | null;
  };
  remote: boolean;
}

export interface AiModel {
  connectionId: string;
  reported: ReportedModel;
  chosen: boolean;
  available: boolean;
  isDefault: boolean;
  /** What the user filled in where the server said nothing. */
  own: OwnModelFacts;
  runsOn: RunsOn;
  usable: boolean;
  /** The thinking levels to choose from. Empty when there is no choice. */
  levels: ThinkingLevel[];
  /** Where a chat with it starts. */
  startLevel: ThinkingLevel | null;
}

export interface OwnModelFacts {
  /** Tokens. */
  context: number | null;
  tools: boolean | null;
  thinking: Thinking | null;
  /** The level last chosen for this model. New chats with it start there. */
  level: ThinkingLevel | null;
}

export type ThinkingLevel = "off" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max";

/** What can be chosen about a model's thinking. */
export type Thinking = "none" | "always_on" | "on_off" | { levels: ThinkingLevel[] };

export interface AiConnection {
  id: string;
  name: string;
  kind: ConnectionKind;
  baseUrl: string;
  format: RequestFormat | null;
  runsOn: RunsOn;
  hasKey: boolean;
  createdAt: string;
  modelsLoadedAt: string;
  models: AiModel[];
}

export interface SaveAiConnectionInput {
  id: string | null;
  kind: ConnectionKind;
  baseUrl: string;
  format: RequestFormat | null;
  runsOn: RunsOn;
  /** `null` keeps the saved key. */
  key: string | null;
}

export interface ChatThread {
  id: string;
  engagementId: string;
  parentThreadId: string | null;
  title: string;
  connectionId: string | null;
  modelId: string | null;
  /** The thinking level chosen here. */
  level: ThinkingLevel | null;
  createdAt: string;
  updatedAt: string;
  /** Its answer is being written right now. */
  running: boolean;
}

export type TurnStatus =
  | "streaming"
  | "complete"
  | "cut_off"
  | "stopped"
  | "refused"
  | "failed"
  | "replaced"
  /** A limit was reached. */
  | "paused";

export interface ChatLookup {
  summary: string;
  /** Exactly what the model got to read. */
  content: string;
  isError: boolean;
  /** The queue item it came from. */
  run: string | null;
  /** The number of the request it came from. */
  request: number | null;
}

export interface ChatTurn {
  id: string;
  threadId: string;
  seq: number;
  /** `tool` holds the results of lookups and runs the model asked for. */
  role: "user" | "assistant" | "tool";
  status: TurnStatus;
  content: string;
  mentions: string[];
  model: string | null;
  notice: string | null;
  createdAt: string;
  lookups: ChatLookup[];
  /** It asked for something to be done. Without a turn after it, that was interrupted. */
  hasCalls: boolean;
}

/** Something from the engagement attached to a message. */
export type Mention =
  | { kind: "plan" }
  | { kind: "command"; id: string }
  | { kind: "asset"; name: string }
  | { kind: "file"; name: string }
  | { kind: "request"; id: number };

export interface ChatError {
  kind: "local_ai_only" | "logins_locked" | "no_model" | "other";
  message: string;
}

export type ChatEvent = { threadId: string; engagementId: string } & (
  | { type: "turn"; turn: ChatTurn }
  | { type: "text"; turnId: string; text: string }
  | { type: "thinking"; turnId: string }
  | { type: "waiting"; turnId: string; seconds: number; reason: string }
  | { type: "shortening" }
  | { type: "paused"; paused: boolean }
  | { type: "ended" }
);

export interface AiUsage {
  input: number | null;
  cacheRead: number | null;
  cacheWrite: number | null;
  output: number | null;
  thinking: number | null;
  /** USD, when the provider names a cost. */
  reportedCost: number | null;
}

export interface AiCall {
  id: string;
  threadId: string | null;
  runId: string;
  purpose: "chat" | "summary";
  connectionName: string;
  modelName: string;
  host: string | null;
  runsOn: RunsOn;
  /** The thinking level it was asked for. */
  level: ThinkingLevel | null;
  status: "pending" | "done" | "cut_off" | "stopped" | "refused" | "failed";
  error: string | null;
  usage: AiUsage;
  /** USD by the prices at the time of the call. */
  calculatedCost: number | null;
  startedAt: string;
  firstOutputMs: number | null;
  durationMs: number | null;
}

export interface AiTotals {
  calls: number;
  failed: number;
  cost: number;
  unknownCosts: number;
  input: number;
  cacheRead: number;
}

export type TrafficSource = "you" | "agent" | "shell" | "editor" | "rift";

export type Kept =
  | { kind: "whole" | "shortened" | "left_out" }
  | { kind: "same_as" | "like"; id: number };

/** One line in HTTP. Holds nothing secret. */
export interface HttpRow {
  /** Shown as #1204. */
  id: number;
  at: string;
  source: TrafficSource;
  runId: string | null;
  /** The message this one was made from in the editor. */
  parentId: number | null;
  loginLabel: string | null;
  encrypted: boolean;
  host: string;
  port: number;
  /** Null for a connection that isn't web traffic. */
  method: string | null;
  path: string;
  hasQuery: boolean;
  /** Blocked by the scope, stopped by the testing hours, or not sent because Rift can't read it. */
  outcome: "answered" | "blocked" | "outside_hours" | "not_sent" | "no_answer";
  status: number | null;
  /** Why it was blocked or got no answer. */
  note: string | null;
  contentType: string | null;
  size: number;
  tookMs: number;
  answerKept: Kept;
}

export interface HttpPage {
  /** Newest first. */
  rows: HttpRow[];
  matching: number;
  total: number;
}

export interface HttpText {
  head: string;
  body: string;
  /** Unpacked, and indented for JSON. */
  readable: string;
  kind: "empty" | "json" | "html" | "text" | "binary";
  size: number;
  shortened: boolean;
}

export interface HttpMessage {
  row: HttpRow;
  url: string;
  remark: string | null;
  request: HttpText;
  answer: HttpText | null;
}

export interface ComparedPart {
  text: string;
  differs: boolean;
}

export interface HttpComparison {
  left: HttpRow;
  right: HttpRow;
  lines: { left: ComparedPart[] | null; right: ComparedPart[] | null }[];
  same: boolean;
  onlySizes: boolean;
}

export interface HttpKeeping {
  state: "on" | "locked" | "failing";
  bytes: number;
  messages: number;
}

export interface HttpDraft {
  encrypted: boolean;
  host: string;
  port: number;
  text: string;
  parentId: number | null;
  loginId: string | null;
}

/** Arrives as "http-event", at most four times a second for each engagement. */
export interface HttpEvent {
  engagementId: string;
  newestId: number;
  total: number;
}
