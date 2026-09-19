import React from 'react';
import { Columns, Sun, Moon, Laptop, Palette } from 'lucide-react';
import { THEMES } from '../theme';

interface TitleBarProps {
  currentTheme: string;
  themeMode: 'system' | 'dark' | 'light';
  isDark: boolean;
  splitMode: boolean;
  onSelectTheme: (themeId: string) => void;
  onToggleDark: () => void;
  onToggleSplit: () => void;
}

export const TitleBar: React.FC<TitleBarProps> = ({
  currentTheme,
  themeMode,
  isDark,
  splitMode,
  onSelectTheme,
  onToggleDark,
  onToggleSplit,
}) => {
  const theme = THEMES[currentTheme] || THEMES.focus;
  const logoSrc = isDark ? theme.darkLogo : theme.lightLogo;

  return (
    <header
      className="h-12 border-b flex items-center justify-between px-4 select-none relative z-30 transition-colors"
      style={{
        backgroundColor: 'rgb(var(--bg-primary))',
        borderColor: 'rgb(var(--border-default))',
        WebkitAppRegion: 'drag' as any,
      }}
    >
      {/* Left side: Space for macOS traffic lights + Logo & App Title */}
      <div className="flex items-center space-x-3 pl-16">
        <img
          src={logoSrc}
          alt="Dylen"
          className="h-6 w-6 object-contain pointer-events-none"
        />
        <span className="font-semibold text-xs tracking-wider" style={{ color: 'rgb(var(--text-main))' }}>
          Dylen Pentesting Tool
        </span>
      </div>

      {/* Right side: Interactive Controls (no-drag) */}
      <div className="flex items-center space-x-2" style={{ WebkitAppRegion: 'no-drag' as any }}>
        {/* Split View Toggle */}
        <button
          onClick={onToggleSplit}
          title="Toggle Dual-Panel Split View"
          className="flex items-center space-x-1.5 px-3 py-1.5 rounded-xl text-xs transition-colors border hover:opacity-80 active:scale-95"
          style={{
            backgroundColor: splitMode ? 'rgb(var(--bg-tertiary))' : 'transparent',
            borderColor: 'rgb(var(--border-default))',
            color: splitMode ? 'rgb(var(--text-accent))' : 'rgb(var(--text-muted))',
          }}
        >
          <Columns className="w-3.5 h-3.5" />
          <span className="text-[11px] font-medium">{splitMode ? 'Dual View' : 'Single View'}</span>
        </button>

        {/* Theme Selector Dropdown */}
        <div
          className="flex items-center space-x-1.5 px-2.5 py-1.5 rounded-xl border"
          style={{
            borderColor: 'rgb(var(--border-default))',
            backgroundColor: 'rgb(var(--bg-tertiary))',
          }}
        >
          <Palette className="w-3.5 h-3.5" style={{ color: 'rgb(var(--text-accent))' }} />
          <select
            value={currentTheme}
            onChange={(e) => onSelectTheme(e.target.value)}
            className="bg-transparent text-[11px] font-medium outline-none cursor-pointer"
            style={{ color: 'rgb(var(--text-main))' }}
          >
            {Object.values(THEMES).map((t) => (
              <option key={t.id} value={t.id} className="bg-white dark:bg-gray-900 text-slate-900 dark:text-gray-100">
                {t.name}
              </option>
            ))}
          </select>
        </div>

        {/* Dark / Light / System Mode Toggle */}
        <button
          type="button"
          onClick={onToggleDark}
          title={`Appearance: ${themeMode === 'system' ? 'System (Following OS)' : themeMode === 'dark' ? 'Dark Mode' : 'Light Mode'}`}
          className="flex items-center space-x-1.5 px-2.5 py-1.5 rounded-xl border transition-all hover:opacity-80 active:scale-95 cursor-pointer"
          style={{
            backgroundColor: 'rgb(var(--bg-tertiary))',
            borderColor: 'rgb(var(--border-default))',
            color: 'rgb(var(--text-main))',
          }}
        >
          {themeMode === 'system' ? (
            <Laptop className="w-3.5 h-3.5 opacity-80" />
          ) : isDark ? (
            <Sun className="w-3.5 h-3.5" />
          ) : (
            <Moon className="w-3.5 h-3.5" />
          )}
          <span className="text-[10px] font-mono capitalize opacity-70">
            {themeMode === 'system' ? 'auto' : themeMode}
          </span>
        </button>
      </div>
    </header>
  );
};
