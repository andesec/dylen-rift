import React, { useEffect } from 'react';
import { Info } from '@phosphor-icons/react';
import { PendingChoice } from '../types';

interface ApprovalModalProps {
  pendingChoice: PendingChoice | null;
  context?: { purpose: string; target?: string; command: string; verdict: string; config_path?: string; config_version?: string; required_change?: string; expected_effect?: string } | null;
  onSelectChoice: (requestId: string, key: string) => void;
}

export const ApprovalModal: React.FC<ApprovalModalProps> = ({ pendingChoice, context, onSelectChoice }) => {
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
        <div className="decision-eyebrow"><Info size={15} aria-hidden="true" />Decision needed</div>
        {/* Question Text */}
        <p className="decision-question">
          {pendingChoice.question}
        </p>
        {context && <div className="decision-context">
          <p><strong>Purpose</strong><span>{context.purpose}</span></p>
          {context.target && <p><strong>Exact target</strong><span>{context.target}</span></p>}
          <p><strong>Policy verdict</strong><span>{context.verdict}</span></p>
          {context.expected_effect && <p><strong>Expected effect</strong><span>{context.expected_effect}</span></p>}
          {context.config_path && <p><strong>Configuration</strong><span>{context.config_path}{context.config_version ? ` · ${context.config_version}` : ''}</span></p>}
          {context.required_change && <p><strong>Saved change</strong><span>{context.required_change}</span></p>}
          <details><summary>Technical detail</summary><code>{context.command}</code></details>
        </div>}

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
