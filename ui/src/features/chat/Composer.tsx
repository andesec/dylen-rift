import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  ArrowsLeftRight,
  ArrowUp,
  At,
  Cube,
  File as FileIcon,
  ListChecks,
  Paperclip,
  Stop,
  TerminalWindow,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { modelName } from "../../lib/aiFormat";
import { api, toUserError } from "../../lib/api";
import type { AiConnection, Engagement, QueueItem, ThinkingLevel } from "../../lib/types";
import {
  attachMention,
  draftOf,
  pickModel,
  placeOf,
  removeWaiting,
  sendDraft,
  sendNext,
  setDraft,
  setError,
  stopAnswer,
  threadState,
  useChat,
  type DraftMention,
} from "./chatStore";
import { ModelMenu, pickOf, ThinkingMenu, type OfferedModel } from "./ModelMenu";

/** Longer pasted text is attached as a file, so it can be read in parts. */
const LONG_PASTE = 20_000;
const MENTIONS_SHOWN = 8;

interface ComposerProps {
  engagement: Engagement;
  threadId: string | null;
  offered: OfferedModel[];
  current: OfferedModel | null;
  /** The thinking level chosen in this chat, if any. */
  wantedLevel: ThinkingLevel | null;
  containerRunning: boolean;
  /** What this chat is running now. */
  runningItem: QueueItem | null;
  onConnectionsChanged: (next: AiConnection[]) => void;
  onOpenActivity: () => void;
  onOpenConnections: () => void;
  onOpenScope: () => void;
}

/** The word being typed after an @, up to the cursor, and where it starts. */
function mentionQuery(text: string, cursor: number): { from: number; query: string } | null {
  const match = /(?:^|\s)@([^\s@]*)$/.exec(text.slice(0, cursor));
  if (!match) return null;
  return { from: cursor - match[1].length - 1, query: match[1].toLowerCase() };
}

async function loadMentions(engagementId: string): Promise<DraftMention[]> {
  const [commands, assets] = await Promise.all([
    api.listTerminalBlocks(engagementId, null, 100),
    api.listAssets(engagementId, null),
  ]);
  return [
    { label: "Plan", mention: { kind: "plan" } },
    ...commands.map(
      (c): DraftMention => ({ label: c.command, mention: { kind: "command", id: c.id } }),
    ),
    ...assets.map(
      (a): DraftMention => ({
        label: a.name,
        mention:
          a.kind === "uploaded_file"
            ? { kind: "file", name: a.name }
            : { kind: "asset", name: a.name },
      }),
    ),
  ];
}

function MentionIcon({ kind }: { kind: DraftMention["mention"]["kind"] }) {
  if (kind === "plan") return <ListChecks size={14} />;
  if (kind === "command") return <TerminalWindow size={14} />;
  if (kind === "file") return <FileIcon size={14} />;
  if (kind === "request") return <ArrowsLeftRight size={14} />;
  return <Cube size={14} />;
}

