import React, { useEffect } from 'react';
import { CornerDownLeft } from 'lucide-react';
import { PendingChoice } from '../types';

interface ApprovalModalProps {
  pendingChoice: PendingChoice | null;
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

  return (
    <div className="w-full mb-2.5">
      <div className="rounded-xl border border-theme-default bg-theme-secondary p-3 space-y-2 shadow-sm">
        {/* Question Text */}
        <p className="text-xs font-medium text-slate-800 dark:text-slate-200 leading-relaxed">
          {pendingChoice.question}
        </p>

        {/* Action Buttons Row */}
        <div className="flex items-center flex-wrap gap-1.5 pt-0.5">
          {pendingChoice.options.map((opt) => {
            const k = opt.key.toLowerCase();
            const isAffirmative = k === 'yes' || k === 'once' || k === 'a' || k === 'approve' || k === 'allow';
            const isDefault = pendingChoice.default?.toLowerCase() === k;

            return (
              <button
                key={opt.key}
                type="button"
                onClick={() => onSelectChoice(pendingChoice.id, opt.key)}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium flex items-center space-x-1.5 transition-colors cursor-pointer border ${
                  isAffirmative
                    ? 'bg-blue-600 hover:bg-blue-700 text-white border-blue-600 shadow-xs'
                    : 'bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 border-slate-300 dark:border-slate-700'
                }`}
              >
                <span>{opt.label}</span>
                <span className="text-[10px] font-mono text-slate-300 dark:text-slate-400">
                  [{opt.key.toUpperCase()}]
                </span>
                {isDefault && <CornerDownLeft className="w-3 h-3 text-slate-300 dark:text-slate-400" />}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
};

export default ApprovalModal;
