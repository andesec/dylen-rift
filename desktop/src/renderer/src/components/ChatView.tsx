import React, { useState, useRef, useEffect } from 'react';
import ReactMarkdown from 'react-markdown';
import { 
  ArrowUp, 
  Square, 
  ChevronDown, 
  ChevronRight, 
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
      icon: <ShieldAlert className="w-3.5 h-3.5 text-amber-500" />,
    },
    {
      id: 'auto' as const,
      name: 'Auto (Scoped)',
      desc: 'Auto-run commands strictly inside target scope.',
      icon: <ShieldCheck className="w-3.5 h-3.5 text-green-500" />,
    },
    {
      id: 'configured' as const,
      name: 'Configured Rules',
      desc: 'Execute via persistent whitelist rules.',
      icon: <Shield className="w-3.5 h-3.5 text-blue-500" />,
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
    <div className="flex-1 flex flex-col h-full overflow-hidden relative bg-theme-primary">
      {/* Transcript Feed */}
      <div className="flex-1 overflow-y-auto px-4 py-3 space-y-3">
        <div className="max-w-3xl mx-auto space-y-3">
          {messages.map((msg) => (
            <div key={msg.id} className="space-y-1.5">
              {/* Subtle Thought Pill (Matching Screenshot 2 & 3) */}
              {msg.thinking && (
                <div className="py-1">
                  <button
                    type="button"
                    onClick={() => toggleThinking(msg.id)}
                    className="inline-flex items-center space-x-1.5 px-2.5 py-1 rounded-md text-xs font-medium text-slate-500 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-200 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 transition-colors cursor-pointer select-none"
                  >
                    <span>Thought for 1s</span>
                    {openThinkingMap[msg.id] ? (
                      <ChevronDown className="w-3 h-3 text-slate-400" />
                    ) : (
                      <ChevronRight className="w-3 h-3 text-slate-400" />
                    )}
                  </button>
                  {openThinkingMap[msg.id] && (
                    <div className="mt-2 pl-3 border-l-2 border-slate-200 dark:border-slate-700 text-xs text-slate-600 dark:text-slate-300 leading-relaxed font-sans max-h-60 overflow-y-auto whitespace-pre-wrap select-text">
                      {msg.thinking}
                    </div>
                  )}
                </div>
              )}

              {/* Message Content */}
              {msg.sender === 'user' ? (
                /* User Message: Clean Bubble on the right */
                <div className="flex justify-end">
                  <div className="bg-blue-50 dark:bg-slate-800 text-slate-900 dark:text-slate-100 rounded-2xl rounded-tr-sm px-3.5 py-2 text-sm leading-relaxed max-w-xl shadow-xs select-text border border-blue-200 dark:border-slate-700">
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

                  {/* Copy Action Only (Explain step removed per request) */}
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
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}

          {/* Streaming Reasoning Pill (Matching Screenshot 2 & 3) */}
          {isThinking && (
            <div className="py-1">
              <div className="inline-flex items-center space-x-1.5 px-2.5 py-1 rounded-md text-xs font-medium text-slate-500 dark:text-slate-400 bg-slate-100 dark:bg-slate-800 select-none">
                <Loader2 className="w-3 h-3 animate-spin text-slate-500 dark:text-slate-400" />
                <span>Thinking...</span>
              </div>
              {thinkingBuffer && (
                <div className="mt-2 pl-3 border-l-2 border-slate-200 dark:border-slate-700 text-xs text-slate-500 dark:text-slate-400 leading-relaxed font-sans max-h-48 overflow-y-auto whitespace-pre-wrap select-text">
                  {thinkingBuffer}
                </div>
              )}
            </div>
          )}

          {/* Activity Status */}
          {activityMessage && (
            <div className="flex items-center space-x-2 text-xs py-0.5 text-theme-muted">
              <Loader2 className="w-3.5 h-3.5 animate-spin text-blue-500" />
              <span className="text-[11px]">{activityMessage}</span>
            </div>
          )}

          <div ref={messagesEndRef} />
        </div>
      </div>

      {/* Floating Modern Codex-Style Input Area */}
      <div className="p-4 relative z-20">
        <div className="max-w-2xl mx-auto relative">
          {/* Slash Commands Dropdown Menu */}
          {showSlashMenu && filteredCommands.length > 0 && (
            <div className="absolute bottom-full mb-2 left-0 right-0 rounded-2xl border border-theme-default bg-theme-secondary shadow-xl p-1.5 max-h-52 overflow-y-auto space-y-0.5 z-50">
              <div className="px-2.5 py-1 text-[10px] font-mono uppercase tracking-wider text-slate-400">
                Commands
              </div>
              {filteredCommands.map((item) => (
                <button
                  key={item.command}
                  type="button"
                  onClick={() => handleSelectSlashCommand(item.command)}
                  className="w-full text-left px-2.5 py-1.5 rounded-lg text-xs flex items-center justify-between hover:bg-slate-200 dark:hover:bg-white/10 transition-colors cursor-pointer text-theme-main"
                >
                  <span className="font-mono font-bold text-blue-500">
                    {item.command}
                  </span>
                  <span className="text-[11px] text-theme-muted truncate ml-4">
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
          <div className="rounded-2xl border border-theme-default bg-theme-secondary shadow-sm flex flex-col p-2 transition-all focus-within:ring-1 focus-within:ring-blue-500">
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
                  className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white hover:bg-slate-200 dark:hover:bg-white/10 transition-colors cursor-pointer"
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
                    className="flex items-center space-x-1.5 px-2.5 py-1 rounded-full text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-white/10 transition-all cursor-pointer"
                  >
                    <Hand className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
                    <span>Ask for approval</span>
                  </button>

                  {/* Anchored Popover Menu */}
                  {isScopeGateOpen && (
                    <div className="absolute bottom-full mb-2 left-0 w-72 rounded-2xl border border-theme-default bg-theme-secondary shadow-2xl p-2 space-y-1 z-40">
                      <div className="px-2.5 py-1 text-[10px] font-mono uppercase tracking-wider text-slate-500 dark:text-slate-400 border-b border-theme-default">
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
                              isSelected ? 'bg-blue-500 text-white font-semibold' : 'hover:bg-slate-200 dark:hover:bg-white/10 text-slate-800 dark:text-slate-200'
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
                            {isSelected && <Check className="w-3.5 h-3.5 text-white" />}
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
                    className="flex items-center space-x-1.5 px-2.5 py-1 rounded-full text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-white/10 transition-all cursor-pointer max-w-[260px]"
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
                  className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-white hover:bg-slate-200 dark:hover:bg-white/10 transition-colors cursor-pointer"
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
