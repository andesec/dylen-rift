import React, { useState, useRef, useEffect } from 'react';
import ReactMarkdown from 'react-markdown';
import { 
  ArrowUp, 
  Square, 
  ChevronDown, 
  ChevronRight, 
  Sparkles, 
  Terminal, 
  HelpCircle, 
  Loader2, 
  Copy, 
  Check, 
  Shield, 
  ShieldAlert, 
  ShieldCheck, 
  Plus,
  Mic,
  Hand
} from 'lucide-react';
import { MessageItem, PendingPrompt, PendingChoice, ChoiceOption } from '../types';
import { ModelItem, ModelPickerPopover, getModelReasoningLevels } from './ModelPickerPopover';
import { ApprovalModal } from './ApprovalModal';
import { SelectListModal } from './SelectListModal';

interface ChatViewProps {
  messages: MessageItem[];
  pendingPrompt: PendingPrompt | null;
  pendingChoice?: PendingChoice | null;
  pendingSelectList?: {
    requestId: string;
    title: string;
    options: ChoiceOption[];
  } | null;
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
}

const SLASH_COMMANDS = [
  { command: '/coach', desc: 'Ask mentor why an action was taken, or steer the run' },
  { command: '/status', desc: 'View current target, phase, and coverage' },
  { command: '/research', desc: 'Run the research & reconnaissance plan' },
  { command: '/test', desc: 'Execute the penetration testing plan' },
  { command: '/report', desc: 'Generate executive & technical markdown report' },
  { command: '/help', desc: 'Show all available system commands' },
  { command: '/exit', desc: 'Exit and close engagement' },
];