export function Composer({
  engagement,
  threadId,
  offered,
  current,
  wantedLevel,
  containerRunning,
  runningItem,
  onConnectionsChanged,
  onOpenActivity,
  onOpenConnections,
  onOpenScope,
}: ComposerProps) {
  const chat = useChat();
  const place = placeOf(engagement.id, threadId);
  const draft = draftOf(chat, place);
  const thread = threadState(chat, threadId);
  const error = chat.errors[place] ?? null;
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);
  const [cursor, setCursor] = useState(0);
  const [mentions, setMentions] = useState<DraftMention[] | null>(null);
  const [active, setActive] = useState(0);
  const [dismissedAt, setDismissedAt] = useState<number | null>(null);
  const [attaching, setAttaching] = useState(false);
  const [unlocking, setUnlocking] = useState(false);

  const localAiOnly = engagement.scope.localAiOnly;
  const blockedByRule = localAiOnly && current?.model.runsOn === "cloud";
  const empty = draft.text.trim() === "" && draft.mentions.length === 0;
  const canSend = !empty && current !== null && !blockedByRule && !chat.sending[place];

  useEffect(() => inputRef.current?.focus(), [place]);

  useLayoutEffect(() => {
    const input = inputRef.current;
    if (!input) return;
    input.style.height = "auto";
    input.style.height = `${input.scrollHeight}px`;
  }, [draft.text, place]);

  const typed = mentionQuery(draft.text, cursor);
  const menuOpen = typed !== null && typed.from !== dismissedAt;

  useEffect(() => {
    if (!menuOpen) return;
    loadMentions(engagement.id)
      .then(setMentions)
      .catch((err) => console.error("[Dylen Rift] mentions", err));
  }, [menuOpen, engagement.id]);
  useEffect(() => setActive(0), [typed?.query]);
  // Escape closes the list for this @ only.
  useEffect(() => {
    if (typed === null) setDismissedAt(null);
  }, [typed === null]);

  const options = menuOpen
    ? (mentions ?? [])
        .filter((m) => m.label.toLowerCase().includes(typed.query))
        .slice(0, MENTIONS_SHOWN)
    : [];

  const addMention = (option: DraftMention) => {
    attachMention(place, option);
    if (typed) {
      setDraft(place, { text: draft.text.slice(0, typed.from) + draft.text.slice(cursor) });
      setCursor(typed.from);
    }
    inputRef.current?.focus();
  };

  const startMention = () => {
    const before = draft.text.slice(0, cursor);
    const at = before === "" || /\s$/.test(before) ? "@" : " @";
    setDraft(place, { text: before + at + draft.text.slice(cursor) });
    const next = cursor + at.length;
    setDismissedAt(null);
    setCursor(next);
    requestAnimationFrame(() => {
      inputRef.current?.focus();
      inputRef.current?.setSelectionRange(next, next);
    });
  };

  const attach = async (file: globalThis.File) => {
    setAttaching(true);
    setError(place, null);
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      let binary = "";
      for (let i = 0; i < bytes.length; i += 0x8000) {
        binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
      }
      const { asset } = await api.uploadWorkspaceFile({
        engagementId: engagement.id,
        filename: file.name,
        contentB64: btoa(binary),
      });
      attachMention(place, { label: asset.name, mention: { kind: "file", name: asset.name } });
    } catch (err) {
      setError(place, { kind: "other", message: toUserError(err, "Could not attach that file.") });
    } finally {
      setAttaching(false);
    }
  };

  const submit = () => {
    if (canSend && current) sendDraft(engagement.id, threadId, pickOf(current, wantedLevel));
  };

  const level = current ? pickOf(current, wantedLevel).level : null;

  const handleLevel = (option: OfferedModel, next: ThinkingLevel) => {
    pickModel(place, pickOf(option, next));
    // Remembered for the model, so its next chat starts here too.
    const { connection, model } = option;
    api
      .setOwnModelFacts(connection.id, model.reported.id, { ...model.own, level: next })
      .then(onConnectionsChanged)
      .catch((err) => console.error("[Dylen Rift] remember thinking level", err));
  };

  const handleKey = (e: React.KeyboardEvent) => {
    if (e.nativeEvent.isComposing) return;
    if (options.length > 0) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const step = e.key === "ArrowDown" ? 1 : options.length - 1;
        setActive((i) => (i + step) % options.length);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        addMention(options[Math.min(active, options.length - 1)]);
        return;
      }
      if (e.key === "Escape" && typed) {
        e.preventDefault();
        setDismissedAt(typed.from);
        return;
      }
    }
    if (e.key === "Enter" && !e.shiftKey && !e.metaKey && !e.ctrlKey) {
      e.preventDefault();
      submit();
    }
  };

  const handleUnlock = async () => {
    setUnlocking(true);
    try {
      await api.unlockSavedLogins(engagement.id);
      setError(place, null);
    } catch (err) {
      setError(place, {
        kind: "logins_locked",
        message: toUserError(err, "Your saved logins are still locked."),
      });
    } finally {
      setUnlocking(false);
    }
  };

  return (
    <div className="composer-dock">
      {blockedByRule ? (
        <div className="comp-note" role="status">
          <span>Local AI only is on. Choose a model on your own device to go on.</span>
          <button type="button" className="link-btn" onClick={onOpenScope}>
            Scope &amp; rules
          </button>
        </div>
      ) : (
        error && (
          <div className="comp-note warn" role="alert">
            <span>{error.message}</span>
            {error.kind === "logins_locked" && (
              <button
                type="button"
                className="pbtn"
                disabled={unlocking}
                onClick={() => void handleUnlock()}
              >
                {unlocking ? "Unlocking…" : "Unlock logins"}
              </button>
            )}
            {error.kind === "no_model" && (
              <button type="button" className="link-btn" onClick={onOpenConnections}>
                AI connections
              </button>
            )}
            <IconButton label="Dismiss" onClick={() => setError(place, null)}>
              <X size={14} />
            </IconButton>
          </div>
        )
      )}

      {!current && !error && (
        <div className="comp-note" role="status">
          <span>
            {offered.length > 0
              ? threadId
                ? "The model of this chat is no longer offered. Choose another one to go on."
                : "Choose a model to start this chat."
              : "No model is offered right now. Choose one in your AI connections to go on."}
          </span>
          <button type="button" className="link-btn" onClick={onOpenConnections}>
            AI connections
          </button>
        </div>
      )}

      {current && (
        <SizeQuestion
          key={`${current.connection.id} ${current.model.reported.id}`}
          option={current}
          onSaved={onConnectionsChanged}
        />
      )}

      {threadId && thread.queue.length > 0 && (
        <div className="next-msgs">
          {thread.queue.map((message, index) => (
            <div key={message.id} className="next-msg">
              <span>{message.text || message.mentions.map((m) => m.label).join(", ")}</span>
              {index === 0 && thread.running && runningItem && (
                <button
                  type="button"
                  className="link-btn"
                  data-tip={`Stops ${runningItem.title}`}
                  onClick={() => void api.stopQueueItem(runningItem.id)}
                >
                  Stop the scan and send now
                </button>
              )}
              {index === 0 && !thread.running && (
                <button
                  type="button"
                  className="link-btn"
                  onClick={() => sendNext(engagement.id, threadId, true)}
                >
                  Send now
                </button>
              )}
              <IconButton
                label="Remove this waiting message"
                onClick={() => removeWaiting(threadId, message.id)}
              >
                <X size={13} />
              </IconButton>
            </div>
          ))}
        </div>
      )}

      <div className="composer">
        {options.length > 0 && (
          <div className="mention-menu" role="listbox" aria-label="Attach from this engagement">
            {options.map((option, index) => (
              <button
                key={JSON.stringify(option.mention)}
                type="button"
                role="option"
                aria-selected={index === active}
                className={`menu-item ${index === active ? "active" : ""}`}
                onMouseDown={(e) => e.preventDefault()}
                onMouseEnter={() => setActive(index)}
                onClick={() => addMention(option)}
              >
                <MentionIcon kind={option.mention.kind} />
                <span className="ctx-text">{option.label}</span>
              </button>
            ))}
          </div>
        )}
        {draft.mentions.length > 0 && (
          <div className="ctx-chips">
            {draft.mentions.map((m, index) => (
              <span key={JSON.stringify(m.mention)} className="ctx-chip">
                <MentionIcon kind={m.mention.kind} />
                <span className="ctx-text">{m.label}</span>
                <button
                  type="button"
                  aria-label={`Remove ${m.label}`}
                  onClick={() =>
                    setDraft(place, { mentions: draft.mentions.filter((_, i) => i !== index) })
                  }
                >
                  <X size={12} />
                </button>
              </span>
            ))}
          </div>
        )}
        <textarea
          ref={inputRef}
          className="comp-textarea"
          rows={1}
          aria-label="Message"
          placeholder={
            thread.running
              ? "Write the next message. It is read after the current step."
              : "Ask, or say what to test. Type @ to attach something"
          }
          value={draft.text}
          onChange={(e) => {
            setDraft(place, { text: e.target.value });
            setCursor(e.target.selectionStart);
          }}
          onSelect={(e) => setCursor(e.currentTarget.selectionStart)}
          onKeyDown={handleKey}
          onPaste={(e) => {
            const text = e.clipboardData.getData("text/plain");
            if (text.length < LONG_PASTE || !containerRunning) return;
            e.preventDefault();
            const time = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
            void attach(new File([text], `pasted-${time}.txt`, { type: "text/plain" }));
          }}
        />
        <div className="comp-row">
          <div className="comp-side">
            <input
              ref={fileRef}
              type="file"
              className="hidden-file-input"
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void attach(file);
              }}
            />
            <IconButton
              label={
                attaching
                  ? "Attaching…"
                  : containerRunning
                    ? "Attach a file"
                    : "Start the container to attach a file"
              }
              disabled={!containerRunning || attaching}
              onClick={() => fileRef.current?.click()}
            >
              <Paperclip size={16} />
            </IconButton>
            <IconButton label="Attach something from this engagement (@)" onClick={startMention}>
              <At size={16} />
            </IconButton>
          </div>
          <div className="comp-side">
            <ModelMenu
              engagementId={engagement.id}
              offered={offered}
              current={current}
              localAiOnly={localAiOnly}
              onPick={(pick) => pickModel(place, pick)}
              onOpenActivity={onOpenActivity}
              onOpenConnections={onOpenConnections}
            />
            {current && level && current.model.levels.length > 1 && (
              <ThinkingMenu
                model={current.model}
                level={level}
                onPick={(next) => handleLevel(current, next)}
              />
            )}
            {threadId && thread.running && (
              <IconButton
                label="Stop, also what it is running"
                onClick={() => void stopAnswer(threadId)}>
                <Stop size={15} weight="fill" />
              </IconButton>
            )}
            {(!thread.running || !empty) && (
              <IconButton
                label={thread.running ? "Send. It is read after the current step" : "Send"}
                className="send-btn"
                disabled={!canSend}
                onClick={submit}
              >
                <ArrowUp size={15} weight="bold" />
              </IconButton>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

/** Models the user was asked about and put off, until Rift is closed. */
const putOff = new Set<string>();

/** Asks once how much a model can read, when its server doesn't say. */
function SizeQuestion({
  option: { connection, model },
  onSaved,
}: {
  option: OfferedModel;
  onSaved: (next: AiConnection[]) => void;
}) {
  const id = `${connection.id} ${model.reported.id}`;
  const [later, setLater] = useState(() => putOff.has(id));
  const [size, setSize] = useState("");
  const [error, setSizeError] = useState<string | null>(null);
  if (later || model.reported.context !== null || model.own.context !== null) return null;

  const tokens = Number(size);
  const valid = Number.isInteger(tokens) && tokens > 0;
  return (
    <form
      className="comp-note"
      onSubmit={(e) => {
        e.preventDefault();
        if (!valid) return;
        api
          .setOwnModelFacts(connection.id, model.reported.id, { ...model.own, context: tokens })
          .then(onSaved)
          .catch((err) => setSizeError(toUserError(err, "Could not save that.")));
      }}
    >
      <span>
        {error ??
          `${connection.name} doesn't say how much ${modelName(model)} can read. With its size in tokens, Rift can shorten long chats in time.`}
      </span>
      <input
        type="text"
        inputMode="numeric"
        className="field-in field-sm"
        aria-label="Size in tokens"
        placeholder="Tokens"
        value={size}
        onChange={(e) => setSize(e.target.value.replace(/\D/g, ""))}
      />
      <button type="submit" className="pbtn" disabled={!valid}>
        Save
      </button>
      <button
        type="button"
        className="link-btn"
        onClick={() => {
          putOff.add(id);
          setLater(true);
        }}
      >
        Later
      </button>
    </form>
  );
}
