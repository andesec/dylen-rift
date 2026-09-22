import React, { useState } from 'react';
import { SidebarSimple as PanelLeftClose, Plus, ChatCircle as MessageSquare, ListChecks as CheckSquare2, MagnifyingGlass as Search, ArrowsClockwise as RefreshCw, UserCircle, Question as CircleHelp } from '@phosphor-icons/react';
import dylenLogo from '../assets/logo/ocean-light.png';

export interface SessionThread {
  id: string;
  title: string;
  model?: string;
  created_at?: string | null;
  started_at?: string | null;
  last_seen_at?: string | null;
}

interface SidebarProps {
  activeTab: 'chat' | 'coverage';
  setActiveTab: (tab: 'chat' | 'coverage') => void;
  sessions: SessionThread[];
  currentSessionId: string;
  onSelectSession: (sessionId: string) => void;
  onNewSession: () => void;
  onRefreshSessions: () => void;
  onCollapse: () => void;
  onHelp: () => void;
}

/** Navigation stays visible while the engagement history scrolls independently. */
export const Sidebar: React.FC<SidebarProps> = ({ activeTab, setActiveTab, sessions, currentSessionId, onSelectSession, onNewSession, onRefreshSessions, onCollapse, onHelp }) => {
  const [query, setQuery] = useState('');
  const filteredSessions = sessions.filter((session) => session.title.toLowerCase().includes(query.trim().toLowerCase()));
  const navigation = [
    { id: 'chat' as const, label: 'Conversation', icon: MessageSquare },
    { id: 'coverage' as const, label: 'Coverage', icon: CheckSquare2 },
  ];

  return (
    <aside className="workspace-sidebar">
      <div className="sidebar-titlebar app-region-drag">
        <button type="button" className="icon-button app-region-no-drag" onClick={onCollapse} aria-label="Collapse sidebar" title="Collapse sidebar"><PanelLeftClose size={16} /></button>
      </div>
      <div className="sidebar-brand"><img src={dylenLogo} alt="" /><span>Dylen Pen Tester</span></div>
      <div className="sidebar-navigation">
        <button type="button" onClick={onNewSession} className="new-engagement"><Plus size={16} />New engagement</button>
        <nav aria-label="Workspace">
          {navigation.map(({ id, label, icon: Icon }) => (
            <button key={id} type="button" className="nav-item" aria-current={activeTab === id ? 'page' : undefined} onClick={() => setActiveTab(id)}><Icon size={16} /><span>{label}</span></button>
          ))}
        </nav>
      </div>
      <div className="history-heading"><span>Engagements</span><button type="button" className="icon-button" onClick={onRefreshSessions} title="Refresh engagements" aria-label="Refresh engagements"><RefreshCw size={14} /></button></div>
      <label className="session-search"><Search size={14} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Find an engagement" aria-label="Find an engagement" /></label>
      <div className="session-history">
        {filteredSessions.length === 0 ? <p className="sidebar-empty">{query ? 'No matching engagements.' : 'Your engagements will appear here.'}</p> : filteredSessions.map((session) => (
          <button type="button" key={session.id} className="session-item" aria-current={session.id === currentSessionId ? 'true' : undefined} onClick={() => onSelectSession(session.id)} title={session.title}><MessageSquare size={14} /><span>{session.title}</span>{session.id === currentSessionId && <span className="session-dot" />}</button>
        ))}
      </div>
      <footer className="sidebar-footer"><UserCircle size={26} /><div>You</div><button type="button" className="icon-button" onClick={onHelp} title="Help & commands" aria-label="Help & commands"><CircleHelp size={17} /></button></footer>
    </aside>
  );
};

export default Sidebar;
