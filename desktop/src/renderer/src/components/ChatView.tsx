import React, { useState, useRef, useEffect } from 'react';
import { ArrowUp, ArrowDown, CaretDown as ChevronDown, CaretRight as ChevronRight, CircleNotch as Loader2, Copy, Check, Shield, ShieldCheck, Hand, ListBullets, ArrowRight, Compass, UserCircle, Info, Brain, Play, ClipboardText, Square } from '@phosphor-icons/react';
import { MessageItem, PendingPrompt, PendingChoice, ChoiceOption } from '../types';
import { MarkdownContent } from './MarkdownContent';
import { CodeEditor } from './CodeEditor';
import { ModelItem, ModelPickerPopover, getModelReasoningLevels } from './ModelPickerPopover';
import { ApprovalModal } from './ApprovalModal';
import { SelectListModal } from './SelectListModal';
import dylenLogo from '../assets/logo/rift.png';

interface ChatViewProps {
  draft?: { text: string; revision: number } | null;
  onDraftConsumed: () => void;
  inputText: string;
  onInputTextChange: (text: string) => void;
  messages: MessageItem[];
  isOnboarding: boolean;
  resumeWaiting: boolean;
  pendingPrompt: PendingPrompt | null;
  pendingChoice?: PendingChoice | null;
  approvalContext?: { purpose: string; target?: string; command: string; verdict: string; config_path?: string; config_version?: string; required_change?: string; expected_effect?: string } | null;
  pendingSelectList?: { requestId: string; title: string; options: ChoiceOption[] } | null;
  activityMessage: string | null;
  isThinking: boolean;
  thinkingBuffer: string;
  modelName: string;
  thinkingLevel?: string;
  permissionsPreset: string;
  models: ModelItem[];
  executionState?: string;
  onSelectModel: (modelId: string) => void;
  onSelectThinkingLevel?: (level: string) => void;
  onSelectPermissionPreset: (preset: 'ask' | 'auto' | 'configured') => void;
  onSendPrompt: (requestId: string, value: string) => void;
  onDirectMessage: (text: string) => void;
  onSelectChoice?: (requestId: string, key: string) => void;
  onSelectListOption?: (requestId: string, key: string | null) => void;
  onStopExecution?: () => void;
  onOpenActivity: (actionId: number) => void;
}

const SLASH_COMMANDS = [
  { command: '/coach', desc: 'Ask why, or guide the next step' },
  { command: '/status', desc: 'Review target, phase, and coverage' },
  { command: '/research', desc: 'Open the research workflow' },
  { command: '/test', desc: 'Open the testing workflow' },
  { command: '/report', desc: 'Create a report from this engagement' },
  { command: '/usage', desc: 'Review model usage and cache hits' },
];

const PERMISSIONS = [
  { id: 'auto' as const, name: 'Standard policy', desc: 'Run bounded discovery automatically; review shell actions.' },
  { id: 'ask' as const, name: 'Always ask', desc: 'Review every permitted action before it runs.' },
];

