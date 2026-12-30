import { memo, useDeferredValue, useState } from "react";
import {
  ArrowsLeftRight,
  At,
  CaretRight,
  CircleNotch,
  Copy,
  GitFork,
  Circle,
  LockSimple,
  MagnifyingGlass,
  Pause,
  Stop,
  TerminalWindow,
  WarningCircle,
  Wrench,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import type { ChatLookup, ChatTurn, QueueItem, QueueView } from "../../lib/types";
import { api } from "../../lib/api";
import { useNow } from "../../lib/useNow";
import { elapsed, isActive, whyWaiting } from "../queue/queueStore";
import type { Phase } from "./chatStore";
import { Markdown } from "./Markdown";

function LookupLine({
  lookup,
  onShowOutput,
  onShowRequests,
  onOpenRequest,
}: {
  lookup: ChatLookup;
  onShowOutput: (itemId: string) => void;
  onShowRequests: (itemId: string, title: string) => void;
  onOpenRequest: (id: number) => void;
}) {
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
        {lookup.isError ? (
          <WarningCircle size={14} />
        ) : lookup.run ? (
          <Wrench size={14} />
        ) : lookup.request !== null ? (
          <ArrowsLeftRight size={14} />
        ) : (
          <MagnifyingGlass size={14} />
        )}
        <span className="tl-text">{lookup.summary}</span>
        <CaretRight size={12} className="tl-caret" />
      </button>
      {open && (
        <>
          <pre className="tl-content">{lookup.content}</pre>
          {lookup.request !== null && (
            <button
              type="button"
              className="link-btn"
              onClick={() => lookup.request !== null && onOpenRequest(lookup.request)}
            >
              Open in HTTP
            </button>
          )}
          {lookup.run && (
            <>
              <button
                type="button"
                className="link-btn"
                onClick={() => lookup.run && onShowOutput(lookup.run)}
              >
                Show the whole output
              </button>
              <button
                type="button"
                className="link-btn"
                onClick={() => lookup.run && onShowRequests(lookup.run, lookup.summary)}
              >
                Show requests
              </button>
            </>
          )}
        </>
      )}
    </div>
  );
}

/** What the agent is running or waiting for right now, before there are results. */
export function OpenRuns({
  queue,
  threadId,
  startingContainer,
  onStartContainer,
  onStop,
  onShowRequests,
}: {
  queue: QueueView;
  threadId: string;
  startingContainer: boolean;
  onStartContainer: () => void;
  onStop: (itemId: string) => void;
  onShowRequests: (itemId: string, title: string) => void;
}) {
  const items = queue.open.filter((item) => item.threadId === threadId);
  const now = useNow(items.some(isActive));
  if (items.length === 0) return null;
  const containerOff =
    queue.hold?.kind === "container_off" && items.some((item) => item.state === "waiting");
  return (
    <div className="turn" role="status">
      {items.map((item) => (
        <div key={item.id} className="run-line">
          <RunIcon item={item} />
          <span className="tl-text">{item.title}</span>
          <span className="run-line-detail">
            {item.state === "running"
              ? elapsed(item.startedAt ?? item.createdAt, now)
              : item.state === "held_by_hours"
                ? "On hold until testing hours start"
                : item.state === "held_by_target"
                  ? "On hold"
                  : whyWaiting(item, queue)}
          </span>
          {isActive(item) && (
            <IconButton
              label="Show requests"
              onClick={() => onShowRequests(item.id, item.title)}
            >
              <ArrowsLeftRight size={13} />
            </IconButton>
          )}
          <IconButton
            label={isActive(item) ? "Stop" : "Take out of the queue"}
            onClick={() => onStop(item.id)}
          >
            <Stop size={13} />
          </IconButton>
        </div>
      ))}
      {items
        .filter((item) => item.state === "held_by_target")
        .map((item) => (
          <div key={item.id} className="turn-notice warn">
            {item.note ?? "The target stopped answering."} Resume it in the Queue.
          </div>
        ))}
      {containerOff && (
        <div>
          <button
            type="button"
            className="pbtn pbtn-primary"
            disabled={startingContainer}
            onClick={onStartContainer}
          >
            <TerminalWindow size={14} />
            {startingContainer ? "Starting…" : "Start container"}
          </button>
        </div>
      )}
      {queue.switches.queuePaused && items.some((item) => item.state === "waiting") && (
        <div>
          <button
            type="button"
            className="pbtn"
            onClick={() => void api.pauseQueue(queue.engagementId, false)}
          >
            Resume the queue
          </button>
        </div>
      )}
    </div>
  );
}

function RunIcon({ item }: { item: QueueItem }) {
  switch (item.state) {
    case "running":
      return <CircleNotch size={14} className="spin" />;
    case "needs_approval":
      return (
        <span className="st st-warn">
          <LockSimple size={14} />
        </span>
      );
    case "held_by_hours":
    case "held_by_target":
      return <Pause size={14} />;
    default:
      return <Circle size={14} />;
  }
}

interface TurnProps {
  turn: ChatTurn;
  /** Only between answers: a fork needs a finished place to start from. */
  onFork: ((turnId: string) => void) | null;
  onShowOutput: (itemId: string) => void;
  onShowRequests: (itemId: string, title: string) => void;
  onOpenRequest: (id: number) => void;
}

export const ChatTurnView = memo(function ChatTurnView({
  turn,
  onFork,
  onShowOutput,
  onShowRequests,
  onOpenRequest,
}: TurnProps) {
  // Rendering Markdown for a long answer can take longer than the next piece needs to arrive.
  const content = useDeferredValue(turn.content);

  if (turn.role === "tool") {
    return (
      <div className="turn">
        {turn.lookups.map((lookup, index) => (
          <LookupLine
            key={index}
            lookup={lookup}
            onShowOutput={onShowOutput}
            onShowRequests={onShowRequests}
            onOpenRequest={onOpenRequest}
          />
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
  const now = useNow(phase.kind === "waiting");
  let text = "Thinking…";
  if (phase.kind === "shortening") {
    text = "Summarizing the start of this chat to make room…";
  } else if (phase.kind === "paused") {
    text = "The agent is paused. Resume it in the title bar.";
  } else if (phase.kind === "waiting") {
    const left = Math.max(0, Math.ceil((phase.until - now) / 1000));
    text = left > 0 ? `${phase.reason} Trying again in ${left} s.` : "Trying again…";
  }
  return (
    <div className="phase" role="status">
      {phase.kind === "paused" ? (
        <Pause size={14} />
      ) : (
        <CircleNotch size={14} className="spin" />
      )}
      {text}
    </div>
  );
}
