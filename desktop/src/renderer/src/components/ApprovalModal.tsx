import React, { useEffect } from 'react';
import { ShieldAlert, Sparkles, CornerDownLeft } from 'lucide-react';
import { PendingChoice } from '../types';

interface ApprovalModalProps {
  pendingChoice: PendingChoice | null;
  themeColors?: any;
  onSelectChoice: (requestId: string, key: string) => void;
}

export const ApprovalModal: React.FC<ApprovalModalProps> = ({ pendingChoice, onSelectChoice }) => {
  useEffect(() => {
    if (!pendingChoice) return;

    const handleKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      if (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA') {
        if (e.key === 'Enter' && !e.shiftKey && pendingChoice.default) {
          e.preventDefault();
          onSelectChoice(pendingChoice.id, pendingChoice.default);
          return;
        }
        return;
      }

      const pressedKey = e.key.toLowerCase();
      const matched = pendingChoice.options.find(
        (opt) => opt.key.toLowerCase() === pressedKey
      );
      if (matched) {
        e.preventDefault();
        onSelectChoice(pendingChoice.id, matched.key);
      } else if (e.key === 'Enter' && pendingChoice.default) {
        e.preventDefault();
        onSelectChoice(pendingChoice.id, pendingChoice.default);
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [pendingChoice, onSelectChoice]);

  if (!pendingChoice) return null;

  const isScopeGate =
    pendingChoice.question.toLowerCase().includes('permission') ||
    pendingChoice.question.toLowerCase().includes('action') ||
    pendingChoice.question.toLowerCase().includes('scope') ||
    pendingChoice.options.some((o) => ['once', 'engagement', 'skip', 'abort'].includes(o.key.toLowerCase()));

  return (
    <div className="w-full mb-3 animate-in fade-in slide-in-from-bottom-2 duration-150">
      <div
        className="rounded-2xl border p-4 shadow-xl space-y-3 transition-all"
        style={{
          backgroundColor: 'rgb(var(--bg-secondary))',
          borderColor: 'rgb(var(--border-default))',
        }}
      >
        {/* Header */}
        <div className="flex items-center justify-between">
          <div className="flex items-center space-x-2">
            <div
              className="p-1.5 rounded-lg flex items-center justify-center"
              style={{
                backgroundColor: 'rgb(var(--bg-tertiary))',
                color: 'rgb(var(--text-accent))',
              }}
            >
              {isScopeGate ? <ShieldAlert className="w-4 h-4" /> : <Sparkles className="w-4 h-4" />}
            </div>
            <div>
              <span className="font-semibold text-xs" style={{ color: 'rgb(var(--text-main))' }}>
                {isScopeGate ? 'ScopeGate Decision Required' : 'Select an Option'}
              </span>
              <span className="text-[10px] opacity-60 ml-2 font-mono" style={{ color: 'rgb(var(--text-muted))' }}>
                Interactive inline prompt
              </span>
            </div>
          </div>

          {pendingChoice.default && (
            <div className="flex items-center space-x-1 text-[10px] font-mono opacity-60" style={{ color: 'rgb(var(--text-muted))' }}>
              <span>Default:</span>
              <span className="font-bold text-xs uppercase px-1.5 py-0.5 rounded bg-black/30 text-white">
                {pendingChoice.default}
              </span>
            </div>
          )}
        </div>

        {/* Question / Command Body */}
        <div
          className="p-3 rounded-xl text-xs font-mono whitespace-pre-wrap leading-relaxed border max-h-36 overflow-y-auto"
          style={{
            backgroundColor: 'rgb(var(--bg-primary))',
            borderColor: 'rgb(var(--border-default))',
            color: 'rgb(var(--text-main))',
          }}
        >
          {pendingChoice.question}
        </div>

        {/* Action Buttons Row / Slider */}
        <div className="flex items-center flex-wrap gap-2 pt-1">
          {pendingChoice.options.map((opt) => {
            const k = opt.key.toLowerCase();
            const isAllowOnce = k === 'once' || k === 'a' || k === 'yes' || k === 'allow' || k === 'approve';
            const isAlways = k === 'engagement' || k === 'always';
            const isSkip = k === 'skip' || k === 's';
            const isAbort = k === 'abort' || k === 'no' || k === 'reject' || k === 'r';
            const isDefault = pendingChoice.default?.toLowerCase() === k;

            let btnBg = 'rgb(var(--bg-tertiary))';
            let btnColor = 'rgb(var(--text-main))';
            let btnBorder = 'rgb(var(--border-default))';

            if (isAllowOnce) {
              btnBg = 'rgb(var(--btn-primary-bg, 37, 99, 235))';
              btnColor = '#ffffff';
            } else if (isAlways) {
              btnBg = 'rgb(16, 185, 129)';
              btnColor = '#ffffff';
            } else if (isSkip) {
              btnBg = 'rgb(217, 119, 6)';
              btnColor = '#ffffff';
            } else if (isAbort) {
              btnBg = 'rgb(220, 38, 38)';
              btnColor = '#ffffff';
            }

            return (
              <button
                key={opt.key}
                type="button"
                onClick={() => onSelectChoice(pendingChoice.id, opt.key)}
                className={`px-3.5 py-2 rounded-xl text-xs font-semibold flex items-center space-x-2 transition-all hover:opacity-90 active:scale-95 cursor-pointer shadow-sm ${
                  isDefault ? 'ring-2 ring-white/40' : ''
                }`}
                style={{
                  backgroundColor: btnBg,
                  color: btnColor,
                  border: `1px solid ${btnBorder}`,
                }}
              >
                <span>{opt.label}</span>
                <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-black/40 text-white uppercase">
                  {opt.key}
                </span>
                {isDefault && <CornerDownLeft className="w-3 h-3 opacity-80" />}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
};
export default ApprovalModal;