/** Keep a generated plan beside its review controls in the conversation. */
const InlinePlanMessage: React.FC<{ message: MessageItem }> = ({ message }) => {
  const [isOpen, setIsOpen] = useState(!message.collapsed);
  const [view, setView] = useState<'rendered' | 'markdown'>('rendered');
  const title = (message.title || 'Plan').replace(/^▶\s*/, '').replace(/^📋\s*/, '');

  useEffect(() => {
    setIsOpen(!message.collapsed);
  }, [message.collapsed]);

  return (
    <article className="inline-plan" data-plan-id={message.id}>
      <details open={isOpen} onToggle={(event) => setIsOpen(event.currentTarget.open)}>
        <summary>
          <span className="inline-plan-title"><ClipboardText size={17} /><span>{title}</span></span>
          <span className="inline-plan-meta"><time>{message.timestamp}</time>{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span>
        </summary>
        <div className="inline-plan-document markdown-body">
          <div className="editor-tabs" role="tablist" aria-label="Plan view"><button type="button" role="tab" aria-selected={view === 'rendered'} onClick={() => setView('rendered')}>View</button><button type="button" role="tab" aria-selected={view === 'markdown'} onClick={() => setView('markdown')}>Markdown</button></div>
          {message.thinking && <details className="inline-plan-thinking">
            <summary><span><Brain size={14} />Thoughts</span><ChevronRight size={13} /></summary>
            <div className="reasoning-content">{message.thinking}</div>
          </details>}
          {view === 'rendered' ? <MarkdownContent>{message.text}</MarkdownContent> : <CodeEditor value={message.text} language="markdown" readOnly />}
        </div>
      </details>
    </article>
  );
};

/** Conversation, decisions, and composition share one readable column. */
export const ChatView: React.FC<ChatViewProps> = ({ draft, onDraftConsumed, inputText, onInputTextChange, messages, isOnboarding, resumeWaiting, pendingPrompt, pendingChoice = null, approvalContext = null, pendingSelectList = null, activityMessage, isThinking, thinkingBuffer, modelName, thinkingLevel = 'medium', permissionsPreset, models, executionState = 'idle', onSelectModel, onSelectThinkingLevel, onSelectPermissionPreset, onSendPrompt, onDirectMessage, onSelectChoice, onSelectListOption, onStopExecution, onOpenActivity }) => {
  const [secretAnswer, setSecretAnswer] = useState<{ promptId: string; text: string } | null>(null);
  const [liveThinkingOpen, setLiveThinkingOpen] = useState(true);
  const [isFollowing, setIsFollowing] = useState(true);
  const [openThinkingMap, setOpenThinkingMap] = useState<Record<string, boolean>>({});
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [copyError, setCopyError] = useState<string | null>(null);
  const [openMenu, setOpenMenu] = useState<'commands' | 'permissions' | 'models' | null>(null);
  const composerRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const feedRef = useRef<HTMLDivElement>(null);
  const followTranscript = useRef(true);
  const copyTimer = useRef<ReturnType<typeof setTimeout>>();
  const hasDecision = Boolean(pendingChoice || pendingSelectList);
  const secretPrompt = pendingPrompt?.secret && !pendingChoice ? pendingPrompt : null;
  const secretPromptId = secretPrompt?.id;
  const secretText = secretAnswer && secretAnswer.promptId === secretPromptId ? secretAnswer.text : '';
  const composerText = secretPrompt ? secretText : inputText;
  const isRunning = executionState !== 'idle';
  const isIntroduction = isOnboarding && !messages.some((message) => message.sender === 'user') && !resumeWaiting && !hasDecision && !isRunning && !isThinking;
  const currentModel = models.find((model) => model.id === modelName || modelName.includes(model.id));
  const effort = getModelReasoningLevels(currentModel, modelName).find((level) => level.key.toLowerCase() === thinkingLevel.toLowerCase() || level.label.toLowerCase() === thinkingLevel.toLowerCase());
  const permission = PERMISSIONS.find((preset) => preset.id === permissionsPreset.toLowerCase());
  const commandQuery = !secretPrompt && inputText.startsWith('/') ? inputText.toLowerCase() : '';
  const commands = SLASH_COMMANDS.filter((item) => `${item.command} ${item.desc}`.toLowerCase().includes(commandQuery));

  useEffect(() => {
    if (draft) {
      onInputTextChange(draft.text);
      textareaRef.current?.focus();
      onDraftConsumed();
    }
  }, [draft, onDraftConsumed, onInputTextChange]);

  useEffect(() => {
    setSecretAnswer(null);
  }, [secretPromptId]);

  useEffect(() => {
    const textarea = textareaRef.current;
    if (textarea) {
      textarea.style.height = 'auto';
      textarea.style.height = `${Math.min(textarea.scrollHeight, 180)}px`;
    }
  }, [inputText, secretPromptId]);

  useEffect(() => {
    const feed = feedRef.current;
    if (!followTranscript.current || !feed) return;
    feed.scrollTop = feed.scrollHeight;
  }, [messages, thinkingBuffer, activityMessage, pendingChoice]);

  useEffect(() => {
    /** Close menus without intercepting approval or text-input shortcuts. */
    const handleOutside = (event: MouseEvent) => {
      if (!composerRef.current?.contains(event.target as Node)) setOpenMenu(null);
    };
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpenMenu(null);
        textareaRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleEscape);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleEscape);
      clearTimeout(copyTimer.current);
    };
  }, []);

  /** Draft actions never submit a target or run a command implicitly. */
  const prepareDraft = (text: string) => {
    onInputTextChange(text);
    setOpenMenu(null);
    textareaRef.current?.focus();
  };

  /** A pending decision must be answered through its explicit choice controls. */
  const handleSubmit = () => {
    const text = composerText.trim();
    if (!text || pendingSelectList) return;
    if (secretPrompt) {
      onSendPrompt(secretPrompt.id, text);
      setSecretAnswer(null);
    } else {
      if (pendingPrompt && !pendingChoice) onSendPrompt(pendingPrompt.id, text);
      else onDirectMessage(text);
      onInputTextChange('');
    }
    setOpenMenu(null);
    followTranscript.current = true;
    setIsFollowing(true);
  };

  /** Report clipboard success only after the platform confirms the write. */
  const handleCopy = async (message: MessageItem) => {
    setCopyError(null);
    try {
      await navigator.clipboard.writeText(message.text);
      setCopiedId(message.id);
      clearTimeout(copyTimer.current);
      copyTimer.current = setTimeout(() => setCopiedId(null), 2000);
    } catch {
      setCopyError('Could not copy this message. Select the text and copy it manually.');
    }
  };

  return (
    <section className="chat-workspace" aria-label="Engagement conversation">
      <div className="transcript-scroll" ref={feedRef} onScroll={() => {
        const feed = feedRef.current;
        if (feed) { const nearBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80; followTranscript.current = nearBottom; setIsFollowing(nearBottom); }
      }}>
        <div className={`conversation-column ${isIntroduction ? 'is-introduction' : ''}`}>
          {isIntroduction && (
            <div className="welcome-block">
              <span className="eyebrow"><Compass size={15} />Your next engagement</span>
              <h1>What would you like<br />to explore?</h1>
              <p>Start with a target. We’ll define the scope, build a plan, and work through it together.</p>
              <div className="welcome-actions">
                <button type="button" onClick={() => prepareDraft('I’d like to test ')}>Set up a target<ArrowRight size={15} /></button>
                <button type="button" onClick={() => { setOpenMenu('commands'); textareaRef.current?.focus(); }}>Explore commands<ArrowRight size={15} /></button>
              </div>
              <div className="workflow-guide">
                <span><b>01</b> Define scope</span><span><b>02</b> Review the plan</span><span><b>03</b> Test & learn</span>
              </div>
            </div>
          )}
          {messages.map((message) => {
            if (message.kind === 'plan') return <InlinePlanMessage key={message.id} message={message} />;
            if (message.kind === 'step_result') {
              const content = <><span className={`step-result-status status-${message.status === 'ok' || message.status === 'recorded' ? 'success' : message.status === 'skipped' || message.status === 'skipped_by_user' ? 'warning' : 'danger'}`} aria-hidden="true">{message.status === 'ok' || message.status === 'recorded' ? <Check size={14} /> : <Info size={14} />}</span><span className="step-result-copy"><strong>Step {message.ordinal}: {message.title}</strong><small>{message.text}</small></span>{message.actionId != null && <ArrowRight size={15} aria-hidden="true" />}</>;
              return <article key={message.id} className="transcript-message message-agent step-result-message"><div className="message-meta"><div className="message-avatar" aria-hidden="true"><img src={dylenLogo} alt="" /></div><time>{message.timestamp}</time></div>{message.actionId != null ? <button type="button" className="message-bubble step-result-button" onClick={() => onOpenActivity(message.actionId!)} title="Show this step in Activity" aria-label={`Show step ${message.ordinal}: ${message.title} in Activity`}>{content}</button> : <div className="message-bubble step-result-button">{content}</div>}</article>;
            }
            // Thinking remains open until its response arrives, then defaults closed.
            const thinkingOpen = openThinkingMap[message.id] ?? !message.text;
            const speaker = message.sender === 'user' ? 'You' : message.sender === 'coach' ? 'Mentor' : message.sender === 'system' ? 'System' : 'Dylen Rift';
            return (
            <article key={message.id} className={`transcript-message message-${message.sender}`} aria-label={`Message from ${speaker}`}>
              <div className="message-meta">
                <div className="message-avatar" aria-hidden="true">{message.sender === 'user' ? <UserCircle size={26} /> : message.sender === 'system' ? <Info size={20} /> : <img src={dylenLogo} alt="" />}</div>
                <time>{message.timestamp}</time>
              </div>
              <div className="message-bubble">
              {message.thinking && (
                <div className="reasoning-block">
                  <button type="button" className="reasoning-toggle" aria-expanded={thinkingOpen} onClick={() => setOpenThinkingMap((previous) => ({ ...previous, [message.id]: !thinkingOpen }))}>
                    <Brain size={14} />{message.text ? 'Thoughts' : 'Thinking…'}{thinkingOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                  </button>
                  {thinkingOpen && <div className="reasoning-content">{message.thinking}</div>}
                </div>
              )}
              {message.text && <>
                <div className="markdown-body message-body">
                  {message.isMarkdown ? <MarkdownContent>{message.text}</MarkdownContent> : <div className="plain-output">{message.text}</div>}
                </div>
              </>}
              </div>
              {message.text && (
                <button type="button" className="copy-action" title={copiedId === message.id ? 'Copied' : 'Copy message'} aria-label={copiedId === message.id ? 'Copied' : 'Copy message'} onClick={() => void handleCopy(message)}>
                  {copiedId === message.id ? <Check size={13} /> : <Copy size={13} />}
                </button>
              )}
            </article>
          );})}
          {isThinking && (
            <article className="transcript-message message-agent">
              <div className="message-avatar" aria-hidden="true"><img src={dylenLogo} alt="" /></div>
              <div className="message-bubble thinking-state">
                <span><Loader2 size={14} className="animate-spin" />Thinking…</span>
                <button type="button" className="reasoning-toggle" aria-expanded={liveThinkingOpen} onClick={() => setLiveThinkingOpen((open) => !open)}>{liveThinkingOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />} Live reasoning</button>
                {liveThinkingOpen && thinkingBuffer && <div className="reasoning-content live-thinking">{thinkingBuffer}</div>}
              </div>
            </article>
          )}
          {activityMessage && <div className="activity-status" role="status"><Loader2 size={14} className="animate-spin" />{activityMessage}</div>}
        </div>
      </div>
      {!isFollowing && <button type="button" className="continue-bottom" onClick={() => { followTranscript.current = true; setIsFollowing(true); if (feedRef.current) feedRef.current.scrollTop = feedRef.current.scrollHeight; }}><ArrowDown size={14} />Continue to bottom</button>}
      <div className="composer-area" ref={composerRef}>
        <div className="composer-column">
          {resumeWaiting && <div className="resume-notice" role="status">
            <span>Your history is ready. Continue when you’re ready, or send a message.</span>
            <button type="button" className="quiet-button" disabled={!pendingPrompt || hasDecision} onClick={() => { if (pendingPrompt) onSendPrompt(pendingPrompt.id, 'continue'); }}><Play size={14} />Continue</button>
          </div>}
          {copyError && <p className="composer-notice" role="status">{copyError}</p>}
          {pendingChoice && onSelectChoice && <ApprovalModal pendingChoice={pendingChoice} context={approvalContext} onSelectChoice={onSelectChoice} />}
          {pendingSelectList && onSelectListOption && <SelectListModal requestId={pendingSelectList.requestId} title={pendingSelectList.title} options={pendingSelectList.options} onSelect={onSelectListOption} />}
          <div className="composer-box">
            {openMenu === 'commands' && (
              <div className="composer-popover command-popover" role="region" aria-label="Commands">
                <div className="popover-heading">Commands</div>
                {commands.length ? commands.map((item) => (
                  <button type="button" className="command-option" key={item.command} onClick={() => prepareDraft(`${item.command} `)}>
                    <strong>{item.command}</strong><span>{item.desc}</span>
                  </button>
                )) : <p className="popover-empty">No matching commands.</p>}
              </div>
            )}
            <label className="sr-only" htmlFor="engagement-message">Message Dylen Rift</label>
            {secretPrompt ? (
              <input
                key={secretPrompt.id}
                id="engagement-message"
                type="password"
                autoComplete="off"
                value={secretText}
                onChange={(event) => setSecretAnswer({ promptId: secretPrompt.id, text: event.target.value })}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    handleSubmit();
                  }
                }}
                placeholder={secretPrompt.placeholder || secretPrompt.prompt}
                aria-label="Secret answer"
              />
            ) : (
              <textarea
                ref={textareaRef}
                id="engagement-message"
                rows={2}
                value={inputText}
                disabled={Boolean(pendingSelectList)}
                onChange={(event) => {
                  onInputTextChange(event.target.value);
                  setOpenMenu(event.target.value.startsWith('/') ? 'commands' : null);
                }}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                    event.preventDefault();
                    handleSubmit();
                  }
                }}
                placeholder={pendingChoice ? 'Ask why, or guide the next step. This does not approve the action.' : pendingPrompt?.placeholder || pendingPrompt?.prompt || (isIntroduction ? 'Enter a URL, host, or IP address…' : 'Ask a question or guide the next step…')}
              />
            )}
            <div className="composer-toolbar">
              <div className="composer-tools">
                <button type="button" className="icon-button" aria-label="Browse commands" title="Browse commands" aria-expanded={openMenu === 'commands'} onClick={() => setOpenMenu(openMenu === 'commands' ? null : 'commands')}><ListBullets size={16} /></button>
                <div className="popover-anchor">
                  <button type="button" className="icon-button" title={`Permissions: ${permission?.name || permissionsPreset}`} aria-label={`Permissions: ${permission?.name || permissionsPreset}`} onClick={() => setOpenMenu(openMenu === 'permissions' ? null : 'permissions')} aria-expanded={openMenu === 'permissions'}>
                    {permissionsPreset.toLowerCase() === 'ask' ? <Hand size={16} /> : permissionsPreset.toLowerCase() === 'auto' ? <ShieldCheck size={16} /> : <Shield size={16} />}
                  </button>
                  {openMenu === 'permissions' && (
                    <div className="composer-popover permission-popover" role="region" aria-label="Tool permissions">
                      <div className="popover-heading">Permissions</div>
                      {PERMISSIONS.map((preset) => (
                        <button type="button" key={preset.id} className="permission-option" aria-pressed={preset.id === permissionsPreset.toLowerCase()} onClick={() => { onSelectPermissionPreset(preset.id); setOpenMenu(null); }}>
                          <div><strong>{preset.name}</strong><span>{preset.desc}</span></div>
                          {preset.id === permissionsPreset.toLowerCase() && <Check size={15} />}
                        </button>
                      ))}
                      <p className="permission-note">Actions blocked by scope or configuration can be reviewed individually when they are proposed.</p>
                    </div>
                  )}
                </div>
              </div>
              <div className="composer-tools model-tools">
                <div className="popover-anchor model-anchor">
                  <button type="button" className="composer-setting model-setting" aria-expanded={openMenu === 'models'} title="Model & reasoning" onClick={() => setOpenMenu(openMenu === 'models' ? null : 'models')}>
                    <span>{currentModel?.name || modelName}</span>
                    {effort && <small>{effort.label}</small>}
                    <ChevronDown size={13} />
                  </button>
                  <ModelPickerPopover isOpen={openMenu === 'models'} models={models} currentModelId={modelName} thinkingLevel={thinkingLevel} onClose={() => setOpenMenu(null)} onSelectModel={onSelectModel} onSelectThinkingLevel={onSelectThinkingLevel} />
                </div>
                {isRunning && onStopExecution && <button type="button" className="now-stop" aria-label="Stop current run" title="Stop planning or the current run" onClick={onStopExecution}><Square size={12} weight="fill" />{executionState === 'stopping' ? 'Stopping…' : 'Stop'}</button>}
                <button type="button" className="send-button" aria-label="Send message" title="Send (Enter). Shift + Enter for a new line." disabled={!composerText.trim() || Boolean(pendingSelectList)} onClick={handleSubmit}><ArrowUp size={18} /></button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
};

export default ChatView;
