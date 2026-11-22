import { useCallback, useMemo, useReducer, useRef } from 'react';
import type {
  EngineEvent,
  RateExceptionRequest,
  RatePeriod,
  RendererEngineMessage,
  RequestBudgetView,
  RuntimeReadiness,
  TerminalInputDraft,
  TerminalJobState,
  TerminalJobView,
  TerminalOutputSubscriber,
  TerminalSnapshotSubscriber,
  TerminalWorkspaceController,
  TerminalWorkspaceView,
} from '../types';

const MAX_JOBS = 32;
const MAX_SNAPSHOT_CHARS = 4 * 1024 * 1024;

const unavailableReadiness: RuntimeReadiness = {
  state: 'error',
  message: 'The controlled runtime has not reported its readiness.',
  recoverable: true,
};

const unavailableBudget: RequestBudgetView = {
  state: 'unavailable',
  limit: 0,
  used: 0,
  sent: 0,
  confirmed: 0,
  reserved: 0,
  uncertain: 0,
  remaining: 0,
  label: 'The managed request budget is unavailable.',
};

const noQueue = { queued: 0, active: 0 };

const initialState: TerminalWorkspaceView = {
  protocolVersion: 1,
  generation: '',
  readiness: unavailableReadiness,
  suspended: false,
  rate: null,
  budget: unavailableBudget,
  jobs: [],
  secretRefs: [],
  queue: { ...noQueue },
  pendingException: null,
  waiting: 'idle',
  error: null,
};

type Action =
  | { type: 'workspace'; value: TerminalWorkspaceView }
  | { type: 'frame'; jobId: string; generation: string; seq: number; cursor: number; text: string; plainText: string }
  | { type: 'job'; jobId: string; generation: string; seq: number; changes: Partial<TerminalJobView> }
  | { type: 'waiting'; value: TerminalWorkspaceView['waiting'] }
  | { type: 'error'; value: string | null };

function reducer(state: TerminalWorkspaceView, action: Action): TerminalWorkspaceView {
  if (action.type === 'workspace') return action.value;
  if (action.type === 'waiting') return { ...state, waiting: action.value };
  if (action.type === 'error') return { ...state, error: action.value, waiting: 'idle' };
  const index = state.jobs.findIndex((job) => job.jobId === action.jobId && job.generation === action.generation);
  if (index < 0) return state;
  const current = state.jobs[index];
  if (action.seq && action.seq <= current.seq) return state;
  const updated = action.type === 'frame'
    ? (() => {
        const combined = `${current.terminalSnapshot}${action.text}`;
        const available = current.screenStateAvailable && combined.length <= MAX_SNAPSHOT_CHARS;
        return {
          ...current,
          seq: action.seq,
          cursor: action.cursor,
          terminalSnapshot: available ? combined : '',
          snapshotTruncated: current.snapshotTruncated || !available,
          screenStateAvailable: available,
          plainTextFallback: `${current.plainTextFallback}${action.plainText}`.slice(-200_000),
        };
      })()
    : { ...current, ...action.changes, seq: action.seq || current.seq };
  const jobs = [...state.jobs];
  jobs[index] = updated;
  return { ...state, jobs };
}

