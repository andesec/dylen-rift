import { useEffect, useState } from "react";
import { LockSimple, PencilSimple, ShieldWarning, X } from "@phosphor-icons/react";
import type { PendingApproval, PermissionDecision } from "../lib/types";
import { IconButton } from "./IconButton";

interface PermissionGateDockProps {
  approval: PendingApproval;
  /** Set when the request belongs to an engagement other than the open one. */
  otherEngagementName?: string | null;
  busy: boolean;
  errorMessage?: string | null;
  onDismissError?: () => void;
  onResolve: (
    approvalId: string,
    decision: PermissionDecision,
    editedCommand?: string | null,
  ) => Promise<void>;
}

const APPROVE_KEY_LABEL = navigator.userAgent.includes("Macintosh") ? "⌘⏎" : "Ctrl+⏎";

function isTyping(node: EventTarget | null): boolean {
  return (
    node instanceof HTMLElement &&
    node.closest("input, textarea, select, [contenteditable]") !== null
  );
}

/** Render with `key={approval.id}` so an edited command can never carry over to the next request. */
export function PermissionGateDock({
  approval,
  otherEngagementName,
  busy,
  errorMessage,
  onDismissError,
  onResolve,
}: PermissionGateDockProps) {
  const [editing, setEditing] = useState(false);
  const [draftCommand, setDraftCommand] = useState(approval.commandPreview);

  const handleDecision = async (decision: PermissionDecision) => {
    const edited =
      editing && draftCommand.trim() !== approval.commandPreview
        ? draftCommand.trim()
        : null;
    await onResolve(approval.id, decision, edited);
    setEditing(false);
  };

  // Cmd/Ctrl+Enter approves once. Plain Enter never does, and neither does the shortcut
  // while the user is typing somewhere else, such as in the terminal.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Enter" || !(e.metaKey || e.ctrlKey) || e.repeat || busy) return;
      const inEditField =
        e.target instanceof HTMLElement && e.target.classList.contains("perm-edit-in");
      if (isTyping(e.target) && !inEditField) return;
      // A focused button in the gate, such as Deny, keeps its own meaning.
      if (e.target instanceof Element && e.target.closest(".perm-btns button")) return;
      e.preventDefault();
      void handleDecision("allow_once");
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  });

  return (
    <div className="perm-dock-wrap" role="region" aria-label="Pending tool approval">
      <div className="perm-dock">
        <div className="perm-top">
          <span className="perm-label">
            {approval.destructiveCeiling ? (
              <ShieldWarning size={15} />
            ) : (
              <LockSimple size={15} />
            )}
            {approval.summary} · Needs approval
          </span>
          <span className="perm-tier">
            {otherEngagementName ? `${otherEngagementName} · ` : ""}
            {approval.targetDisplay} · Max {approval.maxRequestsPerSec} req/s
          </span>
        </div>

        {editing ? (
          <input
            type="text"
            className="perm-edit-in"
            value={draftCommand}
            autoFocus
            onChange={(e) => setDraftCommand(e.target.value)}
            aria-label="Edit command before approval"
          />
        ) : (
          <div className="perm-code">{approval.commandPreview}</div>
        )}

        {errorMessage && (
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{errorMessage}</div>
            {onDismissError && (
              <IconButton label="Dismiss" onClick={onDismissError}>
                <X size={15} />
              </IconButton>
            )}
          </div>
        )}

        <div className="perm-btns">
          <button
            type="button"
            className="pbtn pbtn-primary"
            disabled={busy}
            onClick={() => void handleDecision("allow_once")}
          >
            Allow once
            <span className="kbd">{APPROVE_KEY_LABEL}</span>
          </button>
          <button
            type="button"
            className="pbtn pbtn-quiet"
            disabled={busy}
            onClick={() => void handleDecision("deny")}
          >
            Deny
          </button>
          {approval.destructiveCeiling ? (
            <span className="tag">High-impact, so it asks every time</span>
          ) : (
            <>
              <button
                type="button"
                className="pbtn pbtn-quiet"
                disabled={busy}
                onClick={() => void handleDecision("allow_in_engagement")}
              >
                Allow in this engagement
              </button>
              <button
                type="button"
                className="pbtn pbtn-quiet"
                disabled={busy}
                onClick={() => void handleDecision("allow_always_in_scope")}
              >
                Allow always (in scope)
              </button>
            </>
          )}
          <button
            type="button"
            className="pbtn pbtn-quiet"
            disabled={busy}
            onClick={() => {
              setDraftCommand(approval.commandPreview);
              setEditing((v) => !v);
            }}
          >
            {editing ? <X size={14} /> : <PencilSimple size={14} />}
            {editing ? "Cancel edit" : "Edit"}
          </button>
        </div>
      </div>
    </div>
  );
}
