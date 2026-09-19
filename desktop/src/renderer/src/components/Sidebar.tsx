import React, { useState } from 'react';
import { 
  Terminal, 
  Compass, 
  CheckSquare2, 
  Plus, 
  MessageSquare, 
  HelpCircle,
  Folder,
  RefreshCw,
  Search,
  ChevronDown
} from 'lucide-react';
import { StatusState } from '../types';

export interface SessionThread {
  id: string;
  title: string;
  model?: string;
  created_at?: string | null;
  started_at?: string | null;
  last_seen_at?: string | null;
}

interface SidebarProps {
  activeTab: 'chat' | 'plan' | 'coverage';
  setActiveTab: (tab: 'chat' | 'plan' | 'coverage') => void;
  status: StatusState;
  executionState: string;
  sessions: SessionThread[];
  currentSessionId: string;
  onSelectSession: (sessionId: string) => void;
  onNewSession: () => void;
  onRefreshSessions?: () => void;
  onPause?: () => void;
  onStop?: () => void;
  onResume?: () => void;
}

export const Sidebar: React.FC<SidebarProps> = ({
  activeTab,
  setActiveTab,
  status,
  executionState,
  sessions,
  currentSessionId,
  onSelectSession,
  onNewSession,
  onRefreshSessions,
}) => {
  const [isRefreshing, setIsRefreshing] = useState(false);

  const handleRefresh = () => {
    setIsRefreshing(true);
    if (onRefreshSessions) {
      onRefreshSessions();
    }
    setTimeout(() => setIsRefreshing(false), 800);
  };

  return (
    <aside
      className="w-60 border-r flex flex-col justify-between select-none h-full"
      style={{
        backgroundColor: 'rgb(var(--bg-secondary))',
        borderColor: 'rgb(var(--border-default))',
      }}
    >
      <div className="flex-1 flex flex-col min-h-0">
        {/* Top Header matching Codex in Image 3 */}
        <div className="p-3 space-y-2">
          {/* Workspace Title Selector */}
          <div className="flex items-center justify-between px-1 text-xs">
            <button
              type="button"
              className="flex items-center space-x-1.5 font-semibold text-slate-800 dark:text-slate-200 hover:text-slate-950 dark:hover:text-white cursor-pointer transition-colors"
            >
              <span>Dylen Pentesting</span>
              <ChevronDown className="w-3.5 h-3.5 opacity-60" />
            </button>
            <div className="flex items-center space-x-1 text-slate-500 dark:text-slate-400">
              <button
                type="button"
                onClick={onNewSession}
                title="New chat (⌘N)"
                className="p-1 hover:bg-slate-200/70 dark:hover:bg-white/10 rounded-md transition-colors cursor-pointer text-slate-600 dark:text-slate-300"
              >
                <Plus className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>

          {/* New Chat / Engagement Button */}
          <button
            onClick={onNewSession}
            className="w-full flex items-center justify-between px-2.5 py-1.5 rounded-lg text-xs font-semibold border transition-all cursor-pointer hover:bg-slate-200/60 dark:hover:bg-white/5 shadow-sm"
            style={{
              borderColor: 'rgb(var(--border-default))',
              color: 'rgb(var(--text-main))',
            }}
          >
            <span className="flex items-center space-x-2">
              <Plus className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400" />
              <span>New Engagement</span>
            </span>
            <span className="text-[10px] font-mono font-medium text-slate-400 dark:text-slate-500 uppercase">⌘N</span>
          </button>
        </div>

        {/* Scrollable Navigation & Recents */}
        <div className="flex-1 overflow-y-auto px-2 space-y-3.5">
          {/* Workspaces Section */}
          <div className="space-y-0.5">
            <div className="px-2.5 text-[11px] font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400 mb-1">
              Workspaces
            </div>

            <button
              type="button"
              onClick={() => setActiveTab('chat')}
              className={`w-full flex items-center space-x-2.5 px-2.5 py-1.5 rounded-lg text-xs transition-all cursor-pointer ${
                activeTab === 'chat'
                  ? 'bg-slate-200/80 dark:bg-white/10 font-bold text-blue-600 dark:text-blue-400 shadow-xs'
                  : 'text-slate-700 dark:text-slate-300 hover:bg-slate-200/50 dark:hover:bg-white/5 font-medium'
              }`}
            >
              <Terminal className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400" />
              <span>Pentest & Mentor</span>
            </button>

            <button
              type="button"
              onClick={() => setActiveTab('plan')}
              className={`w-full flex items-center space-x-2.5 px-2.5 py-1.5 rounded-lg text-xs transition-all cursor-pointer ${
                activeTab === 'plan'
                  ? 'bg-slate-200/80 dark:bg-white/10 font-bold text-blue-600 dark:text-blue-400 shadow-xs'
                  : 'text-slate-700 dark:text-slate-300 hover:bg-slate-200/50 dark:hover:bg-white/5 font-medium'
              }`}
            >
              <Compass className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400" />
              <span>Methodology & Plan</span>
            </button>

            <button
              type="button"
              onClick={() => setActiveTab('coverage')}
              className={`w-full flex items-center space-x-2.5 px-2.5 py-1.5 rounded-lg text-xs transition-all cursor-pointer ${
                activeTab === 'coverage'
                  ? 'bg-slate-200/80 dark:bg-white/10 font-bold text-blue-600 dark:text-blue-400 shadow-xs'
                  : 'text-slate-700 dark:text-slate-300 hover:bg-slate-200/50 dark:hover:bg-white/5 font-medium'
              }`}
            >
              <CheckSquare2 className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400" />
              <span>Coverage Matrix</span>
            </button>
          </div>

          {/* Recents Section */}
          <div className="space-y-0.5">
            <div className="px-2.5 text-[11px] font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400 mb-1 flex items-center justify-between">
              <span>Recents</span>
              <button
                type="button"
                onClick={handleRefresh}
                title="Refresh sessions"
                className="p-0.5 hover:text-slate-900 dark:hover:text-white transition-colors cursor-pointer text-slate-500 dark:text-slate-400"
              >
                <RefreshCw className={`w-3 h-3 ${isRefreshing ? 'animate-spin text-blue-500' : 'opacity-70'}`} />
              </button>
            </div>

            {sessions.length === 0 ? (
              <div className="px-2.5 py-2 text-xs text-slate-500 dark:text-slate-400 italic">
                No past sessions
              </div>
            ) : (
              sessions.map((s) => {
                const isActive = s.id === currentSessionId;
                return (
                  <button
                    key={s.id}
                    type="button"
                    onClick={() => onSelectSession(s.id)}
                    className={`w-full text-left px-2.5 py-1.5 rounded-lg text-xs transition-all flex items-center justify-between group cursor-pointer ${
                      isActive
                        ? 'bg-slate-200/80 dark:bg-white/10 font-bold text-slate-900 dark:text-white shadow-xs'
                        : 'text-slate-700 dark:text-slate-300 hover:bg-slate-200/50 dark:hover:bg-white/5 hover:text-slate-950 dark:hover:text-white font-medium'
                    }`}
                    title={s.title}
                  >
                    <span className="truncate flex-1 pr-1">{s.title}</span>
                    {isActive && (
                      <span className="w-1.5 h-1.5 rounded-full bg-blue-500 flex-shrink-0" />
                    )}
                  </button>
                );
              })
            )}
          </div>
        </div>
      </div>

      {/* User Footer Profile */}
      <div
        className="p-3 border-t flex items-center justify-between"
        style={{
          borderColor: 'rgb(var(--border-default))',
          backgroundColor: 'rgb(var(--bg-primary))',
        }}
      >
        <div className="flex items-center space-x-2.5 truncate">
          <div className="w-6 h-6 rounded-full bg-emerald-600 text-white text-[11px] font-bold flex items-center justify-center flex-shrink-0 shadow-sm">
            AN
          </div>
          <span className="text-xs font-semibold text-slate-800 dark:text-slate-200 truncate">
            andenate
          </span>
        </div>

        <button
          type="button"
          title="Help & documentation"
          className="p-1 rounded-md text-slate-500 hover:text-slate-800 dark:hover:text-white transition-colors cursor-pointer"
        >
          <HelpCircle className="w-4 h-4" />
        </button>
      </div>
    </aside>
  );
};
export default Sidebar;