function object(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function string(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function integer(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isSafeInteger(value) ? value : fallback;
}

function boolean(value: unknown): boolean {
  return value === true;
}

function commandId(): string {
  return typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${crypto.getRandomValues(new Uint32Array(4)).join('-')}`;
}

function jobFromSnapshot(value: unknown): TerminalJobView | null {
  const raw = object(value);
  if (!raw) return null;
  const jobId = string(raw.job_id);
  const generation = string(raw.generation);
  if (!jobId || !generation) return null;
  return {
    jobId,
    engagementId: string(raw.engagement_id),
    sessionId: string(raw.session_id),
    actionId: integer(raw.action_id),
    command: string(raw.command).slice(0, 500),
    generation,
    state: string(raw.state) as TerminalJobState,
    owner: raw.owner === 'operator' ? 'operator' : 'agent',
    ownerRevision: integer(raw.owner_revision),
    manualHandoff: boolean(raw.manual_handoff),
    seq: integer(raw.seq),
    cursor: integer(raw.cursor),
    terminalSnapshot: string(raw.terminal_snapshot).slice(-MAX_SNAPSHOT_CHARS),
    snapshotTruncated: boolean(raw.terminal_snapshot_truncated),
    screenStateAvailable: boolean(raw.terminal_screen_state_available),
    plainTextFallback: string(raw.terminal_plain_text).slice(-200_000),
    exitCode: raw.exit_code === null ? null : integer(raw.exit_code),
    durationMs: raw.duration_ms === null ? null : integer(raw.duration_ms),
    outputTruncated: boolean(raw.output_truncated),
    evidenceId: raw.evidence_id === null || raw.evidence_id === undefined ? null : integer(raw.evidence_id),
  };
}

function workspaceFromEvent(data: Record<string, unknown>): TerminalWorkspaceView | null {
  const readiness = object(data.readiness);
  const budget = object(data.budget);
  if (!readiness || !budget) return null;
  const rawRate = object(data.rate);
  const rawQueue = object(data.queue);
  const rawException = object(data.pending_exception);
  const jobs = (Array.isArray(data.jobs) ? data.jobs.map(jobFromSnapshot).filter((job): job is TerminalJobView => job !== null) : []).slice(-MAX_JOBS);
  return {
    protocolVersion: integer(data.protocol_version),
    generation: string(data.generation),
    readiness: {
      state: string(readiness.state) as RuntimeReadiness['state'],
      message: string(readiness.message),
      recoverable: boolean(readiness.recoverable),
    },
    suspended: boolean(data.suspended),
    rate: rawRate ? { count: string(rawRate.count), per: string(rawRate.per) as RatePeriod, label: string(rawRate.label) } : null,
    budget: {
      state: string(budget.state) as RequestBudgetView['state'],
      limit: integer(budget.limit),
      used: integer(budget.used),
      sent: integer(budget.sent),
      confirmed: integer(budget.confirmed),
      reserved: integer(budget.reserved),
      uncertain: integer(budget.uncertain),
      remaining: integer(budget.remaining),
      label: string(budget.label),
    },
    jobs,
    secretRefs: Array.isArray(data.secret_refs) ? data.secret_refs.filter((value): value is string => typeof value === 'string').slice(0, 100) : [],
    queue: rawQueue ? { queued: integer(rawQueue.queued), active: integer(rawQueue.active) } : { ...noQueue },
    pendingException: rawException ? {
      destinations: Array.isArray(rawException.destinations) ? rawException.destinations.filter((value): value is string => typeof value === 'string') : [],
      protocols: Array.isArray(rawException.protocols) ? rawException.protocols.filter((value): value is string => typeof value === 'string') : [],
      ports: Array.isArray(rawException.ports) ? rawException.ports.filter((value): value is number => typeof value === 'number' && Number.isSafeInteger(value)) : [],
      expiresUnix: typeof rawException.expires_unix === 'number' ? rawException.expires_unix : 0,
      waivedControls: Array.isArray(rawException.waived_controls) ? rawException.waived_controls.filter((value): value is string => typeof value === 'string') : [],
      jobId: string(rawException.job_id),
    } : null,
    waiting: 'idle',
    error: null,
  };
}

export function useTerminalWorkspace(): TerminalWorkspaceController {
  const [view, dispatch] = useReducer(reducer, initialState);
  const viewRef = useRef(view);
  viewRef.current = view;
  const outputSubscribers = useRef(new Map<string, Set<TerminalOutputSubscriber>>());
  const snapshotSubscribers = useRef(new Map<string, Set<TerminalSnapshotSubscriber>>());

  const send = useCallback((message: RendererEngineMessage) => window.dylen?.sendToEngine(message), []);

  const handleEngineEvent = useCallback((event: EngineEvent) => {
    if (event.event === 'terminal_workspace') {
      const workspace = workspaceFromEvent(event.data);
      if (!workspace || workspace.protocolVersion !== 1) {
        dispatch({ type: 'error', value: 'The terminal protocol version is unavailable or unsupported.' });
        return;
      }
      dispatch({ type: 'workspace', value: workspace });
      for (const job of workspace.jobs) {
        for (const subscriber of snapshotSubscribers.current.get(job.jobId) ?? []) subscriber(job);
      }
      return;
    }
    if (event.event === 'terminal_frame') {
      const jobId = string(event.data.job_id);
      const generation = string(event.data.generation);
      const seq = integer(event.data.seq);
      const cursor = integer(event.data.cursor);
      const frame = string(event.data.text);
      const plainText = string(event.data.plain_text);
      const current = viewRef.current.jobs.find((job) => job.jobId === jobId && job.generation === generation);
      if (!current) {
        send({ type: 'terminal_control', command_id: commandId(), operation: 'snapshot' });
        return;
      }
      if (seq <= current.seq) return;
      if (seq !== current.seq + 1) {
        dispatch({ type: 'error', value: 'Terminal output was interrupted; requesting a fresh snapshot.' });
        send({ type: 'terminal_control', command_id: commandId(), operation: 'snapshot' });
        return;
      }
      dispatch({ type: 'frame', jobId, generation, seq, cursor, text: frame, plainText });
      for (const subscriber of outputSubscribers.current.get(jobId) ?? []) subscriber({ jobId, generation, seq, cursor, text: frame });
      return;
    }
    if (event.event === 'terminal_request_error') {
      dispatch({ type: 'error', value: string(event.data.message) || 'The terminal request was rejected.' });
      return;
    }
    if (event.event === 'terminal_input_result' || event.event === 'terminal_control_result' || event.event === 'rate_policy_result' || event.event === 'rate_exception_result') {
      dispatch({ type: 'waiting', value: 'idle' });
      const status = string(event.data.status);
      dispatch({ type: 'error', value: ['error', 'invalid', 'unsupported', 'denied'].includes(status) ? string(event.data.message) : null });
      return;
    }
    const eventNames: Record<string, Partial<TerminalJobView>> = {
      terminal_started: { state: 'running' },
      terminal_finished: {
        state: string(event.data.state) as TerminalJobState,
        exitCode: event.data.exit_code === null ? null : integer(event.data.exit_code),
        durationMs: event.data.duration_ms === null ? null : integer(event.data.duration_ms),
        outputTruncated: boolean(event.data.output_truncated),
      },
      terminal_state: { state: string(event.data.state) as TerminalJobState },
      terminal_ownership: {
        owner: event.data.owner === 'operator' ? 'operator' : 'agent',
        ownerRevision: integer(event.data.owner_revision),
      },
      terminal_manual_handoff: { manualHandoff: true },
      terminal_error: { state: 'error' },
      terminal_finalized: { evidenceId: integer(event.data.evidence_id) },
    };
    const changes = eventNames[event.event];
    if (!changes) return;
    const jobId = string(event.data.job_id);
    const generation = string(event.data.generation);
    if (!jobId || !generation) return;
    if (!viewRef.current.jobs.some((job) => job.jobId === jobId && job.generation === generation)) {
      send({ type: 'terminal_control', command_id: commandId(), operation: 'snapshot' });
      return;
    }
    dispatch({
      type: 'job',
      jobId,
      generation,
      seq: integer(event.data.seq),
      changes,
    });
  }, [send]);

  const findJob = useCallback((jobId: string) => viewRef.current.jobs.find((job) => job.jobId === jobId), []);
  const control = useCallback((jobId: string, operation: 'take_control' | 'return_to_agent' | 'interrupt' | 'stop') => {
    const job = findJob(jobId);
    if (!job) return;
    dispatch({ type: 'waiting', value: 'request' });
    send({ type: 'terminal_control', command_id: commandId(), job_id: job.jobId, generation: job.generation, operation });
  }, [findJob, send]);

  const actions = useMemo(() => ({
    submit(command: string, purpose: string, timeoutSeconds = 120) {
      dispatch({ type: 'waiting', value: 'request' });
      send({ type: 'terminal_submit', command_id: commandId(), command, purpose, timeout_seconds: timeoutSeconds });
    },
    stageInput(jobId: string, input: TerminalInputDraft) {
      const job = findJob(jobId);
      if (!job || job.owner !== 'operator') return;
      dispatch({ type: 'waiting', value: 'native_decision' });
      send({
        type: 'terminal_input_request',
        command_id: commandId(),
        job_id: job.jobId,
        generation: job.generation,
        owner_revision: job.ownerRevision,
        cursor: job.cursor,
        purpose: input.purpose,
        ...(input.text !== undefined ? { text: input.text } : { secret_ref: input.secretRef }),
      });
    },
    resize(jobId: string, rows: number, cols: number) {
      const job = findJob(jobId);
      if (job) send({ type: 'terminal_resize', command_id: commandId(), job_id: job.jobId, generation: job.generation, rows, cols });
    },
    takeControl(jobId: string) { control(jobId, 'take_control'); },
    returnToAgent(jobId: string) { control(jobId, 'return_to_agent'); },
    interrupt(jobId: string) { control(jobId, 'interrupt'); },
    stop(jobId: string) { control(jobId, 'stop'); },
    startShell() {
      dispatch({ type: 'waiting', value: 'request' });
      send({ type: 'terminal_control', command_id: commandId(), operation: 'start_shell' });
    },
    refresh() { send({ type: 'terminal_control', command_id: commandId(), operation: 'snapshot' }); },
    reviewRate(count: string, per: RatePeriod) {
      dispatch({ type: 'waiting', value: 'policy_apply' });
      send({ type: 'rate_policy_review', command_id: commandId(), count, per });
    },
    reviewException(request: RateExceptionRequest) {
      dispatch({ type: 'waiting', value: 'native_decision' });
      send({ type: 'rate_exception_review', command_id: commandId(), ...request, ports: [...request.ports], destinations: [...request.destinations], protocols: [...request.protocols] });
    },
    sendShellInput(jobId: string, data: string) {
      const job = findJob(jobId);
      if (!job) return;
      send({
        type: 'terminal_shell_input',
        command_id: commandId(),
        job_id: job.jobId,
        generation: job.generation,
        data,
      });
    },
    subscribeOutput(jobId: string, subscriber: TerminalOutputSubscriber) {
      const set = outputSubscribers.current.get(jobId) ?? new Set<TerminalOutputSubscriber>();
      set.add(subscriber);
      outputSubscribers.current.set(jobId, set);
      return () => {
        set.delete(subscriber);
        if (!set.size) outputSubscribers.current.delete(jobId);
      };
    },
    subscribeSnapshot(jobId: string, subscriber: TerminalSnapshotSubscriber) {
      const set = snapshotSubscribers.current.get(jobId) ?? new Set<TerminalSnapshotSubscriber>();
      set.add(subscriber);
      snapshotSubscribers.current.set(jobId, set);
      const job = findJob(jobId);
      if (job) subscriber(job);
      return () => {
        set.delete(subscriber);
        if (!set.size) snapshotSubscribers.current.delete(jobId);
      };
    },
  }), [control, findJob, send]);

  return useMemo(() => ({ view, actions, handleEngineEvent }), [view, actions, handleEngineEvent]);
}
