import { useState } from "react";
import { LockSimple, PencilSimple, ShieldWarning } from "@phosphor-icons/react";
import type { PendingApproval, PermissionDecision } from "../lib/types";

interface PermissionGateDockProps {
  approval: PendingApproval;
  busy: boolean;
  errorMessage?: string | null;
  onDismissError?: () => void;
  onResolve: (
    approvalId: string,
    decision: PermissionDecision,
    editedCommand?: string | null,
  ) => Promise<void>;
}

export function PermissionGateDock({
  approval,
  busy,
  errorMessage,
  onDismissError,
  onResolve,
}: PermissionGateDockProps) {
  const [editing, setEditing] = useState(false);
  const [draftCommand, setDraftCommand] = useState(approval.commandPreview);

  const handleDecision = async (decision: PermissionDecision) => {
    const edited = editing && draftCommand.trim() !== approval.commandPreview
      ? draftCommand.trim()
      : null;
    await onResolve(approval.id, decision, edited);
    setEditing(false);
  };

  return (
    <div className="perm-dock-wrap" role="region" aria-label="Pending tool approval">
      <div className="perm-dock">
        <div className="perm-top">
          <span className="perm-label">
            {approval.destructiveCeiling ? (
              <ShieldWarning size={15} weight="bold" />
            ) : (
              <LockSimple size={15} weight="bold" />
            )}
            {approval.summary} · Needs approval
          </span>
          <span className="perm-tier">
            {approval.targetDisplay} · Max {approval.maxRequestsPerSec} req/s
          </span>
        </div>

        {editing ? (
          <input
            type="text"
            className="perm-edit-in"
            value={draftCommand}
            onChange={(e) => setDraftCommand(e.target.value)}
            aria-label="Edit command before approval"
          />
        ) : (
          <div className="perm-code">{approval.commandPreview}</div>
        )}

        {errorMessage && (
          <div className="notice notice-err">
            <div className="notice-body">
              <div className="notice-sub">{errorMessage}</div>
            </div>
            {onDismissError && (
              <button
                type="button"
                className="pbtn btn-tight"
                onClick={onDismissError}
              >
                Dismiss
              </button>
            )}
          </div>
        )}

        <div className="perm-bar">
          <div className="perm-btns">
            <button
              type="button"
              className="pbtn pbtn-primary"
              disabled={busy}
              onClick={() => handleDecision("allow_once")}
            >
              Allow once
            </button>

            {approval.destructiveCeiling ? (
              <span className="tag tag-warn">
                <LockSimple size={12} weight="bold" />
                High-impact action · always ask once
              </span>
            ) : (
              <>
                <button
                  type="button"
                  className="pbtn"
                  disabled={busy}
                  onClick={() => handleDecision("allow_in_engagement")}
                >
                  Allow in this engagement
                </button>
                <button
                  type="button"
                  className="pbtn"
                  disabled={busy}
                  onClick={() => handleDecision("allow_always_in_scope")}
                >
                  Allow always (in scope)
                </button>
              </>
            )}

            <button
              type="button"
              className="pbtn"
              disabled={busy}
              onClick={() => {
                setDraftCommand(approval.commandPreview);
                setEditing((v) => !v);
              }}
            >
              <PencilSimple size={14} />
              {editing ? "Cancel edit" : "Edit"}
            </button>

            <button
              type="button"
              className="pbtn pbtn-ghost"
              disabled={busy}
              onClick={() => handleDecision("deny")}
            >
              Deny
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
