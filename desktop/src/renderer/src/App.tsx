import React, { useState, useEffect, useMemo, useRef } from 'react';
import { TitleBar } from './components/TitleBar';
import { Sidebar, SessionThread } from './components/Sidebar';
import { ChatView } from './components/ChatView';
import { AgentPanel, AgentEventItem, CommandStreamItem } from './components/AgentPanel';
import { ModelItem } from './components/ModelPickerPopover';
import { CoverageMatrix } from './components/CoverageMatrix';
import { SplitWorkspace } from './components/SplitWorkspace';
import { PlanEditor } from './components/PlanEditor';
import { EngagementFiles } from './components/EngagementFiles';
import { MessageItem, PendingPrompt, PendingChoice, ChoiceOption, StatusState, WorkspaceFileSelection, EngineEvent, RendererEngineMessage } from './types';
import { useTerminalWorkspace } from './hooks/useTerminalWorkspace';
import { TerminalDock } from './components/TerminalDock';
import { RateLimitControl } from './components/RateLimitControl';
import dylenLogo from './assets/logo/rift.png';

declare global {
  interface Window {
    dylen?: {
      sendToEngine: (payload: RendererEngineMessage) => void;
      onEngineEvent: (callback: (event: EngineEvent) => void) => () => void;
      onMenuAction?: (callback: (action: string) => void) => () => void;
      setThemeMode?: (isDark: boolean) => void;
    };
  }
}

const eventTimestamp = (value?: string) => {
  const parsed = value ? new Date(value) : new Date();
  const timestamp = Number.isNaN(parsed.getTime()) ? new Date() : parsed;
  return timestamp.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false });
};

