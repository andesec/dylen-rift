import { useEffect, useState } from "react";
import { LockSimple, PencilSimple, ShieldWarning, X } from "@phosphor-icons/react";
import type { PermissionDecision, QueueItem } from "../lib/types";
import { IconButton } from "./IconButton";

interface PermissionGateDockProps {
  item: QueueItem;
  /** How many more wait for an answer. */
  more: number;
  /** Set when the request belongs to an engagement other than the open one. */
  otherEngagementName?: string | null;
  busy: boolean;
  errorMessage?: string | null;
  onDismissError?: () => void;
  onAnswer: (
    itemId: string,
    decision: PermissionDecision,
    editedCommand: string | null,
    message: string | null,
  ) => Promise<void>;
}

const APPROVE_KEY_LABEL = navigator.userAgent.includes("Macintosh") ? "⌘⏎" : "Ctrl+⏎";

function isTyping(node: EventTarget | null): boolean {
  return (
    node instanceof HTMLElement &&
    node.closest("input, textarea, select, [contenteditable]") !== null
  );
}

/** Render with `key={item.id}` so an edited command can never carry over to the next request. */
export function PermissionGateDock({
  item,
  more,
  otherEngagementName,
  busy,
  errorMessage,
  onDismissError,
  onAnswer,
}: PermissionGateDockProps) {
  const [editing, setEditing] = useState(false);
  const [draftCommand, setDraftCommand] = useState(item.command);
  const [instead, setInstead] = useState("");
  const byAgent = item.askedBy === "agent";

  const answer = async (decision: PermissionDecision, message: string | null = null) => {
    const command = draftCommand.trim();
    const edited = editing && command !== item.command ? command : null;
    await onAnswer(item.id, decision, edited, message);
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
      void answer("allow_once");
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  });

  const facts = [
    otherEngagementName,
    item.loginLabel ? `Signed in as ${item.loginLabel}` : null,
    item.stopAfterSeconds ? `Stops after ${item.stopAfterSeconds} s` : null,
    more > 0 ? `${more} more waiting` : null,
  ].filter(Boolean);

  return (
    <div className="perm-dock-wrap" role="region" aria-label="Pending approval">
      <div className="perm-dock">
        <div className="perm-top">
          <span className="perm-label">
            {item.tier === "tier3_high_impact" ? (
              <ShieldWarning size={15} />
            ) : (
              <LockSimple size={15} />
            )}
            {byAgent ? "The agent wants to run" : "Run"} {item.toolId ? item.title : "a command"}
          </span>
          {facts.length > 0 && <span className="perm-tier">{facts.join(" · ")}</span>}
        </div>

        {item.reason && <div className="perm-why">{item.reason}</div>}

        {editing ? (
          <textarea
            className="perm-edit-in"
            rows={Math.min(8, draftCommand.split("\n").length + 1)}
            value={draftCommand}
            autoFocus
            onChange={(e) => setDraftCommand(e.target.value)}
            aria-label="Edit command before approval"
          />
        ) : (
          <div className="perm-code">{item.command}</div>
        )}

        {item.warning && <div className="perm-warning">{item.warning}</div>}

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
            onClick={() => void answer("allow_once")}
          >
            Allow once
            <span className="kbd">{APPROVE_KEY_LABEL}</span>
          </button>
          <button
            type="button"
            className="pbtn pbtn-quiet"
            disabled={busy}
            onClick={() => void answer("deny")}
          >
            Deny
          </button>
          {item.onceOnly ? (
            <span className="tag">Asks every time</span>
          ) : (
            <>
              <button
                type="button"
                className="pbtn pbtn-quiet"
                disabled={busy}
                onClick={() => void answer("allow_in_engagement")}
              >
                Allow in this engagement
              </button>
              <button
                type="button"
                className="pbtn pbtn-quiet"
                disabled={busy}
                onClick={() => void answer("allow_always_in_scope")}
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
              setDraftCommand(item.command);
              setEditing((v) => !v);
            }}
          >
            {editing ? <X size={14} /> : <PencilSimple size={14} />}
            {editing ? "Cancel edit" : "Edit"}
          </button>
        </div>

        {byAgent && (
          <form
            className="perm-instead"
            onSubmit={(e) => {
              e.preventDefault();
              if (instead.trim() && !busy) void answer("deny", instead.trim());
            }}
          >
            <input
              type="text"
              className="field-in wide"
              value={instead}
              onChange={(e) => setInstead(e.target.value)}
              placeholder="Or tell the agent what to do instead"
              aria-label="Deny, and tell the agent what to do instead"
            />
            {instead.trim() && (
              <button type="submit" className="pbtn" disabled={busy}>
                Deny and send
              </button>
            )}
          </form>
        )}
      </div>
    </div>
  );
}
