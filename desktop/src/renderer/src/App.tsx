import React, { useState, useEffect } from 'react';
import { TitleBar } from './components/TitleBar';
import { Sidebar, SessionThread } from './components/Sidebar';
import { ChatView } from './components/ChatView';
import { AgentPanel, AgentEventItem, CommandStreamItem } from './components/AgentPanel';
import { PlanView } from './components/PlanView';
import { ModelItem } from './components/ModelPickerPopover';
import { CoverageMatrix } from './components/CoverageMatrix';
import { MessageItem, PendingPrompt, PendingChoice, ChoiceOption, PlanData, StatusState } from './types';

declare global {
  interface Window {
    dylen?: {
      sendToEngine: (payload: Record<string, unknown>) => void;
      onEngineEvent: (callback: (event: { event: string; data: Record<string, any> }) => void) => () => void;
      onMenuAction?: (callback: (action: string) => void) => () => void;
      setThemeMode?: (isDark: boolean) => void;
    };
  }
}

export const App: React.FC = () => {
  const [currentThemeId, setCurrentThemeId] = useState<string>(
    () => localStorage.getItem('dylen_theme') || 'focus'
  );
  const [themeMode, setThemeMode] = useState<'system' | 'dark' | 'light'>(
    () => (localStorage.getItem('dylen_mode') as any) || 'system'
  );
  const [systemPrefersDark, setSystemPrefersDark] = useState<boolean>(() =>
    typeof window !== 'undefined' && window.matchMedia
      ? window.matchMedia('(prefers-color-scheme: dark)').matches
      : true
  );

  const [splitMode, setSplitMode] = useState<boolean>(true);
  const [activeTab, setActiveTab] = useState<'chat' | 'plan' | 'coverage'>('chat');

  const [messages, setMessages] = useState<MessageItem[]>([]);
  const [agentEvents, setAgentEvents] = useState<AgentEventItem[]>([]);
  const [activeCommands, setActiveCommands] = useState<Record<string, CommandStreamItem>>({});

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
      reasoningLevels: ['off', 'on'],
      defaultReasoning: 'on',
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
      id: 'mimo-v2.5-pro',
      name: 'MiMo V2.5 Pro',
      family: 'mimo',
      reasoningLevels: ['low', 'medium', 'high'],
      defaultReasoning: 'medium',
      description: 'Pro-tier multi-modal reasoning engine.',
    },
    {
      id: 'qwen3.8-max',
      name: 'Qwen 3.8 Max',
      family: 'qwen',
      reasoningLevels: ['low', 'medium', 'high'],
      defaultReasoning: 'medium',
      description: 'Anthropic-wire compatible Qwen 3.8 high-capacity model.',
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
  const [pendingSelectList, setPendingSelectList] = useState<{
    requestId: string;
    title: string;
    options: ChoiceOption[];
  } | null>(null);

  const [status, setStatus] = useState<StatusState>({
    model: 'deepseek-v4.1-flash',
    phase: 'scoping',
    permissions: 'ask',
    coverage: '0%',
  });
  const [executionState, setExecutionState] = useState<string>('idle');
  const [activityMessage, setActivityMessage] = useState<string | null>(null);
  const [isThinking, setIsThinking] = useState(false);
  const [thinkingBuffer, setThinkingBuffer] = useState('');
  const [planData, setPlanData] = useState<PlanData | null>(null);
  const [planMarkdown, setPlanMarkdown] = useState<string | null>(null);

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
    const themeId = currentThemeId === 'essential' ? 'focus' : currentThemeId;
    document.documentElement.setAttribute('data-color-theme', themeId);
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

  useEffect(() => {
    if (!window.dylen) {
      setMessages([
        {
          id: 'bridge_error',
          sender: 'agent',
          text: "⚠️ **Desktop Bridge Not Connected**\n\nThe Electron bridge (`window.dylen`) was not detected. Please ensure the app is running in Electron (`make dev` or `npm --prefix desktop run dev`).",
          isMarkdown: true,
          timestamp: new Date().toLocaleTimeString(),
        },
      ]);
      return;
    }

    const unsubscribe = window.dylen.onEngineEvent(({ event, data }) => {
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

        case 'sessions_catalog': {
          if (data.sessions && Array.isArray(data.sessions)) {
            setSessions(data.sessions);
          }
          if (data.current_id) {
            setCurrentSessionId(data.current_id);
          }
          break;
        }

        case 'session_resumed': {
          setCurrentSessionId(data.session_id);
          setMessages([]);
          setAgentEvents([]);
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
                timestamp: new Date().toLocaleTimeString(),
              },
            ]);
          } else {
            setMessages((prev) => {
              const lastMsg = prev[prev.length - 1];
              if (lastMsg && lastMsg.sender === 'agent') {
                const updated = [...prev];
                updated[updated.length - 1] = {
                  ...lastMsg,
                  text: `${lastMsg.text}\n\n${data.content}`.trim(),
                  isMarkdown: Boolean(lastMsg.isMarkdown || data.is_markdown),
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
                  timestamp: new Date().toLocaleTimeString(),
                },
              ];
            });
          }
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
              timestamp: new Date().toLocaleTimeString(),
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
                output: existing.output + data.text,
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
                      output: ev.commandStream.output + data.text,
                    },
                  }
                : ev
            )
          );
          break;
        }

        case 'command_finish': {
          setActiveCommands((prev) => {
            const existing = prev[data.id];
            if (!existing) return prev;
            return {
              ...prev,
              [data.id]: {
                ...existing,
                status: data.status === 'success' ? 'success' : 'failed',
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
                      status: data.status === 'success' ? 'success' : 'failed',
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
          thinkingBufferRef.current += (data.text || '');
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
                timestamp: new Date().toLocaleTimeString(),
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
        case 'ask_prompt': {
          setPendingPrompt({
            id: data.request_id,
            prompt: data.prompt,
            default: data.default,
            placeholder: data.placeholder,
          });
          break;
        }
        case 'ask_choice': {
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
          setPlanMarkdown(data.markdown || null);
          setPlanData((prev) => ({
            id: data.id,
            title: data.title,
            steps: prev?.steps || [],
          }));
          break;
        }
        case 'plan_progress': {
          setPlanData((prev) => ({
            id: prev?.id || 'default',
            title: prev?.title || 'Execution Plan',
            phase: data.phase,
            total_steps: data.total_steps,
            steps: data.steps,
          }));
          break;
        }

        case 'error': {
          const msgText = data.message || 'An error occurred in the pentesting engine.';
          setMessages((prev) => [
            ...prev,
            {
              id: String(Date.now() + Math.random()),
              sender: 'agent',
              text: `⚠️ **Engine Notice**: ${msgText}`,
              isMarkdown: true,
              timestamp: new Date().toLocaleTimeString(),
            },
          ]);
          break;
        }

        case 'engine_exit': {
          const code = data.code ?? 'unknown';
          const errDetail = data.error ? `\n\n\`\`\`\n${data.error}\n\`\`\`` : '';
          setMessages((prev) => [
            ...prev,
            {
              id: String(Date.now() + Math.random()),
              sender: 'agent',
              text: `⚠️ **Pentesting Engine Disconnected** (Exit code: ${code}).\n\nEnsure PostgreSQL is running (\`docker compose up -d postgres\` or \`make up\`) and your environment is configured.${errDetail}`,
              isMarkdown: true,
              timestamp: new Date().toLocaleTimeString(),
            },
          ]);
          setExecutionState('idle');
          break;
        }
      }
    });

    const unsubMenu = window.dylen.onMenuAction?.((action) => {
      if (action === 'new_session') {
        handleNewSession();
      }
    });

    window.dylen.sendToEngine({ type: 'ready' });
    window.dylen.sendToEngine({ type: 'get_catalogs' });

    return () => {
      unsubscribe();
      unsubMenu?.();
    };
  }, []);

  const handleSendPrompt = (requestId: string, value: string) => {
    setMessages((prev) => [
      ...prev,
      {
        id: String(Date.now()),
        sender: 'user',
        text: value,
        timestamp: new Date().toLocaleTimeString(),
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
        timestamp: new Date().toLocaleTimeString(),
      },
    ]);
    if (pendingPrompt) {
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

  const handleSelectSession = (sessionId: string) => {
    if (pendingSelectList) {
      handleSelectListOption(pendingSelectList.requestId, sessionId);
      return;
    }
    if (sessionId.startsWith('scope:')) {
      handleDirectMessage(`/scope ${sessionId.replace('scope:', '')}`);
    } else if (sessionId.startsWith('hist:')) {
      const sess = sessions.find((s) => s.id === sessionId);
      if (sess) {
        handleDirectMessage(sess.title);
      }
    } else {
      window.dylen?.sendToEngine({
        type: 'resume_session',
        session_id: sessionId,
      });
    }
  };

  const handleNewSession = () => {
    setActiveTab('chat');
    setCurrentSessionId('');
    setMessages([]);
    setAgentEvents([]);
    setPendingPrompt(null);
    setPendingChoice(null);
    setPendingSelectList(null);
    window.dylen?.sendToEngine({ type: 'new_session' });
  };

  const handlePause = () => {
    window.dylen?.sendToEngine({ type: 'pause' });
  };

  const handleStop = () => {
    window.dylen?.sendToEngine({ type: 'stop' });
  };

  const handleResume = () => {
    window.dylen?.sendToEngine({ type: 'resume_state' });
  };

  return (
    <div className="flex h-screen w-screen overflow-hidden font-sans select-none bg-theme-primary text-theme-main">
      {/* Sidebar: Spans full height on the left, housing native macOS window controls */}
      <Sidebar
        activeTab={activeTab}
        setActiveTab={setActiveTab}
        status={status}
        executionState={executionState}
        sessions={sessions}
        currentSessionId={currentSessionId}
        onSelectSession={handleSelectSession}
        onNewSession={handleNewSession}
        onRefreshSessions={() => window.dylen?.sendToEngine({ type: 'get_catalogs' })}
        onPause={handlePause}
        onStop={handleStop}
        onResume={handleResume}
      />

      {/* Main Workspace: Top header aligned with sidebar top row */}
      <div className="flex-1 flex flex-col h-full overflow-hidden min-w-0">
        <TitleBar
          currentTheme={currentThemeId}
          themeMode={themeMode}
          isDark={isDark}
          splitMode={splitMode}
          activeTab={activeTab}
          onSelectTheme={handleSelectTheme}
          onToggleDark={handleToggleThemeMode}
          onToggleSplit={() => setSplitMode(!splitMode)}
        />

        <main className="flex-1 flex overflow-hidden">
          {activeTab === 'chat' && (
            <div className="flex-1 flex h-full overflow-hidden">
              <div className="flex-1 flex flex-col h-full overflow-hidden">
                <ChatView
                  messages={messages}
                  pendingPrompt={pendingPrompt}
                  pendingChoice={pendingChoice}
                  pendingSelectList={pendingSelectList}
                  activityMessage={activityMessage}
                  isThinking={isThinking}
                  thinkingBuffer={thinkingBuffer}
                  modelName={status.model || 'deepseek-v4.1-flash'}
                  thinkingLevel={status.thinking_level || 'xhigh'}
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
                />
              </div>

              {splitMode && (
                <div className="w-[45%] h-full flex flex-col overflow-hidden">
                  <AgentPanel events={agentEvents} />
                </div>
              )}
            </div>
          )}

          {activeTab === 'plan' && (
            <PlanView
              planData={planData}
              planMarkdown={planMarkdown}
            />
          )}

          {activeTab === 'coverage' && (
            <CoverageMatrix />
          )}
        </main>
      </div>
    </div>
  );
};
export default App;