export const ChatView: React.FC<ChatViewProps> = ({
  messages,
  pendingPrompt,
  pendingChoice = null,
  pendingSelectList = null,
  activityMessage,
  isThinking,
  thinkingBuffer,
  modelName,
  thinkingLevel = 'xhigh',
  permissionsPreset,
  models,
  executionState = 'idle',
  onSelectModel,
  onSelectThinkingLevel,
  onSelectPermissionPreset,
  onSendPrompt,
  onDirectMessage,
  onSelectChoice,
  onSelectListOption,
  onStopExecution,
}) => {
  const [inputText, setInputText] = useState('');
  const [openThinkingMap, setOpenThinkingMap] = useState<Record<string, boolean>>({});
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [showSlashMenu, setShowSlashMenu] = useState(false);
  const [slashFilter, setSlashFilter] = useState('');

  // In-place anchored popovers
  const [isScopeGateOpen, setIsScopeGateOpen] = useState(false);
  const [isModelPickerOpen, setIsModelPickerOpen] = useState(false);

  const scopeGateRef = useRef<HTMLDivElement>(null);
  const modelPickerRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, thinkingBuffer, activityMessage]);

  // Click outside to close in-place popovers
  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (scopeGateRef.current && !scopeGateRef.current.contains(e.target as Node)) {
        setIsScopeGateOpen(false);
      }
      if (modelPickerRef.current && !modelPickerRef.current.contains(e.target as Node)) {
        setIsModelPickerOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  const handleInputChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const val = e.target.value;
    setInputText(val);
    if (val.startsWith('/')) {
      setShowSlashMenu(true);
      setSlashFilter(val.toLowerCase());
    } else {
      setShowSlashMenu(false);
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  const handleSelectSlashCommand = (cmd: string) => {
    setInputText(cmd + ' ');
    setShowSlashMenu(false);
  };

  const handleSubmit = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!inputText.trim()) return;

    setShowSlashMenu(false);
    setIsScopeGateOpen(false);
    setIsModelPickerOpen(false);

    if (pendingPrompt) {
      onSendPrompt(pendingPrompt.id, inputText.trim());
    } else {
      onDirectMessage(inputText.trim());
    }
    setInputText('');
  };

  const toggleThinking = (id: string) => {
    setOpenThinkingMap((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  const handleCopyMessage = (id: string, text: string) => {
    navigator.clipboard.writeText(text);
    setCopiedId(id);
    setTimeout(() => setCopiedId(null), 2000);
  };

  const filteredCommands = SLASH_COMMANDS.filter((item) =>
    item.command.toLowerCase().includes(slashFilter) || item.desc.toLowerCase().includes(slashFilter)
  );

  const scopePresets = [
    {
      id: 'ask' as const,
      name: 'Ask (Interactive)',
      desc: 'Prompt before every shell and tool action.',
      icon: <ShieldAlert className="w-3.5 h-3.5 text-amber-400" />,
    },
    {
      id: 'auto' as const,
      name: 'Auto (Scoped)',
      desc: 'Auto-run commands strictly inside target scope.',
      icon: <ShieldCheck className="w-3.5 h-3.5 text-green-400" />,
    },
    {
      id: 'configured' as const,
      name: 'Configured Rules',
      desc: 'Execute via persistent whitelist rules.',
      icon: <Shield className="w-3.5 h-3.5 text-blue-400" />,
    },
  ];

  const currentModelObj = models.find((m) => m.id === modelName || modelName.includes(m.id));
  const availableReasoningLevels = getModelReasoningLevels(currentModelObj, modelName);
  const matchedEffort = availableReasoningLevels.find(
    (l) =>
      l.key.toLowerCase() === thinkingLevel?.toLowerCase() ||
      l.label.toLowerCase() === thinkingLevel?.toLowerCase()
  );
  const activeEffortObj = matchedEffort || (availableReasoningLevels.length > 0 ? availableReasoningLevels[availableReasoningLevels.length - 1] : null);
  const isRunning = executionState !== 'idle';

  return (
    <div
      className="flex-1 flex flex-col h-full overflow-hidden relative"
      style={{ backgroundColor: 'rgb(var(--bg-primary))' }}
    >
      {/* Transcript Feed */}
      <div className="flex-1 overflow-y-auto px-4 py-3 space-y-3">
        <div className="max-w-3xl mx-auto space-y-3">
          {messages.map((msg) => (
            <div key={msg.id} className="space-y-1.5">
              {/* Thinking / Reasoning Accordion */}
              {msg.thinking && (
                <div
                  className="rounded-xl border overflow-hidden text-xs transition-all"
                  style={{
                    backgroundColor: 'rgb(var(--bg-secondary))',
                    borderColor: 'rgb(var(--border-default))',
                  }}
                >
                  <button
                    type="button"
                    onClick={() => toggleThinking(msg.id)}
                    className="w-full flex items-center justify-between px-3 py-1.5 transition-colors hover:bg-slate-100 dark:hover:bg-slate-800 cursor-pointer text-slate-700 dark:text-slate-200"
                  >
                    <span className="flex items-center space-x-2">
                      <Sparkles className="w-3.5 h-3.5 text-blue-500" />
                      <span className="font-semibold text-xs">Model Reasoning & Strategy</span>
                    </span>
                    {openThinkingMap[msg.id] ? (
                      <ChevronDown className="w-3.5 h-3.5 text-slate-400" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5 text-slate-400" />
                    )}
                  </button>
                  {openThinkingMap[msg.id] && (
                    <div
                      className="p-3 border-t font-mono whitespace-pre-wrap leading-relaxed text-xs max-h-56 overflow-y-auto text-slate-800 dark:text-slate-200"
                      style={{
                        borderColor: 'rgb(var(--border-default))',
                        backgroundColor: 'rgb(var(--bg-primary))',
                      }}
                    >
                      {msg.thinking}
                    </div>
                  )}
                </div>
              )}

              {/* Message Content */}
              {msg.sender === 'user' ? (
                /* User Message: Clean Bubble on the right */
                <div className="flex justify-end">
                  <div className="bg-[#e8f1ff] dark:bg-[#1a2c47] text-[#0f172a] dark:text-[#f1f5f9] rounded-2xl rounded-tr-sm px-3.5 py-2 text-sm leading-relaxed max-w-xl shadow-xs select-text border border-blue-200 dark:border-blue-900">
                    <div className="whitespace-pre-wrap">{msg.text}</div>
                  </div>
                </div>
              ) : (
                /* Dylen Agent / Mentor Message: Clean Typography with Markdown */
                <div className="space-y-1.5 py-1 select-text">
                  <div className="markdown-body text-sm leading-relaxed text-slate-900 dark:text-slate-100">
                    {msg.isMarkdown ? (
                      <ReactMarkdown>{msg.text}</ReactMarkdown>
                    ) : (
                      <div className="whitespace-pre-wrap">{msg.text}</div>
                    )}
                  </div>

                  {/* Copy & Ask Actions */}
                  {msg.text && (
                    <div className="flex items-center space-x-3 text-xs text-slate-500 dark:text-slate-400 pt-0.5">
                      <button
                        type="button"
                        onClick={() => handleCopyMessage(msg.id, msg.text)}
                        className="flex items-center space-x-1 cursor-pointer hover:text-slate-900 dark:hover:text-white transition-colors"
                      >
                        {copiedId === msg.id ? <Check className="w-3.5 h-3.5 text-green-500" /> : <Copy className="w-3.5 h-3.5" />}
                        <span>{copiedId === msg.id ? 'Copied' : 'Copy'}</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => onDirectMessage(`Can you explain why you took this step: "${msg.text.slice(0, 80)}..."?`)}
                        className="flex items-center space-x-1 text-blue-600 dark:text-blue-400 hover:underline cursor-pointer font-medium"
                      >
                        <HelpCircle className="w-3.5 h-3.5" />
                        <span>Explain step</span>
                      </button>
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}

          {/* Streaming Reasoning Block */}
          {isThinking && (
            <div
              className="rounded-xl border p-3 text-xs space-y-1.5 animate-pulse"
              style={{
                backgroundColor: 'rgb(var(--bg-secondary))',
                borderColor: 'rgb(var(--border-default))',
              }}
            >
              <div className="flex items-center space-x-2 text-blue-500">
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                <span className="font-semibold text-xs">Formulating pentest strategy...</span>
              </div>
              {thinkingBuffer && (
                <div
                  className="font-mono whitespace-pre-wrap text-[11px] leading-relaxed max-h-36 overflow-y-auto text-slate-500 dark:text-slate-400"
                  style={{ color: 'rgb(var(--text-main))' }}
                >
                  {thinkingBuffer}
                </div>
              )}
            </div>
          )}

          {/* Activity Status */}
          {activityMessage && (
            <div className="flex items-center space-x-2 text-xs py-0.5" style={{ color: 'rgb(var(--text-muted))' }}>
              <Loader2 className="w-3.5 h-3.5 animate-spin text-blue-500" />
              <span className="text-[11px]">{activityMessage}</span>
            </div>
          )}

          <div ref={messagesEndRef} />
        </div>
      </div>

      {/* Floating Modern Codex-Style Input Area (Matching Image 2 & 3) */}
      <div className="p-4 relative z-20">
        <div className="max-w-2xl mx-auto relative">
          {/* Slash Commands Dropdown Menu */}
          {showSlashMenu && filteredCommands.length > 0 && (
            <div
              className="absolute bottom-full mb-2 left-0 right-0 rounded-2xl border shadow-xl p-1.5 max-h-52 overflow-y-auto space-y-0.5 animate-in fade-in slide-in-from-bottom-2 duration-100 z-50"
              style={{
                backgroundColor: 'rgb(var(--bg-secondary))',
                borderColor: 'rgb(var(--border-default))',
              }}
            >
              <div className="px-2.5 py-1 text-[10px] font-mono uppercase tracking-wider text-gray-400">
                Commands
              </div>
              {filteredCommands.map((item) => (
                <button
                  key={item.command}
                  type="button"
                  onClick={() => handleSelectSlashCommand(item.command)}
                  className="w-full text-left px-2.5 py-1.5 rounded-lg text-xs flex items-center justify-between hover:bg-white/5 transition-colors cursor-pointer"
                  style={{ color: 'rgb(var(--text-main))' }}
                >
                  <span className="font-mono font-bold text-blue-500">
                    {item.command}
                  </span>
                  <span className="text-[11px] text-slate-400 truncate ml-4" style={{ color: 'rgb(var(--text-muted))' }}>
                    {item.desc}
                  </span>
                </button>
              ))}
            </div>
          )}

          {/* In-Place Choice & ScopeGate Decision Bar */}
          {pendingChoice && onSelectChoice && (
            <ApprovalModal
              pendingChoice={pendingChoice}
              onSelectChoice={onSelectChoice}
            />
          )}

          {/* In-Place Select List Panel */}
          {pendingSelectList && onSelectListOption && (
            <SelectListModal
              requestId={pendingSelectList.requestId}
              title={pendingSelectList.title}
              options={pendingSelectList.options}
              onSelect={onSelectListOption}
            />
          )}

          {/* Codex Rounded Input Container */}
          <div
            className="rounded-2xl border shadow-sm flex flex-col p-2 transition-all focus-within:ring-1 focus-within:ring-blue-500"
            style={{
              backgroundColor: 'rgb(var(--bg-secondary))',
              borderColor: 'rgb(var(--border-default))',
            }}
          >
            <textarea
              rows={1}
              value={inputText}
              onChange={handleInputChange}
              onKeyDown={handleKeyDown}
              placeholder={
                pendingChoice
                  ? "Select an option above (or press shortcut key)..."
                  : pendingPrompt?.placeholder ||
                    pendingPrompt?.prompt ||
                    "Do anything: enter a target, type /coach to steer, or / for commands..."
              }
              className="bg-transparent text-sm outline-none px-2 py-1.5 font-sans w-full resize-none leading-relaxed text-slate-900 dark:text-slate-100 placeholder:text-slate-400 dark:placeholder:text-slate-500"
            />

            {/* Bottom Row: Controls Matching Codex UI */}
            <div className="flex items-center justify-between pt-1 mt-0.5">
              {/* Left Controls: Plus + Ask for Approval */}
              <div className="flex items-center space-x-1">
                <button
                  type="button"
                  title="Attach file or command"
                  className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white hover:bg-slate-200/60 dark:hover:bg-white/10 transition-colors cursor-pointer"
                >
                  <Plus className="w-3.5 h-3.5" />
                </button>

                {/* ScopeGate / Ask for approval button */}
                <div className="relative" ref={scopeGateRef}>
                  <button
                    type="button"
                    onClick={() => {
                      setIsScopeGateOpen(!isScopeGateOpen);
                      setIsModelPickerOpen(false);
                    }}
                    className="flex items-center space-x-1.5 px-2.5 py-1 rounded-full text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-white/10 transition-all cursor-pointer"
                  >
                    <Hand className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
                    <span>Ask for approval</span>
                  </button>

                  {/* Anchored Popover Menu */}
                  {isScopeGateOpen && (
                    <div
                      className="absolute bottom-full mb-2 left-0 w-72 rounded-2xl border shadow-2xl p-2 space-y-1 z-40 animate-in fade-in zoom-in-95 duration-100"
                      style={{
                        backgroundColor: 'rgb(var(--bg-secondary))',
                        borderColor: 'rgb(var(--border-default))',
                      }}
                    >
                      <div className="px-2.5 py-1 text-[10px] font-mono uppercase tracking-wider text-slate-500 dark:text-slate-400 border-b" style={{ borderColor: 'rgb(var(--border-default))' }}>
                        ScopeGate Boundary
                      </div>
                      {scopePresets.map((p) => {
                        const isSelected = p.id === permissionsPreset.toLowerCase();
                        return (
                          <button
                            key={p.id}
                            type="button"
                            onClick={() => {
                              onSelectPermissionPreset(p.id);
                              setIsScopeGateOpen(false);
                            }}
                            className={`w-full text-left px-2.5 py-2 rounded-xl text-xs flex items-center justify-between transition-all cursor-pointer ${
                              isSelected ? 'bg-blue-500/10 text-blue-600 dark:text-blue-400 font-semibold' : 'hover:bg-slate-200/50 dark:hover:bg-white/5 text-slate-800 dark:text-slate-200'
                            }`}
                          >
                            <div className="space-y-0.5 max-w-[85%]">
                              <div className="flex items-center space-x-1.5 font-medium">
                                {p.icon}
                                <span>{p.name}</span>
                              </div>
                              <div className="text-[10px] truncate text-slate-500 dark:text-slate-400">
                                {p.desc}
                              </div>
                            </div>
                            {isSelected && <Check className="w-3.5 h-3.5 text-blue-500" />}
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>

              {/* Right Controls: Effort/Model Picker + Mic + Blue Send/Stop Button */}
              <div className="flex items-center space-x-1.5">
                {/* Effort & Model Picker */}
                <div className="relative" ref={modelPickerRef}>
                  <button
                    type="button"
                    onClick={() => {
                      setIsModelPickerOpen(!isModelPickerOpen);
                      setIsScopeGateOpen(false);
                    }}
                    className="flex items-center space-x-1.5 px-2.5 py-1 rounded-full text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-white/10 transition-all cursor-pointer max-w-[260px]"
                  >
                    <span className="truncate">{currentModelObj?.name || modelName}</span>
                    {activeEffortObj && (
                      <span className="text-[11px] text-blue-600 dark:text-blue-400 font-semibold">
                        {activeEffortObj.label}
                      </span>
                    )}
                    <ChevronDown className="w-3 h-3 text-slate-400 flex-shrink-0" />
                  </button>

                  <ModelPickerPopover
                    isOpen={isModelPickerOpen}
                    models={models}
                    currentModelId={modelName}
                    thinkingLevel={thinkingLevel}
                    onClose={() => setIsModelPickerOpen(false)}
                    onSelectModel={onSelectModel}
                    onSelectThinkingLevel={onSelectThinkingLevel}
                  />
                </div>

                {/* Mic Icon */}
                <button
                  type="button"
                  title="Voice input"
                  className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white hover:bg-slate-200/60 dark:hover:bg-white/10 transition-colors cursor-pointer"
                >
                  <Mic className="w-3.5 h-3.5" />
                </button>

                {/* Blue Circular Send / Stop Button */}
                {isRunning ? (
                  <button
                    type="button"
                    onClick={onStopExecution}
                    title="Stop pass"
                    className="w-7 h-7 rounded-full bg-blue-600 hover:bg-blue-700 text-white flex items-center justify-center transition-all shadow-sm cursor-pointer active:scale-95"
                  >
                    <Square className="w-3 h-3 fill-current" />
                  </button>
                ) : (
                  <button
                    type="button"
                    onClick={() => handleSubmit()}
                    disabled={!inputText.trim()}
                    title="Send message"
                    className="w-7 h-7 rounded-full bg-blue-600 hover:bg-blue-700 text-white flex items-center justify-center transition-all shadow-sm disabled:bg-slate-300 dark:disabled:bg-slate-700 disabled:text-slate-400 disabled:hover:bg-slate-300 dark:disabled:hover:bg-slate-700 cursor-pointer active:scale-95"
                  >
                    <ArrowUp className="w-4 h-4" />
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
export default ChatView;
