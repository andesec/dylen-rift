import React, { useEffect } from 'react';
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
      // Never turn typing, native button activation, or modified keys into approval.
      if (e.defaultPrevented || e.repeat || e.isComposing || e.ctrlKey || e.metaKey || e.altKey || target.closest('input, textarea, select, button, [contenteditable="true"]')) return;

      const pressedKey = e.key.toLowerCase();
      const matched = pendingChoice.options.find(
        (opt) => opt.key.toLowerCase() === pressedKey
      );
      if (matched) {
        e.preventDefault();
        onSelectChoice(pendingChoice.id, matched.key);
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [pendingChoice, onSelectChoice]);

  if (!pendingChoice) return null;

  return (
    <div className="decision-panel" role="region" aria-label="Decision needed">
      <div>
        {/* Question Text */}
        <p className="decision-question">
          {pendingChoice.question}
        </p>

        {/* Action Buttons Row */}
        <div className="decision-options">
          {pendingChoice.options.map((opt) => {
            const k = opt.key.toLowerCase();
            const isAffirmative = k === 'yes' || k === 'once' || k === 'a' || k === 'approve' || k === 'allow';

            return (
              <button
                key={opt.key}
                type="button"
                onClick={() => onSelectChoice(pendingChoice.id, opt.key)}
                className={`decision-button ${isAffirmative ? 'decision-primary' : ''}`}
              >
                <span>{opt.label}</span>
                {opt.key.length === 1 && <span className="decision-shortcut">
                  [{opt.key.toUpperCase()}]
                </span>}
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
};

export default ApprovalModal;