const latestResultText = (value?: string) => value?.replace(/^#\d+:\s*/, '').replace(/^evidence #\d+:\s*/, '');
// A full page reload gets a new ID; React Strict Mode repeats effects with the same ID.
const rendererInstanceId = `${Date.now()}-${Math.random()}`;

interface PolicyChatEntry {
  id: string;
  sender: 'user' | 'assistant';
  text: string;
  diff?: string;
  proposed?: string;
  base?: string;
  applied?: boolean;
}

export const App: React.FC = () => {
  // Sol-owned capability controller. Terra should consume this instance and must not create another global engine subscription.
  const terminalWorkspace = useTerminalWorkspace();
  const announcedTerminalJobs = useRef(new Set<string>());
  const announcedTerminalHandoffs = useRef(new Set<string>());
  const [terminalOpen, setTerminalOpen] = useState(false);
  const [policyOpen, setPolicyOpen] = useState(false);
  const policyDialogRef = useRef<HTMLDialogElement>(null);
  const [selectedTerminalJobId, setSelectedTerminalJobId] = useState<string | null>(null);
  const [currentThemeId, setCurrentThemeId] = useState<string>(
    () => {
      const saved = localStorage.getItem('dylen_theme');
      return saved === 'essential' ? 'focus' : saved || 'focus';
    }
  );
  const [themeMode, setThemeMode] = useState<'system' | 'dark' | 'light'>(
    () => (localStorage.getItem('dylen_mode') as any) || 'system'
  );
  const [systemPrefersDark, setSystemPrefersDark] = useState<boolean>(() =>
    typeof window !== 'undefined' && window.matchMedia
      ? window.matchMedia('(prefers-color-scheme: dark)').matches
      : true
  );

  const [splitMode, setSplitMode] = useState<boolean>(false);
  const [panelsSwapped, setPanelsSwapped] = useState(false);
  const [resumeWaiting, setResumeWaiting] = useState(false);
  const [isInitializing, setIsInitializing] = useState<boolean>(true);
  const [databaseUnavailable, setDatabaseUnavailable] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [composerDraft, setComposerDraft] = useState<{ text: string; revision: number } | null>(null);
  const [sessionDrafts, setSessionDrafts] = useState<Record<string, string>>({});
  const [activeTab, setActiveTab] = useState<'chat' | 'coverage'>('chat');

  const [messages, setMessages] = useState<MessageItem[]>([]);
  const [agentEvents, setAgentEvents] = useState<AgentEventItem[]>([]);
  const [activityFocus, setActivityFocus] = useState<{ actionId: number; nonce: number } | null>(null);
  const [, setActiveCommands] = useState<Record<string, CommandStreamItem>>({});

  const [sessions, setSessions] = useState<SessionThread[]>([]);
  const [currentSessionId, setCurrentSessionId] = useState<string>('');
  const [models, setModels] = useState<ModelItem[]>([
    {
      id: 'deepseek-v4.1-flash',
      name: 'DeepSeek V4.1 Flash',
      family: 'deepseek',
      reasoningLevels: ['minimal', 'low', 'medium', 'high', 'xhigh'],
      defaultReasoning: 'medium',
      description: 'Fast DeepSeek chat model (Default). High reasoning capability.',
    },
    {
      id: 'glm-5.3',
      name: 'GLM 5.3',
      family: 'glm',
      reasoningLevels: ['low', 'high', 'max'],
      defaultReasoning: 'max',
      description: 'General Language Model v5.3 for reasoning & complex tool use.',
    },
    {
      id: 'glm-5.2',
      name: 'GLM 5.2',
      family: 'glm',
      reasoningLevels: ['off', 'on'],
      defaultReasoning: 'on',
      description: 'Stable GLM 5.2 chat model.',
    },
    {
      id: 'kimi-k2.7-code',
      name: 'Kimi K2.7 Code',
      family: 'kimi',
      reasoningLevels: ['off', 'on'],
      defaultReasoning: 'on',
      description: 'Specialized coding and payload analysis model.',
    },
    {
      id: 'mimo-v2.6-pro',
      name: 'MiMo V2.6 Pro',
      family: 'mimo',
      reasoningLevels: ['low', 'medium', 'high'],
      defaultReasoning: 'medium',
      description: 'Pro-tier multi-modal reasoning engine.',
    },
    {
      id: 'qwen4-max',
      name: 'Qwen 4 Max',
      family: 'qwen',
      reasoningLevels: ['low', 'medium', 'high'],
      defaultReasoning: 'medium',
      description: 'Anthropic-wire compatible Qwen 4 Max high-capacity model.',
    },
    {
      id: 'muse-spark-1.3-contributor',
      name: 'Muse Spark 1.3',
      family: 'muse-spark',
      reasoningLevels: ['low', 'medium', 'high'],
      defaultReasoning: 'medium',
      description: 'OpenAI Responses wire model with structured outputs.',
    },
  ]);

  const [pendingPrompt, setPendingPrompt] = useState<PendingPrompt | null>(null);
  const [pendingChoice, setPendingChoice] = useState<PendingChoice | null>(null);
  const [approvalContext, setApprovalContext] = useState<{ purpose: string; target?: string; command: string; verdict: string; config_path?: string; config_version?: string; required_change?: string; expected_effect?: string } | null>(null);
  const [pendingEdit, setPendingEdit] = useState<{ id: string; text: string; isPolicy: boolean } | null>(null);
  const [policyChat, setPolicyChat] = useState<PolicyChatEntry[]>([]);
  const [policyChatInput, setPolicyChatInput] = useState('');
  const [policyChatBusy, setPolicyChatBusy] = useState(false);
  const [policyChatError, setPolicyChatError] = useState<string | null>(null);
  const pendingPolicyRequest = React.useRef<{ id: string; base: string } | null>(null);
  const policyChatHistory = React.useRef<HTMLDivElement>(null);
  const [filesOpen, setFilesOpen] = useState(false);
  const [workspaceFiles, setWorkspaceFiles] = useState<string[]>([]);
  const [selectedWorkspaceFile, setSelectedWorkspaceFile] = useState<WorkspaceFileSelection | null>(null);
  const pendingWorkspaceSave = React.useRef<{ name: string; content: string } | null>(null);
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);
  const [scriptDiscussion, setScriptDiscussion] = useState<{ name: string; question: string; answer: string }[]>([]);
  const [nowOpen, setNowOpen] = useState(false);
  const lastObjectiveRef = React.useRef('');
  const [pendingSelectList, setPendingSelectList] = useState<{
    requestId: string;
    title: string;
    options: ChoiceOption[];
  } | null>(null);

  useEffect(() => {
    setPolicyOpen(false);
    setSelectedWorkspaceFile(null);
    setWorkspaceFiles([]);
    setWorkspaceError(null);
    setScriptDiscussion([]);
  }, [currentSessionId]);

  const [status, setStatus] = useState<StatusState>({
    model: 'deepseek-v4.1-flash',
    phase: 'scoping',
    permissions: 'auto',
    coverage: '0%',
  });
  const [executionState, setExecutionState] = useState<string>('idle');
  const [activityMessage, setActivityMessage] = useState<string | null>(null);
  const [isThinking, setIsThinking] = useState(false);
  const [thinkingBuffer, setThinkingBuffer] = useState('');

  useEffect(() => {
    const dialog = policyDialogRef.current;
    if (!policyOpen || !dialog) return;
    dialog.showModal();
    return () => dialog.close();
  }, [policyOpen]);

  useEffect(() => {
    const history = policyChatHistory.current;
    if (history) history.scrollTop = history.scrollHeight;
  }, [policyChat, policyChatBusy]);

  // Dynamic system appearance listener
  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return;
    const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)');
    const handler = (e: MediaQueryListEvent) => {
      setSystemPrefersDark(e.matches);
    };
    setSystemPrefersDark(mediaQuery.matches);
    mediaQuery.addEventListener('change', handler);
    return () => mediaQuery.removeEventListener('change', handler);
  }, []);

  const isDark = themeMode === 'system' ? systemPrefersDark : themeMode === 'dark';

  const handleSelectTheme = (themeId: string) => {
    setCurrentThemeId(themeId);
    localStorage.setItem('dylen_theme', themeId);
  };

  const handleToggleThemeMode = () => {
    // Cycle: system -> dark -> light -> system
    const nextMode: 'system' | 'dark' | 'light' =
      themeMode === 'system' ? (isDark ? 'light' : 'dark') : themeMode === 'dark' ? 'light' : 'system';
    setThemeMode(nextMode);
    localStorage.setItem('dylen_mode', nextMode);
  };

  // Sync theme to root HTML attributes for themes.css variables and Tailwind class
  useEffect(() => {
    document.documentElement.setAttribute('data-color-theme', currentThemeId);
    document.documentElement.setAttribute('data-theme', isDark ? 'dark' : 'light');
    document.documentElement.setAttribute('data-mode', isDark ? 'dark' : 'light');
    if (isDark) {
      document.documentElement.classList.add('dark');
    } else {
      document.documentElement.classList.remove('dark');
    }
    window.dylen?.setThemeMode?.(isDark);
  }, [currentThemeId, isDark]);

  const thinkingBufferRef = React.useRef('');
  const lastEngineExit = React.useRef(0);

  useEffect(() => {
    if (!isInitializing) return;
    const safetyTimer = setTimeout(() => setIsInitializing(false), 12000);
    return () => clearTimeout(safetyTimer);
  }, [isInitializing]);

  const terminalJobs = useMemo(() => terminalWorkspace.view.jobs
    .filter((job) => job.sessionId === currentSessionId)
    .sort((a, b) => a.actionId - b.actionId), [currentSessionId, terminalWorkspace.view.jobs]);

  useEffect(() => {
    let handoffJobId: string | null = null;
    let openForLiveJob = false;
    for (const job of terminalJobs) {
      /* The Tests tab is a live view, not a shell job that should open the dock. */
      if (job.jobId.startsWith('tests-')) continue;
      if (job.state === 'running' && job.manualHandoff && !announcedTerminalHandoffs.current.has(job.jobId)) {
        announcedTerminalHandoffs.current.add(job.jobId);
        handoffJobId = job.jobId;
      }
      if (announcedTerminalJobs.current.has(job.jobId)) continue;
      announcedTerminalJobs.current.add(job.jobId);
      if (job.state === 'preparing' || job.state === 'running' || job.state === 'stopping') openForLiveJob = true;
    }
    if (handoffJobId) {
      setSelectedTerminalJobId(handoffJobId);
      setActiveTab('chat');
      setTerminalOpen(true);
      return;
    }
    if (openForLiveJob) setTerminalOpen(true);
    setSelectedTerminalJobId((current) => {
      if (current && terminalJobs.some((job) => job.jobId === current)) return current;
      const live = terminalJobs.find((job) => job.jobId.startsWith('shell-') || job.state === 'running');
      return live ? live.jobId : (terminalJobs[0]?.jobId ?? null);
    });
  }, [terminalJobs]);

  useEffect(() => {
    if (!window.dylen) {
      setMessages([
        {
          id: 'bridge_error',
          sender: 'system',
          text: "**Desktop Bridge Not Connected**\n\nThe Electron bridge (`window.dylen`) was not detected. Please ensure the app is running in Electron (`make dev` or `npm --prefix desktop run dev`).",
          isMarkdown: true,
          timestamp: new Date().toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false }),
        },
      ]);
      return;
    }

    const unsubscribe = window.dylen.onEngineEvent((engineEvent) => {
      terminalWorkspace.handleEngineEvent(engineEvent);
      const { event } = engineEvent;
      const data = engineEvent.data as Record<string, any>;
      switch (event) {
        case 'models_catalog': {
          if (data.models && Array.isArray(data.models)) {
            const normalized = data.models.map((m: any) => ({
              ...m,
              reasoningLevels: m.reasoning_levels || m.reasoningLevels,
              defaultReasoning: m.default_reasoning || m.defaultReasoning,
            }));
            setModels(normalized);
          }
          if (data.current) {
            setStatus((prev) => ({ ...prev, model: data.current }));
          }
          break;
        }

        case 'session_ready': {
          setIsInitializing(false);
          break;
        }

        case 'sessions_catalog': {
          if (data.sessions && Array.isArray(data.sessions)) {
            setSessions(data.sessions);
          }
          if (data.current_id) {
            setCurrentSessionId((current) => current || data.current_id);
          }
          break;
        }

        case 'session_resumed': {
          pendingWorkspaceSave.current = null;
          setFilesOpen(false);
          setWorkspaceFiles([]);
          setSelectedWorkspaceFile(null);
          setScriptDiscussion([]);
          setWorkspaceError(null);
          setResumeWaiting(false);
          setExecutionState('idle');
          setActiveCommands({});
          setCurrentSessionId(data.session_id);
          setMessages([]);
          setAgentEvents([]);
          setActivityFocus(null);
          setComposerDraft(null);
          setPendingPrompt(null);
          setPendingChoice(null);
          setApprovalContext(null);
          setPendingEdit(null);
          pendingPolicyRequest.current = null;
          setPolicyChat([]);
          setPolicyChatBusy(false);
          lastObjectiveRef.current = '';
          setPendingSelectList(null);
          setIsThinking(false);
          setThinkingBuffer('');
          thinkingBufferRef.current = '';
          setActivityMessage(null);
          setStatus((previous) => ({ ...previous, phase: 'scoping', coverage: undefined, now: undefined, experience: undefined, policy_version: undefined }));
          break;
        }

        case 'write': {
          const target = data.target || 'discuss';
          if (target === 'agent') {
            setAgentEvents((prev) => [
              ...prev,
              {
                id: String(Date.now() + Math.random()),
                type: 'text',
                content: data.content,
                timestamp: new Date().toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false }),
              },
            ]);
          } else {
            setMessages((prev) => {
              const lastMsg = prev[prev.length - 1];
              // Attach a completed response to its thinking entry only. Separate
              // writes retain their own format, so plain scope output is not Markdown.
              if (lastMsg?.sender === 'agent' && lastMsg.thinking && !lastMsg.text) {
                const updated = [...prev];
                updated[updated.length - 1] = {
                  ...lastMsg,
                  text: data.content,
                  isMarkdown: Boolean(data.is_markdown),
                };
                return updated;
              }
              return [
                ...prev,
                {
                  id: String(Date.now() + Math.random()),
                  sender: 'agent',
                  text: data.content,
                  isMarkdown: data.is_markdown,
                  thinking: data.thinking || undefined,
                  timestamp: eventTimestamp(data.timestamp),
                },
              ];
            });
          }
          break;
        }

        case 'observation': {
          const observation = {
            kind: String(data.kind || 'action'),
            status: String(data.status || 'unknown'),
            command: data.command || undefined,
            output: String(data.output || ''),
            evidenceId: data.evidence_id ?? undefined,
            exitCode: data.exit_code ?? undefined,
            actionId: data.action_id ?? undefined,
            scopeRule: data.scope_rule || undefined,
          };
          setAgentEvents((previous) => {
            const last = previous[previous.length - 1];
            if (last?.type === 'command' && !last.observation && last.commandStream?.command === observation.command) {
              const updated = [...previous];
              updated[updated.length - 1] = { ...last, observation };
              return updated;
            }
            return [...previous, {
              id: String(Date.now() + Math.random()),
              type: 'observation',
              observation,
              timestamp: eventTimestamp(data.timestamp),
            }];
          });
          break;
        }

        case 'step_result': {
          setMessages((previous) => [...previous, {
            id: String(Date.now() + Math.random()),
            sender: 'agent',
            kind: 'step_result',
            title: String(data.title || 'Step result'),
            ordinal: Number(data.ordinal || 0),
            status: String(data.status || ''),
            actionId: data.action_id ?? undefined,
            text: String(data.summary || ''),
            timestamp: eventTimestamp(data.timestamp),
          }]);
          break;
        }

        case 'user_message': {
          setMessages((previous) => [
            ...previous,
            {
              id: String(Date.now() + Math.random()),
              sender: 'user',
              text: data.content || '',
              timestamp: eventTimestamp(data.timestamp),
            },
          ]);
          break;
        }

        case 'command_start': {
          const streamItem: CommandStreamItem = {
            id: data.id,
            command: data.command,
            output: '',
            status: 'running',
          };
          setActiveCommands((prev) => ({ ...prev, [data.id]: streamItem }));
          setAgentEvents((prev) => [
            ...prev,
            {
              id: data.id,
              type: 'command',
              commandStream: streamItem,
              timestamp: new Date().toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false }),
            },
          ]);
          break;
        }

        case 'command_chunk': {
          setActiveCommands((prev) => {
            const existing = prev[data.id];
            if (!existing) return prev;
            return {
              ...prev,
              [data.id]: {
                ...existing,
                output: data.replace ? data.text : existing.output + data.text,
              },
            };
          });
          setAgentEvents((prev) =>
            prev.map((ev) =>
              ev.id === data.id && ev.commandStream
                ? {
                    ...ev,
                    commandStream: {
                      ...ev.commandStream,
                      output: data.replace ? data.text : ev.commandStream.output + data.text,
                    },
                  }
                : ev
            )
          );
          break;
        }

        case 'command_finish': {
          const isSuccess =
            data.status === 'success' ||
            data.status === 'ok' ||
            data.status === 'done' ||
            data.status === 'recorded' ||
            data.status === 'pass' ||
            (data.exit_code === 0 && data.status !== 'error' && data.status !== 'timeout' && data.status !== 'denied');
          const commandStatus = isSuccess ? 'success' : 'failed';
          setActiveCommands((prev) => {
            const existing = prev[data.id];
            if (!existing) return prev;
            return {
              ...prev,
              [data.id]: {
                ...existing,
                status: commandStatus,
                exitCode: data.exit_code,
                durationMs: data.duration_ms,
              },
            };
          });
          setAgentEvents((prev) =>
            prev.map((ev) =>
              ev.id === data.id && ev.commandStream
                ? {
                    ...ev,
                    commandStream: {
                      ...ev.commandStream,
                      status: commandStatus,
                      exitCode: data.exit_code,
                      durationMs: data.duration_ms,
                    },
                  }
                : ev
            )
          );
          break;
        }

        case 'thinking_start': {
          setIsThinking(true);
          thinkingBufferRef.current = '';
          setThinkingBuffer('');
          break;
        }
        case 'thinking_chunk': {
          thinkingBufferRef.current = data.replace ? (data.text || '') : thinkingBufferRef.current + (data.text || '');
          setThinkingBuffer(thinkingBufferRef.current);
          break;
        }
        case 'thinking_end': {
          setIsThinking(false);
          const finalThinking = thinkingBufferRef.current;
          if (finalThinking) {
            setMessages((prev) => [
              ...prev,
              {
                id: String(Date.now() + Math.random()),
                sender: 'agent',
                text: '',
                thinking: finalThinking,
                timestamp: new Date().toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false }),
              },
            ]);
            thinkingBufferRef.current = '';
            setThinkingBuffer('');
          }
          break;
        }
        case 'activity': {
          setActivityMessage(data.message || null);
          break;
        }
        case 'status': {
          setStatus((prev) => ({ ...prev, ...data }));
          if (data.now?.objective && data.now.objective !== lastObjectiveRef.current) {
            lastObjectiveRef.current = data.now.objective;
            setAgentEvents((prev) => [...prev, {
              id: `objective-${Date.now()}-${Math.random()}`,
              type: 'objective',
              content: data.now.objective,
              timestamp: eventTimestamp(data.timestamp),
            }]);
          }
          break;
        }
        case 'approval_context': {
          if (data.purpose) {
            setApprovalContext(data as { purpose: string; target?: string; command: string; verdict: string; config_path?: string; config_version?: string; required_change?: string; expected_effect?: string });
          } else {
            setApprovalContext(null);
            setPendingChoice(null);
          }
          break;
        }
        case 'edit_text': {
          const initial = String(data.initial || '');
          setPendingEdit({ id: data.request_id, text: initial, isPolicy: initial.includes('automatic_methods:') });
          pendingPolicyRequest.current = null;
          setPolicyChat([]);
          setPolicyChatInput('');
          setPolicyChatBusy(false);
          setPolicyChatError(null);
          break;
        }
        case 'policy_proposal': {
          const pending = pendingPolicyRequest.current;
          if (!pending || pending.id !== data.request_id) break;
          pendingPolicyRequest.current = null;
          setPolicyChatBusy(false);
          setPolicyChat((previous) => [...previous, { id: `${data.request_id}-response`, sender: 'assistant', text: String(data.reason || 'Suggested policy change'), diff: String(data.diff || ''), proposed: data.diff ? String(data.proposed || '') : undefined, base: pending.base }]);
          break;
        }
        case 'policy_proposal_error': {
          if (pendingPolicyRequest.current?.id !== data.request_id) break;
          pendingPolicyRequest.current = null;
          setPolicyChatBusy(false);
          setPolicyChatError(String(data.message || 'The suggestion could not be prepared.'));
          break;
        }
        case 'workspace_files': {
          setWorkspaceFiles(Array.isArray(data.files) ? data.files : []);
          setWorkspaceError(data.error || null);
          break;
        }
        case 'workspace_file': {
          setSelectedWorkspaceFile({ name: data.name, content: data.content || '', image_data_url: data.image_data_url });
          setWorkspaceError(null);
          break;
        }
        case 'workspace_error': {
          pendingWorkspaceSave.current = null;
          setWorkspaceError(data.message || 'The engagement file could not be opened or saved.');
          break;
        }
        case 'workspace_saved': {
          const saved = pendingWorkspaceSave.current;
          if (saved && (saved.name === data.source_name || saved.name === data.name)) {
            setSelectedWorkspaceFile({ name: data.name, content: saved.content });
            pendingWorkspaceSave.current = null;
          }
          setWorkspaceError(null);
          break;
        }
        case 'script_answer': {
          setScriptDiscussion((previous) => [...previous, { name: data.name, question: data.question, answer: data.answer }]);
          break;
        }
        case 'split_mode': {
          setSplitMode(data.enabled);
          break;
        }
        case 'execution_state': {
          setExecutionState(data.state || 'idle');
          break;
        }
        case 'stop_requested': {
          setExecutionState('stopping');
          break;
        }
        case 'resume_waiting': {
          setResumeWaiting(Boolean(data.waiting));
          setIsInitializing(false);
          break;
        }
        case 'ask_prompt': {
          setIsInitializing(false);
          setPendingPrompt({
            id: data.request_id,
            prompt: data.prompt,
            default: data.default,
            placeholder: data.placeholder,
            secret: Boolean(data.secret),
          });
          break;
        }
        case 'ask_choice': {
          setIsInitializing(false);
          setPendingChoice({
            id: data.request_id,
            question: data.question,
            options: data.options,
            default: data.default,
          });
          break;
        }
        case 'select_list': {
          setPendingSelectList({
            requestId: data.request_id,
            title: data.title,
            options: data.options || [],
          });
          break;
        }
        case 'plan_mount': {
          setMessages((previous) => {
            const lastMessage = previous[previous.length - 1];
            const pendingThinking = lastMessage?.sender === 'agent' && lastMessage.thinking && !lastMessage.text
              ? lastMessage.thinking
              : undefined;
            const messagesWithoutPendingThinking = pendingThinking ? previous.slice(0, -1) : previous;
            const existingIndex = messagesWithoutPendingThinking.findIndex(
              (message) => message.kind === 'plan' && message.text === (data.markdown || ''),
            );
            const existing = existingIndex >= 0 ? messagesWithoutPendingThinking[existingIndex] : undefined;
            const planMessage: MessageItem = {
              ...existing,
              id: data.id,
              sender: 'agent',
              kind: 'plan',
              title: data.title || existing?.title || 'Plan',
              text: data.markdown || '',
              isMarkdown: true,
              thinking: pendingThinking || data.thinking || existing?.thinking,
              collapsed: true,
              timestamp: existing?.timestamp || eventTimestamp(data.timestamp),
            };
            if (existingIndex < 0) return [...messagesWithoutPendingThinking, planMessage];
            const updated = [...messagesWithoutPendingThinking];
            updated[existingIndex] = planMessage;
            return updated;
          });
          break;
        }
        case 'plan_collapse': {
          setMessages((previous) => previous.map((message) => message.id === data.id
            ? { ...message, title: data.title || message.title, collapsed: true }
            : message));
          break;
        }
        case 'plan_expand': {
          setMessages((previous) => previous.map((message) => message.id === data.id
            ? { ...message, title: data.title || message.title, collapsed: false }
            : message));
          break;
        }

        case 'error': {
          setIsInitializing(false);
          const msgText = data.message || 'An error occurred in the pentesting engine.';
          setMessages((prev) => [
            ...prev,
            {
              id: String(Date.now() + Math.random()),
              sender: 'system',
              text: `**Engine Notice**: ${msgText}`,
              isMarkdown: true,
              timestamp: new Date().toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false }),
            },
          ]);
          break;
        }

        case 'engine_exit': {
          if (data.generation <= lastEngineExit.current) break;
          lastEngineExit.current = data.generation;
          setIsInitializing(false);
          if (data.reason === 'DB_UNAVAILABLE') {
            setDatabaseUnavailable(true);
          } else {
            setMessages((prev) => [
              ...prev,
              {
                id: String(Date.now() + Math.random()),
                sender: 'system',
                text: '**Dylen Rift disconnected**\n\nThe engine stopped. Quit and reopen Dylen Rift to continue.',
                isMarkdown: true,
                timestamp: new Date().toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false }),
              },
            ]);
          }
          setExecutionState('idle');
          setIsThinking(false);
          setThinkingBuffer('');
          thinkingBufferRef.current = '';
          setActivityMessage(null);
          break;
        }
      }
    });

    const unsubMenu = window.dylen.onMenuAction?.((action) => {
      if (action === 'new_session') {
        handleNewSession();
      }
    });

    window.dylen.sendToEngine({ type: 'ready', instance_id: rendererInstanceId });

    return () => {
      unsubscribe();
      unsubMenu?.();
    };
  }, []);

  const handleSendPrompt = (requestId: string, value: string) => {
    if (!pendingPrompt?.secret) setMessages((prev) => [
      ...prev,
      {
        id: String(Date.now()),
        sender: 'user',
        text: value,
        timestamp: new Date().toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false }),
      },
    ]);
    setPendingPrompt(null);
    window.dylen?.sendToEngine({
      type: 'response',
      request_id: requestId,
      value,
    });
  };

  const handleDirectMessage = (text: string) => {
    setMessages((prev) => [
      ...prev,
      {
        id: String(Date.now()),
        sender: 'user',
        text,
        timestamp: new Date().toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hour12: false }),
      },
    ]);
    if (pendingPrompt && !pendingChoice) {
      const pId = pendingPrompt.id;
      setPendingPrompt(null);
      window.dylen?.sendToEngine({
        type: 'response',
        request_id: pId,
        value: text,
      });
    } else {
      window.dylen?.sendToEngine({
        type: 'action',
        action: 'chat',
        value: text,
      });
    }
  };

  const handleSelectChoice = (requestId: string, key: string) => {
    setPendingChoice(null);
    setApprovalContext(null);
    window.dylen?.sendToEngine({
      type: 'response',
      request_id: requestId,
      value: key,
    });
  };

  const handleSelectListOption = (requestId: string, key: string | null) => {
    setPendingSelectList(null);
    window.dylen?.sendToEngine({
      type: 'response',
      request_id: requestId,
      value: key,
    });
  };

  const handleSelectModel = (modelId: string) => {
    setStatus((prev) => ({ ...prev, model: modelId }));
    window.dylen?.sendToEngine({
      type: 'set_model',
      model: modelId,
    });
  };

  const handleSelectThinkingLevel = (level: string) => {
    setStatus((prev) => ({ ...prev, thinking_level: level }));
    window.dylen?.sendToEngine({
      type: 'set_thinking_level',
      level,
    });
  };

  const handleSelectPermissionPreset = (preset: 'ask' | 'auto' | 'configured') => {
    setStatus((prev) => ({ ...prev, permissions: preset }));
    window.dylen?.sendToEngine({
      type: 'set_permission',
      preset,
    });
  };

  const handleSelectExperience = (experience: 'professional' | 'learning') => {
    setStatus((prev) => ({ ...prev, experience }));
    window.dylen?.sendToEngine({ type: 'set_experience', experience });
  };

  const handleOpenActivity = (actionId: number) => {
    setActiveTab('chat');
    setSplitMode(true);
    setActivityFocus((previous) => ({ actionId, nonce: (previous?.nonce ?? 0) + 1 }));
  };

  const handlePolicyChatSubmit = () => {
    const request = policyChatInput.trim();
    if (!request || !pendingEdit || policyChatBusy) return;
    const requestId = `policy-${Date.now()}-${Math.random()}`;
    pendingPolicyRequest.current = { id: requestId, base: pendingEdit.text };
    setPolicyChat((previous) => [...previous, { id: requestId, sender: 'user', text: request }]);
    setPolicyChatInput('');
    setPolicyChatError(null);
    setPolicyChatBusy(true);
    window.dylen?.sendToEngine({ type: 'policy_propose', request_id: requestId, source: pendingEdit.text, request });
  };

  const handleApplyPolicySuggestion = (entry: PolicyChatEntry) => {
    if (!pendingEdit || !entry.proposed || entry.base !== pendingEdit.text) {
      setPolicyChatError('The draft changed after this suggestion. Ask again using the current draft.');
      return;
    }
    setPendingEdit({ ...pendingEdit, text: entry.proposed });
    setPolicyChat((previous) => previous.map((item) => item.id === entry.id ? { ...item, applied: true } : item));
    setPolicyChatError(null);
  };

  const handleSelectSession = (sessionId: string) => {
    setActiveTab('chat');
    setFilesOpen(false);
    setSelectedWorkspaceFile(null);
    setWorkspaceFiles([]);
    if (pendingSelectList) {
      handleSelectListOption(pendingSelectList.requestId, sessionId);
      return;
    }
    if (sessionId.startsWith('scope:')) {
      prepareCommand(`/scope ${sessionId.replace('scope:', '')}`);
    } else if (sessionId.startsWith('hist:')) {
      const sess = sessions.find((s) => s.id === sessionId);
      if (sess) {
        prepareCommand(sess.title);
      }
    } else {
      window.dylen?.sendToEngine({
        type: 'resume_session',
        session_id: sessionId,
      });
    }
  };

  const handleNewSession = () => {
    setFilesOpen(false);
    setSelectedWorkspaceFile(null);
    setWorkspaceFiles([]);
    window.dylen?.sendToEngine({ type: 'new_session' });
  };

  const handleStop = () => {
    // Optimistic stopping state: the run stops as soon as the engine sees the request.
    setExecutionState('stopping');
    window.dylen?.sendToEngine({ type: 'stop' });
  };

  const terminalActionIds = useMemo(() => new Set(terminalJobs.map((job) => job.actionId)), [terminalJobs]);
  const openTerminalForAction = (actionId: number) => {
    const job = terminalJobs.find((item) => item.actionId === actionId);
    if (!job) return;
    setSelectedTerminalJobId(job.jobId);
    setTerminalOpen(true);
    setActiveTab('chat');
  };
  const openPolicySettings = () => {
    terminalWorkspace.actions.refresh();
    setPolicyOpen(true);
  };

  const handleRetryDatabase = () => {
    setDatabaseUnavailable(false);
    setIsInitializing(true);
    window.dylen?.sendToEngine({ type: 'restart_engine', instance_id: rendererInstanceId });
  };

  /** Prepare a command for review in the composer without submitting it. */
  const prepareCommand = (text: string) => {
    setActiveTab('chat');
    setComposerDraft({ text, revision: Date.now() });
  };

  /** Keep ordinary composer text with the session across workspace views. */
  const updateSessionDraft = (text: string) => {
    setSessionDrafts((previous) => ({ ...previous, [currentSessionId]: text }));
  };

  if (databaseUnavailable) {
    return (
      <div className="splash-screen startup-recovery-screen app-region-drag">
        <section className="startup-recovery app-region-no-drag" role="alert" aria-labelledby="database-unavailable-title">
          <img src={dylenLogo} alt="" className="splash-logo" />
          <h1 id="database-unavailable-title">PostgreSQL isn’t ready</h1>
          <p>Dylen Rift couldn’t connect to or prepare its database, which it needs to start.</p>
          <div className="startup-recovery-instructions">
            <p>If you use Dylen Rift’s Docker setup, start Docker or OrbStack. Then run this in a terminal from the Dylen Rift project folder:</p>
            <code>docker compose up -d postgres</code>
          </div>
          <p>If you use a separate database, check that it’s running and that <code>DYLEN_PT_DATABASE_URL</code> is correct. Restart Dylen Rift after changing environment variables.</p>
          <button type="button" onClick={handleRetryDatabase}>Try again</button>
        </section>
      </div>
    );
  }

  return (
    <div className="flex h-screen w-screen overflow-hidden font-sans select-none bg-theme-primary text-theme-main">
      {/* Sidebar: Spans full height on the left, housing native macOS window controls */}
      {sidebarOpen && <Sidebar
        activeTab={activeTab}
        setActiveTab={setActiveTab}
        sessions={sessions}
        currentSessionId={currentSessionId}
        onSelectSession={handleSelectSession}
        onNewSession={handleNewSession}
        onRefreshSessions={() => window.dylen?.sendToEngine({ type: 'get_catalogs' })}
        onCollapse={() => setSidebarOpen(false)}
        onHelp={() => { setActiveTab('chat'); window.dylen?.sendToEngine({ type: 'help' }); }}
      />}

      {/* Main Workspace: Top header aligned with sidebar top row */}
      <div className="flex-1 flex flex-col h-full overflow-hidden min-w-0">
        <TitleBar
          currentTheme={currentThemeId}
          themeMode={themeMode}
          sidebarOpen={sidebarOpen}
          experience={status.experience}
          nowTitle={status.now?.objective || ((!status.phase || status.phase === 'onboarding' || status.phase === 'scoping') ? 'Define the authorized target' : 'Choose the next objective')}
          nowOpen={nowOpen}
          canStop={executionState !== 'idle' || Boolean(pendingChoice)}
          stopping={executionState === 'stopping'}
          canEditPolicy={Boolean(status.policy_version)}
          terminalOpen={terminalOpen}
          onToggleNow={() => setNowOpen((open) => !open)}
          onStop={handleStop}
          onEditPolicy={openPolicySettings}
          onToggleTerminal={() => { if (!terminalOpen) terminalWorkspace.actions.refresh(); setTerminalOpen((open) => !open); }}
          onOpenFiles={() => { setSelectedWorkspaceFile(null); setWorkspaceFiles([]); setWorkspaceError(null); setFilesOpen(true); window.dylen?.sendToEngine({ type: 'workspace_files' }); }}
          onSelectExperience={handleSelectExperience}
          onOpenSidebar={() => setSidebarOpen(true)}
          splitMode={splitMode}
          activeTab={activeTab}
          onSelectTheme={handleSelectTheme}
          onToggleDark={handleToggleThemeMode}
          onToggleSplit={() => setSplitMode(!splitMode)}
          onSwapPanels={() => setPanelsSwapped((previous) => !previous)}
        />

        {activeTab === 'chat' && nowOpen && <section className="now-panel is-open" aria-label="Current investigation">
          {status.now?.hypothesis && <p className="now-hypothesis">{status.now.hypothesis}</p>}
          <div className="now-grid"><div><span>Current action</span><strong>{status.now?.current_action || activityMessage || 'Waiting for a decision'}</strong></div><div><span>Latest result</span><strong>{latestResultText(status.now?.last_evidence) || 'No result yet'}</strong></div><div><span>Next checkpoint</span><strong>{status.now?.next_checkpoint || status.now?.next_proposed_step || 'After the next observation'}</strong></div></div>
          <div className="now-footer"><span>Scope: {status.now?.scope || 'Confirm target before testing'}</span>{status.policy_version && <span>Policy {status.policy_version}</span>}{status.now?.unresolved_questions?.length ? <span>{status.now.unresolved_questions.length} open question{status.now.unresolved_questions.length === 1 ? '' : 's'}</span> : null}</div>
        </section>}

        <main className="flex-1 flex overflow-hidden">
          {activeTab === 'chat' && (
            <div className="workspace-with-dock">
            <SplitWorkspace split={splitMode} swapped={panelsSwapped} conversation={
                <ChatView
                  key={currentSessionId}
                  draft={composerDraft}
                  onDraftConsumed={() => setComposerDraft(null)}
                  inputText={sessionDrafts[currentSessionId] ?? ''}
                  onInputTextChange={updateSessionDraft}
                  messages={messages}
                  isOnboarding={!status.phase || status.phase === 'onboarding' || status.phase === 'scoping'}
                  resumeWaiting={resumeWaiting}
                  pendingPrompt={pendingPrompt}
                  pendingChoice={pendingChoice}
                  approvalContext={approvalContext}
                  pendingSelectList={pendingSelectList}
                  activityMessage={activityMessage}
                  isThinking={isThinking}
                  thinkingBuffer={thinkingBuffer}
                  modelName={status.model || 'deepseek-v4.1-flash'}
                  thinkingLevel={status.thinking_level || 'medium'}
                  permissionsPreset={status.permissions || 'ask'}
                  models={models}
                  executionState={executionState}
                  onSelectModel={handleSelectModel}
                  onSelectThinkingLevel={handleSelectThinkingLevel}
                  onSelectPermissionPreset={handleSelectPermissionPreset}
                  onSendPrompt={handleSendPrompt}
                  onDirectMessage={handleDirectMessage}
                  onSelectChoice={handleSelectChoice}
                  onSelectListOption={handleSelectListOption}
                  onStopExecution={handleStop}
                  onOpenActivity={handleOpenActivity}
                />
              } activity={<AgentPanel events={agentEvents} focusAction={activityFocus} terminalActionIds={terminalActionIds} onOpenTerminal={openTerminalForAction} />} />
            {terminalOpen && <TerminalDock workspace={terminalWorkspace} jobs={terminalJobs} selectedJobId={selectedTerminalJobId} onSelectJob={setSelectedTerminalJobId} onHide={() => setTerminalOpen(false)} />}
            </div>
          )}

          {activeTab === 'coverage' && (
            <CoverageMatrix summary={status.coverage} rows={status.coverage_matrix || []} onViewStatus={() => { setActiveTab('chat'); window.dylen?.sendToEngine({ type: 'status' }); }} />
          )}
          {policyOpen && <dialog ref={policyDialogRef} className="policy-settings" aria-labelledby="policy-settings-title" onCancel={() => setPolicyOpen(false)}>
            <header><h2 id="policy-settings-title">Engagement policy</h2><p>Set the request rate for all target tools in this engagement.</p></header>
            {terminalWorkspace.view.error && <p role="alert">{terminalWorkspace.view.error}</p>}
            <RateLimitControl rate={terminalWorkspace.view.rate} budget={terminalWorkspace.view.budget} suspended={terminalWorkspace.view.suspended} waiting={terminalWorkspace.view.waiting} queue={terminalWorkspace.view.queue} pendingException={terminalWorkspace.view.pendingException} onReviewRate={terminalWorkspace.actions.reviewRate} />
            <footer><button type="button" onClick={() => { setPolicyOpen(false); window.dylen?.sendToEngine({ type: 'policy_edit' }); }}>Edit full policy</button><button type="button" onClick={() => setPolicyOpen(false)}>Close</button></footer>
          </dialog>}
          {pendingEdit && <div className="editor-backdrop" role="dialog" aria-modal="true" aria-label="Edit YAML">
            <div className={`editor-panel ${pendingEdit.isPolicy ? 'has-policy-chat' : ''}`}>
              <header><h2>{pendingEdit.isPolicy ? 'Edit engagement policy' : 'Edit plan'}</h2><p>Review the complete YAML before saving. Changes are checked and confirmed before they take effect.</p></header>
              <div className="policy-editor-layout">
                <PlanEditor value={pendingEdit.text} onChange={(value) => setPendingEdit((current) => current ? { ...current, text: value } : current)} />
                {pendingEdit.isPolicy && <aside className="policy-chat" aria-label="Policy editing chat">
                  <header><strong>Ask for a change</strong><p>Describe what you want. Suggestions update the draft only when you apply them.</p></header>
                  <div className="policy-chat-history" aria-live="polite" ref={policyChatHistory}>
                    {policyChat.length === 0 && <p className="policy-chat-empty">For example: “Limit automatic requests to 20.”</p>}
                    {policyChat.map((entry) => <div key={entry.id} className={`policy-chat-entry is-${entry.sender}`}><p>{entry.text}</p>{entry.diff && <pre>{entry.diff}</pre>}{entry.proposed && <button type="button" disabled={entry.applied} onClick={() => handleApplyPolicySuggestion(entry)}>{entry.applied ? 'Added to draft' : 'Apply to draft'}</button>}</div>)}
                    {policyChatBusy && <p className="policy-chat-working">Preparing a suggestion…</p>}
                  </div>
                  {policyChatError && <p className="policy-chat-error" role="alert">{policyChatError}</p>}
                  <form onSubmit={(event) => { event.preventDefault(); handlePolicyChatSubmit(); }}><label htmlFor="policy-chat-input">Requested change</label><textarea id="policy-chat-input" value={policyChatInput} onChange={(event) => setPolicyChatInput(event.target.value)} disabled={policyChatBusy} rows={3} placeholder="Describe a policy change…" /><button type="submit" disabled={policyChatBusy || !policyChatInput.trim()}>Suggest change</button></form>
                </aside>}
              </div>
              <footer>
                <button type="button" onClick={() => { window.dylen?.sendToEngine({ type: 'response', request_id: pendingEdit.id, value: null }); pendingPolicyRequest.current = null; setPendingEdit(null); }}>Cancel</button>
                <button type="button" onClick={() => { window.dylen?.sendToEngine({ type: 'response', request_id: pendingEdit.id, value: pendingEdit.text }); pendingPolicyRequest.current = null; setPendingEdit(null); }}>Save changes</button>
              </footer>
            </div>
          </div>}
          {filesOpen && <EngagementFiles key={currentSessionId} files={workspaceFiles} selected={selectedWorkspaceFile} discussion={scriptDiscussion} error={workspaceError} onClose={() => { setFilesOpen(false); setSelectedWorkspaceFile(null); }} onOpen={(name) => window.dylen?.sendToEngine({ type: 'workspace_read', name })} onSave={(name, content) => { pendingWorkspaceSave.current = { name, content }; window.dylen?.sendToEngine({ type: 'workspace_save', name, content }); }} onAsk={(name, question) => window.dylen?.sendToEngine({ type: 'script_question', name, question })} onRun={(name) => { setFilesOpen(false); setSelectedWorkspaceFile(null); window.dylen?.sendToEngine({ type: 'workspace_run', name }); }} />}
        </main>
      </div>

      {isInitializing && (
        <div className="splash-screen app-region-drag" role="status" aria-live="polite">
          <div className="splash-brand app-region-no-drag">
            <img src={dylenLogo} alt="" className="splash-logo" />
            <h1 className="splash-title">Dylen Rift</h1>
            <div className="splash-status">
              <span className="splash-spinner" aria-hidden="true" />
              <span>Loading session…</span>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
export default App;
