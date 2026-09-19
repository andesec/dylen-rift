import React, { useState } from 'react';
import { 
  PanelLeft,
  ChevronLeft,
  ChevronRight,
  RefreshCw, 
  Terminal, 
  Compass, 
  CheckSquare2, 
  MessageSquare, 
  HelpCircle, 
  Plus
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
    <aside className="w-64 border-r border-theme-default bg-theme-secondary flex flex-col justify-between select-none h-full">
      <div className="flex-1 flex flex-col min-h-0">
        {/* Top Header Row (Claude / Antigravity style) */}
        {/* Space on the left is reserved for macOS native hiddenInset traffic lights */}
        <div className="h-11 flex items-center px-3 border-b border-theme-default app-region-drag select-none">
          <div className="w-[74px] flex-shrink-0" />

          {/* Navigation Controls in Top Row */}
          <div className="flex items-center space-x-1 app-region-no-drag">
            <button
              type="button"
              title="Toggle sidebar"
              className="p-1 rounded-md text-slate-500 hover:text-slate-800 dark:hover:text-white hover:bg-slate-200 dark:hover:bg-white/10 transition-colors cursor-pointer"
            >
              <PanelLeft className="w-4 h-4" />
            </button>
            <button
              type="button"
              title="Back"
              className="p-1 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-white hover:bg-slate-200 dark:hover:bg-white/10 transition-colors cursor-pointer"
            >
              <ChevronLeft className="w-4 h-4" />
            </button>
            <button
              type="button"
              title="Forward"
              className="p-1 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-white hover:bg-slate-200 dark:hover:bg-white/10 transition-colors cursor-pointer"
            >
              <ChevronRight className="w-4 h-4" />
            </button>
          </div>
        </div>

        {/* Scrollable Navigation & Real Engine Sessions */}
        <div className="flex-1 overflow-y-auto p-2.5 space-y-3">
          {/* + New Engagement Button (Claude + New / Antigravity + New Conversation style) */}
          <button
            type="button"
            onClick={onNewSession}
            className="w-full bg-slate-200/80 dark:bg-white/10 hover:bg-slate-300/80 dark:hover:bg-white/15 text-slate-800 dark:text-slate-200 rounded-xl px-3 py-2 text-xs font-semibold flex items-center space-x-2 transition-colors cursor-pointer shadow-xs"
          >
            <Plus className="w-4 h-4 text-slate-500 dark:text-slate-400" />
            <span>New engagement</span>
          </button>

          {/* Primary Navigation & Workspaces */}
          <div className="space-y-0.5">
            <button
              type="button"
              onClick={() => setActiveTab('chat')}
              className={`w-full flex items-center space-x-2.5 px-2.5 py-1.5 rounded-lg text-xs transition-colors cursor-pointer ${
                activeTab === 'chat'
                  ? 'bg-slate-200 dark:bg-white/15 font-semibold text-slate-900 dark:text-white'
                  : 'text-slate-700 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-white/10 font-medium'
              }`}
            >
              <Terminal className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
              <span>Pentest & Mentor</span>
            </button>

            <button
              type="button"
              onClick={() => setActiveTab('plan')}
              className={`w-full flex items-center space-x-2.5 px-2.5 py-1.5 rounded-lg text-xs transition-colors cursor-pointer ${
                activeTab === 'plan'
                  ? 'bg-slate-200 dark:bg-white/15 font-semibold text-slate-900 dark:text-white'
                  : 'text-slate-700 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-white/10 font-medium'
              }`}
            >
              <Compass className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
              <span>Methodology & Plan</span>
            </button>

            <button
              type="button"
              onClick={() => setActiveTab('coverage')}
              className={`w-full flex items-center space-x-2.5 px-2.5 py-1.5 rounded-lg text-xs transition-colors cursor-pointer ${
                activeTab === 'coverage'
                  ? 'bg-slate-200 dark:bg-white/15 font-semibold text-slate-900 dark:text-white'
                  : 'text-slate-700 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-white/10 font-medium'
              }`}
            >
              <CheckSquare2 className="w-3.5 h-3.5 text-slate-500 dark:text-slate-400" />
              <span>Coverage Matrix</span>
            </button>
          </div>

          {/* Real Sessions / Recents Section */}
          <div className="pt-1">
            <div className="px-2.5 py-1 text-[11px] font-medium text-slate-400 dark:text-slate-500 flex items-center justify-between">
              <span>Recents</span>
              <button
                type="button"
                onClick={handleRefresh}
                title="Refresh sessions"
                className="p-0.5 hover:text-slate-800 dark:hover:text-white transition-colors cursor-pointer"
              >
                <RefreshCw className={`w-3 h-3 ${isRefreshing ? 'animate-spin text-blue-500' : ''}`} />
              </button>
            </div>
            {sessions.length === 0 ? (
              <div className="px-2.5 py-2 text-xs text-slate-400 italic">
                No past sessions
              </div>
            ) : (
              <div className="space-y-0.5">
                {sessions.map((s) => {
                  const isActive = s.id === currentSessionId;
                  return (
                    <button
                      key={s.id}
                      type="button"
                      onClick={() => onSelectSession(s.id)}
                      className={`w-full text-left px-2.5 py-1.5 rounded-lg text-xs transition-colors flex items-center justify-between group cursor-pointer ${
                        isActive
                          ? 'bg-slate-200 dark:bg-white/15 font-semibold text-slate-900 dark:text-white'
                          : 'text-slate-700 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-white/10 font-normal'
                      }`}
                      title={s.title}
                    >
                      <div className="flex items-center space-x-2 truncate">
                        <MessageSquare className="w-3.5 h-3.5 text-slate-400 flex-shrink-0" />
                        <span className="truncate">{s.title}</span>
                      </div>
                      {isActive && (
                        <span className="w-1.5 h-1.5 rounded-full bg-blue-500 flex-shrink-0 ml-1" />
                      )}
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* User Footer Profile */}
      <div className="p-3 border-t border-theme-default flex items-center justify-between bg-theme-primary">
        <div className="flex items-center space-x-2.5 truncate">
          <div className="w-6 h-6 rounded-full bg-emerald-600 text-white text-[11px] font-bold flex items-center justify-center flex-shrink-0">
            AN
          </div>
          <span className="text-xs font-semibold text-slate-800 dark:text-slate-200 truncate">
            andenate
          </span>
        </div>

        <button
          type="button"
          title="Help & documentation"
          className="p-1 rounded-md text-slate-400 hover:text-slate-700 dark:hover:text-white transition-colors cursor-pointer"
        >
          <HelpCircle className="w-4 h-4" />
        </button>
      </div>
    </aside>
  );
};

export default Sidebar;
