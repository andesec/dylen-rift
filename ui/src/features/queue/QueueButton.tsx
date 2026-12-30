import { useCallback, useLayoutEffect, useRef, useState } from "react";
import {
  ArrowsSplit,
  ArrowUp,
  ArrowsLeftRight,
  ChatCircle,
  CheckCircle,
  Circle,
  CircleNotch,
  LockSimple,
  Pause,
  Play,
  Prohibit,
  Queue as QueueIcon,
  Stop,
  TerminalWindow,
  WarningCircle,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { StateIcon, type StateTone } from "../../components/StateIcon";
import { api, toUserError } from "../../lib/api";
import { placeNear } from "../../lib/placeNear";
import type { QueueItem, QueueView } from "../../lib/types";
import { useDismiss } from "../../lib/useDismiss";
import { useNow } from "../../lib/useNow";
import { requestCount } from "../../lib/webFormat";
import { elapsed, isActive, useSpeed, whyWaiting } from "./queueStore";

interface QueueButtonProps {
  queue: QueueView;
  maxRequestsPerSec: number;
  startingContainer: boolean;
  onStartContainer: () => void;
  onOpenScope: () => void;
  onWatch: (item: QueueItem) => void;
  onShowOutput: (itemId: string) => void;
  onShowRequests: (item: QueueItem) => void;
  /** Prepares a message about a run that is on hold. */
  onAskInChat: (item: QueueItem) => void;
}

function endingOf(item: QueueItem): { label: string; tone: StateTone; icon: React.ReactNode } {
  switch (item.state) {
    case "finished":
      return item.result?.outcome === "incomplete"
        ? { label: "Incomplete", tone: "quiet", icon: <WarningCircle size={16} /> }
        : { label: "Finished", tone: "quiet", icon: <CheckCircle size={16} /> };
    case "failed":
      return { label: "Couldn’t check", tone: "red", icon: <WarningCircle size={16} /> };
    case "interrupted":
      return { label: "Interrupted", tone: "red", icon: <WarningCircle size={16} /> };
    case "blocked":
      return { label: "Blocked by scope", tone: "red", icon: <Prohibit size={16} /> };
    case "denied":
      return { label: "Denied", tone: "quiet", icon: <Prohibit size={16} /> };
    case "removed":
      return { label: "Removed", tone: "quiet", icon: <X size={16} /> };
    default:
      return { label: "Stopped", tone: "quiet", icon: <Stop size={16} /> };
  }
}

/** The title bar's "1 running · 3 waiting", and the list behind it. */
export function QueueButton({
  queue,
  maxRequestsPerSec,
  startingContainer,
  onStartContainer,
  onOpenScope,
  onWatch,
  onShowOutput,
  onShowRequests,
  onAskInChat,
}: QueueButtonProps) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const wrapRef = useRef<HTMLSpanElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const close = useCallback(() => setOpen(false), []);
  useDismiss(open, wrapRef, menuRef, close);

  useLayoutEffect(() => {
    const menu = menuRef.current;
    const wrap = wrapRef.current;
    if (!open || !menu || !wrap) return;
    const place = () => placeNear(menu, wrap, "end", 6);
    place();
    const observer = new ResizeObserver(place);
    observer.observe(menu);
    return () => observer.disconnect();
  }, [open]);

  const running = queue.open.filter(isActive);
  const onHold = running.filter((item) => item.state !== "running").length;
  const waiting = queue.open.filter((item) => !isActive(item));
  const asking = queue.open.some(
    (item) => item.state === "needs_approval" || item.state === "held_by_target",
  );
  const paused = queue.switches.queuePaused;
  const now = useNow(open && running.length > 0);
  const speed = useSpeed(queue.engagementId);

  const act = (action: Promise<void>) => {
    setError(null);
    action.catch((err) => setError(toUserError(err, "That didn’t work. Try again.")));
  };
  const counts = [
    paused ? "Paused" : null,
    running.length > onHold ? `${running.length - onHold} running` : null,
    onHold > 0 ? `${onHold} on hold` : null,
    waiting.length > 0 ? `${waiting.length} waiting` : null,
  ].filter(Boolean);
  const text = counts.length > 0 ? counts.join(" · ") : "Queue";

  return (
    <span ref={wrapRef} className="menu-wrap">
      <button
        type="button"
        className={`tb-btn ${asking ? "tb-btn-warn" : ""}`}
        aria-expanded={open}
        aria-label={`Queue: ${counts.join(", ") || "empty"}`}
        data-tip={open ? undefined : "What runs now and next"}
        onClick={() => setOpen((v) => !v)}
      >
        {running.length > onHold ? (
          <CircleNotch size={14} className="spin" />
        ) : onHold > 0 ? (
          <Pause size={14} />
        ) : (
          <QueueIcon size={14} />
        )}
        <span className="tb-btn-text">{text}</span>
      </button>
      {open && (
        <div ref={menuRef} className="menu queue-menu" role="group" aria-label="Queue">
          <div className="queue-head">
            <strong>Queue</strong>
            <span>
              {speed > 0
                ? `${speed} of ${maxRequestsPerSec} requests per second`
                : `Up to ${maxRequestsPerSec} requests per second`}
            </span>
            <IconButton
              label={
                paused
                  ? "Resume the queue"
                  : "Pause the queue: what runs goes on, nothing new starts"
              }
              onClick={() => act(api.pauseQueue(queue.engagementId, !paused))}
            >
              {paused ? <Play size={15} /> : <Pause size={15} />}
            </IconButton>
          </div>

          {error && (
            <div className="queue-note" role="alert">
              {error}
            </div>
          )}
          {queue.hold?.kind === "container_off" && (
            <div className="queue-note">
              <span>The container is off, so nothing can run.</span>
              <button
                type="button"
                className="pbtn pbtn-primary"
                disabled={startingContainer}
                onClick={onStartContainer}
              >
                {startingContainer ? "Starting…" : "Start container"}
              </button>
            </div>
          )}
          {queue.hold?.kind === "unsafe" && (
            <div className="queue-note">
              <span>{queue.hold.reason}</span>
              <button
                type="button"
                className="link-btn"
                onClick={() => {
                  close();
                  onOpenScope();
                }}
              >
                Scope &amp; rules
              </button>
            </div>
          )}

          <div className="queue-list" aria-live="polite">
            {running.map((item) => (
              <QueueRow
                key={item.id}
                item={item}
                detail={[
                  item.requests === null ? null : requestCount(item.requests),
                  item.state === "held_by_hours"
                    ? "On hold until testing hours start"
                    : item.state === "held_by_target"
                      ? "On hold"
                      : elapsed(item.startedAt ?? item.createdAt, now),
                ]
                  .filter(Boolean)
                  .join(" · ")}
                below={
                  item.state === "held_by_target" && (
                    <HeldByTarget
                      item={item}
                      onAct={act}
                      onAskInChat={() => {
                        close();
                        onAskInChat(item);
                      }}
                    />
                  )
                }
                icon={
                  <StateIcon
                    label={item.state === "running" ? "Running" : "On hold"}
                    tone={item.state === "held_by_target" ? "warn" : "accent"}
                  >
                    {item.state === "running" ? (
                      <CircleNotch size={16} className="spin" />
                    ) : (
                      <Pause size={16} />
                    )}
                  </StateIcon>
                }
              >
                <IconButton
                  label="Show requests"
                  onClick={() => {
                    close();
                    onShowRequests(item);
                  }}
                >
                  <ArrowsLeftRight size={15} />
                </IconButton>
                {item.request === null && (
                  <IconButton
                    label="Watch in Runs"
                    onClick={() => {
                      close();
                      onWatch(item);
                    }}
                  >
                    <TerminalWindow size={15} />
                  </IconButton>
                )}
                {item.state !== "held_by_target" && (
                  <IconButton label="Stop" onClick={() => act(api.stopQueueItem(item.id))}>
                    <Stop size={15} />
                  </IconButton>
                )}
              </QueueRow>
            ))}

            {waiting.map((item, index) => (
              <QueueRow
                key={item.id}
                item={item}
                detail={whyWaiting(item, queue)}
                icon={
                  item.state === "needs_approval" ? (
                    <StateIcon label="Needs approval" tone="warn">
                      <LockSimple size={16} />
                    </StateIcon>
                  ) : (
                    <StateIcon label="Waiting">
                      <Circle size={16} />
                    </StateIcon>
                  )
                }
              >
                {item.state === "waiting" &&
                  !item.alongside &&
                  item.request === null &&
                  !paused &&
                  !(queue.switches.agentPaused && item.askedBy === "agent") &&
                  queue.hold === null &&
                  running.length > 0 && (
                    <IconButton
                      label="Run alongside: start it now, within the same speed limit"
                      onClick={() => act(api.runQueueItemAlongside(item.id))}
                    >
                      <ArrowsSplit size={15} />
                    </IconButton>
                  )}
                {index > 0 && (
                  <IconButton label="Move up" onClick={() => act(api.moveQueueItemUp(item.id))}>
                    <ArrowUp size={15} />
                  </IconButton>
                )}
                <IconButton
                  label="Take out of the queue"
                  onClick={() => act(api.stopQueueItem(item.id))}
                >
                  <X size={15} />
                </IconButton>
              </QueueRow>
            ))}

            {queue.open.length === 0 && (
              <div className="queue-empty">Nothing is running or waiting.</div>
            )}

            {queue.past.length > 0 && <div className="queue-label">Before</div>}
            {queue.past.slice(0, 5).map((item) => {
              const ending = endingOf(item);
              return (
                <QueueRow
                  key={item.id}
                  item={item}
                  detail={item.result?.summary ?? item.note ?? ending.label}
                  icon={
                    <StateIcon label={ending.label} tone={ending.tone}>
                      {ending.icon}
                    </StateIcon>
                  }
                >
                  {item.startedAt && (
                    <IconButton
                      label="Show requests"
                      onClick={() => {
                        close();
                        onShowRequests(item);
                      }}
                    >
                      <ArrowsLeftRight size={15} />
                    </IconButton>
                  )}
                  {item.result && item.request === null && (
                    <IconButton
                      label="Show its output"
                      onClick={() => {
                        close();
                        onShowOutput(item.id);
                      }}
                    >
                      <TerminalWindow size={15} />
                    </IconButton>
                  )}
                </QueueRow>
              );
            })}
          </div>

          <div className="queue-foot">
            Everything together stays within your speed limit. What you send yourself goes first.
          </div>
        </div>
      )}
    </span>
  );
}

