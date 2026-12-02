import React from 'react';
import { Columns, Sun, Moon, Laptop, ArrowsLeftRight, SidebarSimple as PanelLeftOpen, Compass, CaretDown, CaretRight, Square } from '@phosphor-icons/react';
import { THEMES } from '../theme';

interface TitleBarProps {
  currentTheme: string;
  themeMode: 'system' | 'dark' | 'light';
  splitMode: boolean;
  sidebarOpen: boolean;
  activeTab: 'chat' | 'coverage';
  experience?: 'professional' | 'learning';
  nowTitle: string;
  nowOpen: boolean;
  canStop: boolean;
  stopping?: boolean;
  canEditPolicy: boolean;
  terminalOpen: boolean;
  onToggleNow: () => void;
  onStop: () => void;
  onEditPolicy: () => void;
  onToggleTerminal: () => void;
  onOpenFiles: () => void;
  onSelectExperience: (experience: 'professional' | 'learning') => void;
  onSelectTheme: (themeId: string) => void;
  onToggleDark: () => void;
  onToggleSplit: () => void;
  onSwapPanels: () => void;
  onOpenSidebar: () => void;
}

/** Keep workspace context primary and appearance controls secondary. */
export const TitleBar: React.FC<TitleBarProps> = ({ currentTheme, themeMode, splitMode, sidebarOpen, activeTab, experience, nowTitle, nowOpen, canStop, stopping, canEditPolicy, terminalOpen, onToggleNow, onStop, onEditPolicy, onToggleTerminal, onOpenFiles, onSelectExperience, onSelectTheme, onToggleDark, onToggleSplit, onSwapPanels, onOpenSidebar }) => {
  const [toolsOpen, setToolsOpen] = React.useState(false);
  const toolsRef = React.useRef<HTMLDivElement>(null);

  React.useEffect(() => {
    if (activeTab !== 'chat') setToolsOpen(false);
  }, [activeTab]);

  React.useEffect(() => {
    if (!toolsOpen) return;
    const handleOutside = (event: MouseEvent) => {
      if (!toolsRef.current?.contains(event.target as Node)) setToolsOpen(false);
    };
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setToolsOpen(false);
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleEscape);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleEscape);
    };
  }, [toolsOpen]);

  return (
    <header className={`workspace-header app-region-drag ${sidebarOpen ? '' : 'sidebar-hidden'}`}>
      <div className="workspace-breadcrumb app-region-no-drag">
        {!sidebarOpen && <button type="button" className="icon-button" onClick={onOpenSidebar} aria-label="Open sidebar" title="Open sidebar"><PanelLeftOpen size={17} /></button>}
        {activeTab === 'chat' && <button type="button" className="header-now app-region-no-drag" aria-expanded={nowOpen} onClick={onToggleNow}><Compass size={14} /><span><b>Now</b> · {nowTitle}</span>{nowOpen ? <CaretDown size={13} /> : <CaretRight size={13} />}</button>}
      </div>
      <div className="header-actions app-region-no-drag">
        {activeTab === 'chat' && canStop && <button type="button" className="now-stop" onClick={onStop}><Square size={12} weight="fill" />{stopping ? 'Stopping…' : 'Stop'}</button>}
        {activeTab === 'chat' && (
          <div className="tools-menu-anchor" ref={toolsRef}>
            <button type="button" className="header-policy" aria-expanded={toolsOpen} aria-haspopup="menu" aria-controls="tools-menu" data-terminal-open={terminalOpen || undefined} title={terminalOpen ? 'Tools. Terminal is open' : 'Tools'} onClick={() => setToolsOpen((open) => !open)}>Tools</button>
            {toolsOpen && (
              <div id="tools-menu" className="tools-menu" role="menu" aria-label="Tools">
                <button type="button" role="menuitem" disabled={!canEditPolicy} title={canEditPolicy ? 'Engagement policy and rate limits' : 'Set up a target to edit its policy'} onClick={() => { onEditPolicy(); setToolsOpen(false); }}>Engagement policy & rate limits</button>
                <button type="button" role="menuitemcheckbox" aria-checked={terminalOpen} aria-controls="terminal-dock" title={terminalOpen ? 'Hide terminal' : 'Show terminal'} onClick={() => { onToggleTerminal(); setToolsOpen(false); }}><span>Terminal</span>{terminalOpen && <span>Open</span>}</button>
                <button type="button" role="menuitem" title="Engagement files" onClick={() => { onOpenFiles(); setToolsOpen(false); }}>Engagement files</button>
              </div>
            )}
          </div>
        )}
        <div className="experience-switch" aria-label="Experience mode"><button type="button" aria-pressed={experience === 'professional'} onClick={() => onSelectExperience('professional')}>Professional</button><button type="button" aria-pressed={experience === 'learning'} onClick={() => onSelectExperience('learning')}>Learning</button></div>
        {activeTab === 'chat' && splitMode && <button type="button" className="icon-button" onClick={onSwapPanels} aria-label="Swap conversation and activity" title="Swap panels"><ArrowsLeftRight size={15} /></button>}
        {activeTab === 'chat' && <button type="button" className="icon-button" onClick={onToggleSplit} aria-pressed={splitMode} aria-label={splitMode ? 'Hide activity panel' : 'Show activity panel'} title={splitMode ? 'Hide activity panel' : 'Show activity panel'}><Columns size={15} /></button>}
        <select aria-label="Color theme" value={currentTheme} onChange={(event) => onSelectTheme(event.target.value)} className="theme-select">{Object.values(THEMES).map((theme) => <option key={theme.id} value={theme.id}>{theme.name}</option>)}</select>
        <button type="button" className="icon-button" onClick={onToggleDark} aria-label={`Appearance: ${themeMode}. Switch appearance`} title={`Appearance: ${themeMode}`} >{themeMode === 'system' ? <Laptop size={16} /> : themeMode === 'dark' ? <Moon size={16} /> : <Sun size={16} />}</button>
      </div>
    </header>
  );
};

export default TitleBar;
