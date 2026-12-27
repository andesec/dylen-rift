import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ArrowClockwise, GitFork, Plus, Trash, X } from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { api, toUserError } from "../../lib/api";
import type { AiConnection, ChatTurn, Engagement } from "../../lib/types";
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
import { ChatTurnView, PhaseLine } from "./ChatTurns";
import { Composer } from "./Composer";
import { pickOf, type OfferedModel } from "./ModelMenu";

interface ChatViewProps {
  engagement: Engagement;
  containerRunning: boolean;
  onOpenActivity: () => void;
  onOpenConnections: () => void;
  onOpenScope: () => void;
}

/** Close enough to the end to keep following it. */
const FOLLOW_WITHIN = 60;

export function ChatView({
  engagement,
  containerRunning,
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
  }, [turns, phase, running]);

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
  const canRetry =
    !running &&
    last !== undefined &&
    (last.role !== "assistant" || last.status !== "complete") &&
    current !== null;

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
              <p>Ask about {engagement.name}. For example:</p>
              <ul>
                <li>What have we found so far?</li>
                <li>Which endpoint should I test first, and why?</li>
                <li>What does the last scan result mean?</li>
              </ul>
              <p>
                The model can read what Rift has saved for this engagement. It can’t run tools or
                contact the target.
              </p>
            </div>
          )}
          {turns?.map((turn) => (
            <ChatTurnView
              key={turn.id}
              turn={turn}
              onFork={running ? null : handleFork}
            />
          ))}
          {running && !writing && <PhaseLine phase={phase} />}
          {canRetry && threadId && current && (
            <div>
              <button
                type="button"
                className="pbtn"
                onClick={() => void retryAnswer(threadId, pickOf(current, wanted.level))}
              >
                <ArrowClockwise size={14} />
                Try again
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
        onConnectionsChanged={setConnections}
        onOpenActivity={onOpenActivity}
        onOpenConnections={onOpenConnections}
        onOpenScope={onOpenScope}
      />
    </div>
  );
}