/** Why a run was put on hold, and what the user can do about it. */
function HeldByTarget({
  item,
  onAct,
  onAskInChat,
}: {
  item: QueueItem;
  onAct: (action: Promise<void>) => void;
  onAskInChat: () => void;
}) {
  const [dontHoldAgain, setDontHoldAgain] = useState(false);
  return (
    <div className="queue-held">
      <div>{item.note ?? "The target stopped answering."}</div>
      <div className="btn-group">
        <button
          type="button"
          className="pbtn pbtn-primary"
          onClick={() => onAct(api.resumeHeldByTarget(item.id, dontHoldAgain))}
        >
          <Play size={13} />
          Resume
        </button>
        <label className="queue-check">
          <input
            type="checkbox"
            checked={dontHoldAgain}
            onChange={(e) => setDontHoldAgain(e.target.checked)}
          />
          and don’t hold this run again
        </label>
      </div>
      <div className="btn-group">
        <button
          type="button"
          className="pbtn"
          onClick={() => onAct(api.stopQueueItem(item.id))}
        >
          <Stop size={13} />
          Stop
        </button>
        <button
          type="button"
          className="pbtn"
          data-tip="Prepares a message. You send it yourself."
          onClick={onAskInChat}
        >
          <ChatCircle size={13} />
          Ask in Chat
        </button>
      </div>
    </div>
  );
}

function QueueRow({
  item,
  detail,
  icon,
  below,
  children,
}: {
  item: QueueItem;
  detail: string;
  icon: React.ReactNode;
  below?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <>
      <div className="queue-row">
        {icon}
        <div className="drow-main">
          <div className="queue-title" data-tip={item.command || undefined}>
            {item.title}
          </div>
          <div className="queue-detail">
            {item.askedBy === "agent" ? "Agent" : "You"} · {detail}
          </div>
        </div>
        <div className="row-acts">{children}</div>
      </div>
      {below}
    </>
  );
}
