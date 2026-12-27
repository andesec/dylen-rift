import { memo, useDeferredValue, useEffect, useState } from "react";
import {
  At,
  CaretRight,
  CircleNotch,
  Copy,
  GitFork,
  MagnifyingGlass,
  WarningCircle,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import type { ChatLookup, ChatTurn } from "../../lib/types";
import type { Phase } from "./chatStore";
import { Markdown } from "./Markdown";

function LookupLine({ lookup }: { lookup: ChatLookup }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="tl">
      <button
        type="button"
        className="tl-item"
        aria-expanded={open}
        data-tip={open ? undefined : "Show exactly what was read"}
        onClick={() => setOpen((v) => !v)}
      >
        {lookup.isError ? <WarningCircle size={14} /> : <MagnifyingGlass size={14} />}
        <span className="tl-text">{lookup.summary}</span>
        <CaretRight size={12} className="tl-caret" />
      </button>
      {open && <pre className="tl-content">{lookup.content}</pre>}
    </div>
  );
}

interface TurnProps {
  turn: ChatTurn;
  /** Only between answers: a fork needs a finished place to start from. */
  onFork: ((turnId: string) => void) | null;
}

export const ChatTurnView = memo(function ChatTurnView({ turn, onFork }: TurnProps) {
  // Rendering Markdown for a long answer can take longer than the next piece needs to arrive.
  const content = useDeferredValue(turn.content);

  if (turn.role === "tool") {
    return (
      <div className="turn">
        {turn.lookups.map((lookup, index) => (
          <LookupLine key={index} lookup={lookup} />
        ))}
      </div>
    );
  }

  if (turn.role === "user") {
    return (
      <div className="turn turn-user">
        {turn.mentions.length > 0 && (
          <div className="ctx-chips">
            {turn.mentions.map((label, index) => (
              <span key={index} className="ctx-chip">
                <At size={12} />
                <span className="ctx-text">{label}</span>
              </span>
            ))}
          </div>
        )}
        {turn.content && <div className="user-line">{turn.content}</div>}
      </div>
    );
  }

  if (!turn.content && !turn.notice) return null;
  return (
    <div className="turn">
      {content && <Markdown text={content} />}
      {turn.notice && (
        <div className={`turn-notice ${turn.status === "complete" ? "" : "warn"}`}>
          {turn.notice}
        </div>
      )}
      {turn.status === "cut_off" && !turn.notice && (
        <div className="turn-notice warn">This answer was cut off when Rift closed.</div>
      )}
      {turn.content && turn.status !== "streaming" && (
        <div className="turn-acts">
          <IconButton
            label="Copy answer"
            onClick={() => void navigator.clipboard.writeText(turn.content)}
          >
            <Copy size={14} />
          </IconButton>
          {onFork && (
            <IconButton
              label="Fork from here to try something else"
              onClick={() => onFork(turn.id)}
            >
              <GitFork size={14} />
            </IconButton>
          )}
          {turn.model && <span className="turn-model">{turn.model}</span>}
        </div>
      )}
    </div>
  );
});

/** Says what a running answer is doing while there is no text to watch. */
export function PhaseLine({ phase }: { phase: Phase }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (phase.kind !== "waiting") return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [phase]);

  let text = "Thinking…";
  if (phase.kind === "shortening") {
    text = "Summarizing the start of this chat to make room…";
  } else if (phase.kind === "waiting") {
    const left = Math.max(0, Math.ceil((phase.until - now) / 1000));
    text = left > 0 ? `${phase.reason} Trying again in ${left} s.` : "Trying again…";
  }
  return (
    <div className="phase" role="status">
      <CircleNotch size={14} className="spin" />
      {text}
    </div>
  );
}
