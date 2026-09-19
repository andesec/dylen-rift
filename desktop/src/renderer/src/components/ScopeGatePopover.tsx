import React from 'react';
import { Shield, ShieldAlert, ShieldCheck, Check, X } from 'lucide-react';

interface ScopeGatePopoverProps {
  isOpen: boolean;
  currentPreset: string;
  onClose: () => void;
  onSelectPreset: (preset: 'ask' | 'auto' | 'configured') => void;
}

export const ScopeGatePopover: React.FC<ScopeGatePopoverProps> = ({
  isOpen,
  currentPreset,
  onClose,
  onSelectPreset,
}) => {
  if (!isOpen) return null;

  const presets: { id: 'ask' | 'auto' | 'configured'; name: string; desc: string; icon: React.ReactNode }[] = [
    {
      id: 'ask',
      name: 'Ask (Interactive)',
      desc: 'Prompt for approval before every shell, HTTP, and browser tool call.',
      icon: <ShieldAlert className="w-4 h-4 text-amber-400" />,
    },
    {
      id: 'auto',
      name: 'Auto (Scoped)',
      desc: 'Automatically execute commands that stay strictly inside authorized target scope.',
      icon: <ShieldCheck className="w-4 h-4 text-green-400" />,
    },
    {
      id: 'configured',
      name: 'Configured Rules',
      desc: 'Execute based on your persistent whitelist rules with default-deny fallback.',
      icon: <Shield className="w-4 h-4 text-blue-400" />,
    },
  ];

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-in fade-in duration-150">
      <div
        className="w-full max-w-sm rounded-2xl border shadow-2xl overflow-hidden flex flex-col animate-in zoom-in-95 duration-150"
        style={{
          backgroundColor: 'rgb(var(--bg-secondary))',
          borderColor: 'rgb(var(--border-default))',
        }}
      >
        <div
          className="p-4 border-b flex items-center justify-between"
          style={{
            borderColor: 'rgb(var(--border-default))',
            backgroundColor: 'rgb(var(--bg-primary))',
          }}
        >
          <div>
            <h3 className="font-semibold text-sm" style={{ color: 'rgb(var(--text-main))' }}>
              ScopeGate Permissions
            </h3>
            <p className="text-[11px] opacity-60 mt-0.5" style={{ color: 'rgb(var(--text-muted))' }}>
              Deterministic fail-closed boundary
            </p>
          </div>
          <button
            onClick={onClose}
            className="p-1 rounded-lg hover:bg-white/10 transition-colors"
            style={{ color: 'rgb(var(--text-muted))' }}
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-2 space-y-1">
          {presets.map((p) => {
            const isSelected = p.id === currentPreset.toLowerCase();
            return (
              <button
                key={p.id}
                onClick={() => {
                  onSelectPreset(p.id);
                  onClose();
                }}
                className={`w-full text-left px-3.5 py-3 rounded-xl text-xs flex items-center justify-between transition-all ${
                  isSelected ? 'font-semibold shadow-sm' : 'hover:bg-white/5 opacity-80 hover:opacity-100'
                }`}
                style={{
                  backgroundColor: isSelected ? 'rgb(var(--bg-tertiary))' : 'transparent',
                  color: isSelected ? 'rgb(var(--text-accent))' : 'rgb(var(--text-main))',
                  border: isSelected ? '1px solid rgb(var(--border-default))' : '1px solid transparent',
                }}
              >
                <div className="space-y-1 max-w-[85%]">
                  <div className="flex items-center space-x-2">
                    {p.icon}
                    <span>{p.name}</span>
                  </div>
                  <div className="text-[10px] opacity-60 leading-relaxed" style={{ color: 'rgb(var(--text-muted))' }}>
                    {p.desc}
                  </div>
                </div>
                {isSelected && <Check className="w-4 h-4 flex-shrink-0" style={{ color: 'rgb(var(--text-accent))' }} />}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
};
