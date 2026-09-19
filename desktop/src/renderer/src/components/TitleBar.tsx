import React from 'react';
import { Columns, Sun, Moon, Laptop, Palette } from 'lucide-react';
import { THEMES } from '../theme';

interface TitleBarProps {
  currentTheme: string;
  themeMode: 'system' | 'dark' | 'light';
  isDark: boolean;
  splitMode: boolean;
  activeTab?: 'chat' | 'plan' | 'coverage';
  onSelectTheme: (themeId: string) => void;
  onToggleDark: () => void;
  onToggleSplit: () => void;
}

export const TitleBar: React.FC<TitleBarProps> = ({
  currentTheme,
  themeMode,
  isDark,
  splitMode,
  activeTab = 'chat',
  onSelectTheme,
  onToggleDark,
  onToggleSplit,
}) => {
  const tabTitles: Record<string, string> = {
    chat: 'Pentest & Mentor',
    plan: 'Methodology & Plan',
    coverage: 'Coverage Matrix',
  };

  return (
    <header className="h-11 border-b border-theme-default bg-theme-primary flex items-center justify-between px-4 select-none app-region-drag relative z-30 transition-colors">
      {/* Left side: Active View Title */}
      <div className="flex items-center space-x-2 text-xs font-semibold text-theme-main app-region-no-drag">
        <span>{tabTitles[activeTab] || 'Pentest & Mentor'}</span>
      </div>

      {/* Right side: Interactive Controls */}
      <div className="flex items-center space-x-2 app-region-no-drag">
        {/* Split View Toggle */}
        <button
          type="button"
          onClick={onToggleSplit}
          title="Toggle Dual-Panel Split View"
          className={`flex items-center space-x-1.5 px-2.5 py-1.5 rounded-lg text-xs transition-colors border border-theme-default cursor-pointer ${
            splitMode ? 'bg-theme-tertiary text-theme-accent' : 'bg-transparent text-theme-muted hover:text-theme-main'
          }`}
        >
          <Columns className="w-3.5 h-3.5" />
          <span className="text-[11px] font-medium">{splitMode ? 'Dual View' : 'Single View'}</span>
        </button>

        {/* Theme Selector Dropdown */}
        <div className="flex items-center space-x-1.5 px-2.5 py-1 rounded-lg border border-theme-default bg-theme-tertiary">
          <Palette className="w-3.5 h-3.5 text-theme-accent" />
          <select
            value={currentTheme}
            onChange={(e) => onSelectTheme(e.target.value)}
            className="bg-transparent text-[11px] font-medium text-theme-main outline-none cursor-pointer"
          >
            {Object.values(THEMES).map((t) => (
              <option key={t.id} value={t.id} className="bg-theme-primary text-theme-main">
                {t.name}
              </option>
            ))}
          </select>
        </div>

        {/* Dark / Light / System Mode Toggle */}
        <button
          type="button"
          onClick={onToggleDark}
          title={`Appearance: ${themeMode === 'system' ? 'System' : themeMode === 'dark' ? 'Dark Mode' : 'Light Mode'}`}
          className="flex items-center space-x-1.5 px-2.5 py-1.5 rounded-lg border border-theme-default bg-theme-tertiary text-theme-main transition-all cursor-pointer hover:bg-slate-200 dark:hover:bg-slate-700"
        >
          {themeMode === 'system' ? (
            <Laptop className="w-3.5 h-3.5" />
          ) : isDark ? (
            <Sun className="w-3.5 h-3.5" />
          ) : (
            <Moon className="w-3.5 h-3.5" />
          )}
          <span className="text-[10px] font-mono capitalize">
            {themeMode === 'system' ? 'auto' : themeMode}
          </span>
        </button>
      </div>
    </header>
  );
};

export default TitleBar;
