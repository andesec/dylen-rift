import React from 'react';
import { Columns, Sun, Moon, Laptop, ArrowsLeftRight, SidebarSimple as PanelLeftOpen } from '@phosphor-icons/react';
import { THEMES } from '../theme';

interface TitleBarProps {
  currentTheme: string;
  themeMode: 'system' | 'dark' | 'light';
  splitMode: boolean;
  sidebarOpen: boolean;
  activeTab: 'chat' | 'coverage';
  sessionTitle?: string;
  onSelectTheme: (themeId: string) => void;
  onToggleDark: () => void;
  onToggleSplit: () => void;
  onSwapPanels: () => void;
  onOpenSidebar: () => void;
}

/** Keep workspace context primary and appearance controls secondary. */
export const TitleBar: React.FC<TitleBarProps> = ({ currentTheme, themeMode, splitMode, sidebarOpen, activeTab, sessionTitle, onSelectTheme, onToggleDark, onToggleSplit, onSwapPanels, onOpenSidebar }) => {
  const titles = { chat: 'Conversation', coverage: 'Coverage' };
  return (
    <header className={`workspace-header app-region-drag ${sidebarOpen ? '' : 'sidebar-hidden'}`}>
      <div className="workspace-breadcrumb app-region-no-drag">
        {!sidebarOpen && <button type="button" className="icon-button" onClick={onOpenSidebar} aria-label="Open sidebar" title="Open sidebar"><PanelLeftOpen size={17} /></button>}
        <span className="breadcrumb-session" title={sessionTitle}>{sessionTitle || 'New engagement'}</span><span className="breadcrumb-divider">/</span><strong>{titles[activeTab]}</strong>
      </div>
      <div className="header-actions app-region-no-drag">
        {activeTab === 'chat' && splitMode && <button type="button" className="icon-button" onClick={onSwapPanels} aria-label="Swap conversation and activity" title="Swap panels"><ArrowsLeftRight size={15} /></button>}
        {activeTab === 'chat' && <button type="button" className="icon-button" onClick={onToggleSplit} aria-pressed={splitMode} aria-label={splitMode ? 'Hide activity panel' : 'Show activity panel'} title={splitMode ? 'Hide activity panel' : 'Show activity panel'}><Columns size={15} /></button>}
        <select aria-label="Color theme" value={currentTheme} onChange={(event) => onSelectTheme(event.target.value)} className="theme-select">{Object.values(THEMES).map((theme) => <option key={theme.id} value={theme.id}>{theme.name}</option>)}</select>
        <button type="button" className="icon-button" onClick={onToggleDark} aria-label={`Appearance: ${themeMode}. Switch appearance`} title={`Appearance: ${themeMode}`} >{themeMode === 'system' ? <Laptop size={16} /> : themeMode === 'dark' ? <Moon size={16} /> : <Sun size={16} />}</button>
      </div>
    </header>
  );
};

export default TitleBar;
