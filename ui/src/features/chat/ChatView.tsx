import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ArrowClockwise, GitFork, Play, Plus, Trash, X } from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { api, toUserError } from "../../lib/api";
import type { AiConnection, ChatTurn, Engagement, QueueView } from "../../lib/types";
import {
  deleteThread,
  forkThread,
  loadThreads,
  openThread,
  placeOf,
  retryAnswer,
  threadState,
  useChat,
} from "./chatStore";
import { ChatTurnView, OpenRuns, PhaseLine } from "./ChatTurns";
import { Composer } from "./Composer";
import { pickOf, type OfferedModel } from "./ModelMenu";

interface ChatViewProps {
  engagement: Engagement;
  containerRunning: boolean;
  queue: QueueView | null;
  startingContainer: boolean;
  onStartContainer: () => void;
  onShowOutput: (itemId: string) => void;
  onShowRequests: (itemId: string, title: string) => void;
  onOpenRequest: (id: number) => void;
  onOpenActivity: () => void;
  onOpenConnections: () => void;
  onOpenScope: () => void;
}

/** Close enough to the end to keep following it. */
const FOLLOW_WITHIN = 60;

export function ChatView({
  engagement,
  containerRunning,
  queue,
  startingContainer,
  onStartContainer,
  onShowOutput,
  onShowRequests,
  onOpenRequest,
  onOpenActivity,
  onOpenConnections,
  onOpenScope,
}: ChatViewProps) {
  const chat = useChat();
  const [connections, setConnections] = useState<AiConnection[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const streamRef = useRef<HTMLDivElement | null>(null);
  const following = useRef(true);

  useEffect(() => {
    void loadThreads(engagement.id);
    api
      .listAiConnections()
      .then(setConnections)
      .catch((err) => setLoadError(toUserError(err, "Could not load your AI connections.")));
  }, [engagement.id]);

  const threads = chat.lists[engagement.id] ?? null;
  const threadId = chat.open[engagement.id] ?? null;
  const thread = threads?.find((t) => t.id === threadId) ?? null;
  const { turns, running, phase } = threadState(chat, threadId);
  const place = placeOf(engagement.id, threadId);

  const offered = useMemo<OfferedModel[]>(
    () =>
      (connections ?? []).flatMap((connection) =>
        connection.models
          .filter((m) => m.chosen && m.available && m.usable)
          .map((model) => ({ connection, model })),
      ),
    [connections],
  );
  const pick = chat.picks[place];
  const wanted = pick ?? {
    connectionId: thread?.connectionId ?? null,
    modelId: thread?.modelId ?? null,
    level: thread?.level ?? null,
  };
  const current =
    offered.find(
      (o) => o.connection.id === wanted.connectionId && o.model.reported.id === wanted.modelId,
    ) ??
    // An existing chat never moves to another model by itself.
    (thread ? null : (offered.find((o) => o.model.isDefault) ?? null));

  useEffect(() => {
    following.current = true;
    setConfirmingDelete(false);
  }, [threadId]);

  useLayoutEffect(() => {
    const stream = streamRef.current;
    if (stream && following.current) stream.scrollTop = stream.scrollHeight;
  }, [turns, phase, running, queue]);

  // The composer grows and shrinks, and answers render a moment after their text arrives.
  useEffect(() => {
    const stream = streamRef.current;
    const inner = stream?.firstElementChild;
    if (!stream || !inner) return;
    const observer = new ResizeObserver(() => {
      if (following.current) stream.scrollTop = stream.scrollHeight;
    });
    observer.observe(stream);
    observer.observe(inner);
    return () => observer.disconnect();
  }, [connections === null, offered.length === 0]);

  const last: ChatTurn | undefined = turns?.[turns.length - 1];
  const writing = last?.status === "streaming" && last.content !== "";
  // An answer that asked for something to be done, with nothing after it, was interrupted.
  const interrupted = last?.role === "assistant" && last.status === "complete" && last.hasCalls;
  const canRetry =
    !running &&
    last !== undefined &&
    (last.role !== "assistant" || last.status !== "complete" || interrupted) &&
    current !== null;
  // What went wrong is tried again. Everything else simply goes on from where it is.
  const failed =
    last?.role === "user" ||
    last?.status === "failed" ||
    last?.status === "refused" ||
    last?.status === "cut_off" ||
    (last?.status === "stopped" && last.content !== "");
  const openRuns = queue?.open.some((item) => item.threadId === threadId) ?? false;
  const [runError, setRunError] = useState<string | null>(null);
  const showOutput = useRef(onShowOutput);
  showOutput.current = onShowOutput;
  // Stays the same between renders, so finished turns aren't drawn again.
  const handleShowOutput = useCallback((itemId: string) => showOutput.current(itemId), []);
  const showRequests = useRef(onShowRequests);
  showRequests.current = onShowRequests;
  const handleShowRequests = useCallback(
    (itemId: string, title: string) => showRequests.current(itemId, title),
    [],
  );
  const openRequest = useRef(onOpenRequest);
  openRequest.current = onOpenRequest;
  const handleOpenRequest = useCallback((id: number) => openRequest.current(id), []);
  const handleStopRun = (itemId: string) => {
    setRunError(null);
    api
      .stopQueueItem(itemId)
      .catch((err) => setRunError(toUserError(err, "Could not stop that run.")));
  };

  const handleFork = useCallback(
    (turnId: string) => {
      if (threadId) void forkThread(engagement.id, threadId, turnId);
    },
    [engagement.id, threadId],
  );

  if (loadError) {
    return (
      <div className="sheet">
        <div className="sheet-inner">
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{loadError}</div>
          </div>
        </div>
      </div>
    );
  }
  if (connections === null) return null;

  if (offered.length === 0 && !threads?.length) {
    const connected = connections.length > 0;
    return (
      <div className="chat-empty">
        <h1 className="sheet-title">
          {connected ? "Choose a model to start" : "Connect a model to start"}
        </h1>
        <p className="sheet-sub">
          {connected
            ? "Tick at least one model in your AI connections to chat about this engagement."
            : "Chat answers questions about this engagement, such as what a scan result means or what to test next. Use Orbit on your Mac, OpenRouter, another provider, or a model on your own computer."}
        </p>
        <button type="button" className="pbtn pbtn-primary" onClick={onOpenConnections}>
          {connected ? "Choose models" : "Add connection"}
        </button>
      </div>
    );
  }

  return (
    <div className="chat">
      <div className="chat-head">
        <select
          className="field-select thread-sel"
          aria-label="Chat"
          value={threadId ?? ""}
          onChange={(e) => openThread(engagement.id, e.target.value || null)}
        >
          {threadId === null && <option value="">New chat</option>}
          {threads?.map((t) => (
            <option key={t.id} value={t.id}>
              {t.title}
            </option>
          ))}
        </select>
        {confirmingDelete && threadId ? (
          <div className="row-acts confirm">
            <button
              type="button"
              className="pbtn pbtn-danger"
              onClick={() => void deleteThread(engagement.id, threadId)}
            >
              <Trash size={14} />
              Delete this chat
            </button>
            <IconButton label="Keep it" autoFocus onClick={() => setConfirmingDelete(false)}>
              <X size={15} />
            </IconButton>
          </div>
        ) : (
          <div className="row-acts">
            {threadId && (
              <>
                <IconButton
                  label="New chat"
                  onClick={() => openThread(engagement.id, null)}
                >
                  <Plus size={16} />
                </IconButton>
                <IconButton
                  label="Fork this chat to try something else"
                  disabled={running || !last}
                  onClick={() => last && handleFork(last.id)}
                >
                  <GitFork size={16} />
                </IconButton>
                <IconButton label="Delete this chat" onClick={() => setConfirmingDelete(true)}>
                  <Trash size={16} />
                </IconButton>
              </>
            )}
          </div>
        )}
      </div>

      <div
        ref={streamRef}
        className="stream"
        onScroll={(e) => {
          const el = e.currentTarget;
          following.current =
            el.scrollHeight - el.scrollTop - el.clientHeight < FOLLOW_WITHIN;
        }}
      >
        <div className="stream-inner">
          {threadId === null && (
            <div className="chat-hello">
              <p>Ask about {engagement.name}, or say what should be tested. For example:</p>
              <ul>
                <li>Find out what is running here.</li>
                <li>Look for pages nothing links to, and tell me which are worth a closer look.</li>
                <li>What does the last scan result mean?</li>
              </ul>
              <p>
                The agent runs tools and sends requests inside your scope, where you can watch. It
                asks before active scans, before other commands, before anything that changes data,
                and before using a login.
              </p>
            </div>
          )}
          {turns?.map((turn) => (
            <ChatTurnView
              key={turn.id}
              turn={turn}
              onFork={running ? null : handleFork}
              onShowOutput={handleShowOutput}
              onShowRequests={handleShowRequests}
              onOpenRequest={handleOpenRequest}
            />
          ))}
          {queue && threadId && (
            <OpenRuns
              queue={queue}
              threadId={threadId}
              startingContainer={startingContainer}
              onStartContainer={onStartContainer}
              onStop={handleStopRun}
              onShowRequests={handleShowRequests}
            />
          )}
          {runError && (
            <div className="turn-notice warn" role="alert">
              {runError}
            </div>
          )}
          {interrupted && !running && (
            <div className="turn-notice warn">
              This was interrupted. Continue picks up where it stopped, without running anything
              twice.
            </div>
          )}
          {running && !writing && (!openRuns || phase.kind === "paused") && (
            <PhaseLine phase={phase} />
          )}
          {canRetry && threadId && current && (
            <div>
              <button
                type="button"
                className="pbtn"
                onClick={() => void retryAnswer(threadId, pickOf(current, wanted.level))}
              >
                {failed ? <ArrowClockwise size={14} /> : <Play size={14} />}
                {failed ? "Try again" : "Continue"}
              </button>
            </div>
          )}
        </div>
      </div>

      <Composer
        engagement={engagement}
        threadId={threadId}
        offered={offered}
        current={current}
        wantedLevel={wanted.level}
        containerRunning={containerRunning}
        runningItem={
          queue?.open.find((item) => item.threadId === threadId && item.state === "running") ?? null
        }
        onConnectionsChanged={setConnections}
        onOpenActivity={onOpenActivity}
        onOpenConnections={onOpenConnections}
        onOpenScope={onOpenScope}
      />
    </div>
  );
}
