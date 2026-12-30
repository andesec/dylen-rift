import { useSyncExternalStore } from "react";
import { listen } from "@tauri-apps/api/event";
import { api, toUserError } from "../../lib/api";
import type {
  ChatError,
  ChatEvent,
  ChatThread,
  ChatTurn,
  Mention,
  ThinkingLevel,
} from "../../lib/types";

/**
 * Everything about chats that has to outlive the Chat screen: drafts, messages waiting to be sent,
 * and answers that go on arriving while another screen, thread or engagement is open.
 */

export interface DraftMention {
  label: string;
  mention: Mention;
}

export interface Draft {
  text: string;
  mentions: DraftMention[];
}

export interface ModelPick {
  connectionId: string;
  modelId: string;
  /** `null` when the model gives no choice. */
  level: ThinkingLevel | null;
}

interface WaitingMessage extends Draft {
  id: string;
  model: ModelPick;
}

/** What a running answer is doing while it isn't writing. */
export type Phase =
  | { kind: "thinking" }
  | { kind: "waiting"; until: number; reason: string }
  | { kind: "shortening" }
  | { kind: "paused" };

export interface ThreadState {
  /** `null` until loaded. */
  turns: ChatTurn[] | null;
  running: boolean;
  phase: Phase;
  /** Read by the running answer between two steps, or sent one by one when it is finished. */
  queue: WaitingMessage[];
  /** The model of the running answer. */
  model: ModelPick | null;
}

interface ChatState {
  threads: Record<string, ThreadState>;
  /** Per engagement. */
  lists: Record<string, ChatThread[]>;
  open: Record<string, string | null>;
  /** Per place to write: a thread, or a new chat in an engagement. */
  drafts: Record<string, Draft>;
  picks: Record<string, ModelPick>;
  errors: Record<string, ChatError | null>;
  sending: Record<string, boolean>;
}

const EMPTY_DRAFT: Draft = { text: "", mentions: [] };
const THINKING: Phase = { kind: "thinking" };
const NEW_THREAD: ThreadState = { turns: null, running: false, phase: THINKING, queue: [], model: null };

let state: ChatState = {
  threads: {},
  lists: {},
  open: {},
  drafts: {},
  picks: {},
  errors: {},
  sending: {},
};
const listeners = new Set<() => void>();

function set(patch: Partial<ChatState>): void {
  state = { ...state, ...patch };
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useChat(): ChatState {
  return useSyncExternalStore(subscribe, () => state);
}

/** Whether any chat of this engagement is being answered. Changes far less often than the chats. */
export function useAgentWorks(engagementId: string | null): boolean {
  return useSyncExternalStore(
    subscribe,
    () =>
      engagementId !== null &&
      (state.lists[engagementId] ?? []).some((thread) => state.threads[thread.id]?.running),
  );
}

/** Where a draft belongs. */
export function placeOf(engagementId: string, threadId: string | null): string {
  return threadId ?? `new:${engagementId}`;
}

export function threadState(chat: ChatState, threadId: string | null): ThreadState {
  return (threadId && chat.threads[threadId]) || NEW_THREAD;
}

export function draftOf(chat: ChatState, place: string): Draft {
  return chat.drafts[place] ?? EMPTY_DRAFT;
}

function patchThread(threadId: string, patch: Partial<ThreadState>): void {
  const known = state.threads[threadId] ?? NEW_THREAD;
  set({ threads: { ...state.threads, [threadId]: { ...known, ...patch } } });
}

function without<T>(record: Record<string, T>, key: string): Record<string, T> {
  const next = { ...record };
  delete next[key];
  return next;
}

/* --- Events --- */

/** Text of answers still arriving, by turn. Complete, because this listens from the app's start. */
const arriving = new Map<string, string>();
/** Threads being loaded, with the events that came in meanwhile. */
const loading = new Map<string, ChatEvent[]>();

function withTurn(turns: ChatTurn[], turn: ChatTurn): ChatTurn[] {
  const others = turns.filter((t) => t.id !== turn.id);
  if (turn.status === "replaced") return others;
  return [...others, turn].sort((a, b) => a.seq - b.seq);
}

function apply(event: ChatEvent): void {
  const thread = state.threads[event.threadId] ?? NEW_THREAD;
  switch (event.type) {
    case "turn":
      if (event.turn.status !== "streaming") arriving.delete(event.turn.id);
      patchThread(event.threadId, {
        running: true,
        phase: THINKING,
        turns: thread.turns && withTurn(thread.turns, event.turn),
        // The running answer has read it.
        queue: thread.queue.filter((message) => message.id !== event.turn.id),
      });
      return;
    case "text":
      if (!thread.turns) return;
      patchThread(event.threadId, {
        turns: thread.turns.map((t) =>
          t.id === event.turnId ? { ...t, content: arriving.get(t.id) ?? t.content } : t,
        ),
      });
      return;
    case "thinking":
      if (thread.phase.kind !== "thinking") patchThread(event.threadId, { phase: THINKING });
      return;
    case "waiting":
      patchThread(event.threadId, {
        phase: {
          kind: "waiting",
          until: Date.now() + event.seconds * 1000,
          reason: event.reason,
        },
      });
      return;
    case "shortening":
      patchThread(event.threadId, { running: true, phase: { kind: "shortening" } });
      return;
    case "paused":
      patchThread(event.threadId, {
        running: true,
        phase: event.paused ? { kind: "paused" } : THINKING,
      });
      return;
    case "ended":
      patchThread(event.threadId, { running: false, phase: THINKING });
      void loadThreads(event.engagementId);
      sendNext(event.engagementId, event.threadId);
  }
}

/** Starts listening. Called once, before anything can be sent. */
export function startChatEvents(): Promise<() => void> {
  return listen<ChatEvent>("chat-event", ({ payload }) => {
    if (payload.type === "text") {
      arriving.set(payload.turnId, (arriving.get(payload.turnId) ?? "") + payload.text);
    }
    loading.get(payload.threadId)?.push(payload);
    apply(payload);
  });
}

/* --- Actions --- */

function toChatError(err: unknown, fallback: string): ChatError {
  const message = toUserError(err, fallback);
  const kind =
    err && typeof err === "object" && "kind" in err
      ? (err as { kind: ChatError["kind"] }).kind
      : "other";
  return { kind, message };
}

export function setError(place: string, error: ChatError | null): void {
  set({ errors: { ...state.errors, [place]: error } });
}

export async function loadThreads(engagementId: string): Promise<void> {
  try {
    const list = await api.listChatThreads(engagementId);
    set({ lists: { ...state.lists, [engagementId]: list } });
    for (const thread of list) {
      if (thread.running && !state.threads[thread.id]) patchThread(thread.id, { running: true });
    }
    if (state.open[engagementId] === undefined) {
      openThread(engagementId, list[0]?.id ?? null);
    }
  } catch (err) {
    setError(
      placeOf(engagementId, state.open[engagementId] ?? null),
      toChatError(err, "Could not load the chats of this engagement."),
    );
  }
}

export function openThread(engagementId: string, threadId: string | null): void {
  set({ open: { ...state.open, [engagementId]: threadId } });
  if (threadId && !state.threads[threadId]?.turns) void loadTurns(threadId);
}

async function loadTurns(threadId: string): Promise<void> {
  if (loading.has(threadId)) return;
  loading.set(threadId, []);
  try {
    const turns = await api.getChatTurns(threadId);
    const missed = loading.get(threadId) ?? [];
    patchThread(threadId, {
      turns: turns.map((t) => ({ ...t, content: arriving.get(t.id) ?? t.content })),
    });
    // The list may be older than what arrived while it was on its way.
    for (const event of missed) if (event.type === "turn") apply(event);
    const last = missed[missed.length - 1];
    if (last?.type === "ended") patchThread(threadId, { running: false });
  } catch (err) {
    setError(threadId, toChatError(err, "Could not load this chat."));
  } finally {
    loading.delete(threadId);
  }
}

export function setDraft(place: string, patch: Partial<Draft>): void {
  set({ drafts: { ...state.drafts, [place]: { ...draftOf(state, place), ...patch } } });
}

/** Writes a message into the message box of the open chat, after what is there. Doesn't send it. */
export async function prepareMessage(engagementId: string, text: string): Promise<void> {
  if (state.open[engagementId] === undefined) await loadThreads(engagementId);
  const place = placeOf(engagementId, state.open[engagementId] ?? null);
  const written = draftOf(state, place).text.trimEnd();
  if (written.includes(text)) return;
  setDraft(place, { text: written ? `${written}\n\n${text}` : text });
}

/** Attaches something to the message box of the open chat. Doesn't send it. */
export async function prepareMention(engagementId: string, option: DraftMention): Promise<void> {
  if (state.open[engagementId] === undefined) await loadThreads(engagementId);
  attachMention(placeOf(engagementId, state.open[engagementId] ?? null), option);
}

/** Attaches something to a draft as it is now, also after an upload that took a while. */
export function attachMention(place: string, option: DraftMention): void {
  const { mentions } = draftOf(state, place);
  const id = JSON.stringify(option.mention);
  if (mentions.some((m) => JSON.stringify(m.mention) === id)) return;
  setDraft(place, { mentions: [...mentions, option] });
}

export function pickModel(place: string, model: ModelPick): void {
  set({ picks: { ...state.picks, [place]: model }, errors: { ...state.errors, [place]: null } });
}

function isEmpty(draft: Draft): boolean {
  return draft.text.trim() === "" && draft.mentions.length === 0;
}

/** Sends the draft, or puts it in line when the thread is still being answered. */
export function sendDraft(
  engagementId: string,
  threadId: string | null,
  model: ModelPick,
): void {
  const place = placeOf(engagementId, threadId);
  const draft = draftOf(state, place);
  if (isEmpty(draft) || state.sending[place]) return;
  const message = { ...draft, id: crypto.randomUUID(), model };
  const thread = threadId ? state.threads[threadId] : undefined;
  if (threadId && thread && (thread.running || thread.queue.length > 0)) {
    set({ drafts: without(state.drafts, place) });
    patchThread(threadId, { queue: [...thread.queue, message] });
    if (thread.running) offerWaiting(threadId);
    else sendNext(engagementId, threadId, true);
    return;
  }
  void deliver(engagementId, threadId, message, () => {
    // Only what was sent goes: the user may have typed on.
    const now = draftOf(state, place);
    if (now.text === draft.text && now.mentions === draft.mentions) {
      set({ drafts: without(state.drafts, place) });
    }
  });
}

/** Lets the running answer read what waits. A message meant for another model waits for its end. */
function offerWaiting(threadId: string): void {
  const thread = threadState(state, threadId);
  const model = thread.model;
  const other = thread.queue.findIndex(
    (m) => m.model.connectionId !== model?.connectionId || m.model.modelId !== model?.modelId,
  );
  const messages = other === -1 ? thread.queue : thread.queue.slice(0, other);
  api
    .offerChatMessages(
      threadId,
      messages.map((m) => ({
        messageId: m.id,
        text: m.text,
        mentions: m.mentions.map((mention) => mention.mention),
      })),
    )
    .catch((err) => console.error("[Dylen Rift] waiting messages", err));
}

async function deliver(
  engagementId: string,
  threadId: string | null,
  message: WaitingMessage,
  onAccepted: () => void,
): Promise<void> {
  const place = placeOf(engagementId, threadId);
  set({
    sending: { ...state.sending, [place]: true },
    errors: { ...state.errors, [place]: null },
  });
  if (threadId) patchThread(threadId, { running: true, phase: THINKING, model: message.model });
  try {
    const { thread, turn } = await api.sendChatMessage({
      engagementId,
      threadId,
      messageId: message.id,
      text: message.text,
      mentions: message.mentions.map((m) => m.mention),
      ...message.model,
    });
    onAccepted();
    if (!threadId) {
      set({
        picks: { ...without(state.picks, place), [thread.id]: message.model },
      });
      if (state.open[engagementId] === null || state.open[engagementId] === undefined) {
        set({ open: { ...state.open, [engagementId]: thread.id } });
      }
      patchThread(thread.id, { model: message.model });
      // Parts of the answer can be here before this reply is. Loading picks them all up.
      await loadTurns(thread.id);
    } else {
      const known = state.threads[thread.id] ?? NEW_THREAD;
      patchThread(thread.id, { turns: known.turns && withTurn(known.turns, turn) });
    }
    await loadThreads(engagementId);
  } catch (err) {
    if (threadId) patchThread(threadId, { running: false });
    setError(place, toChatError(err, "Could not send this message."));
    set({ sending: without(state.sending, place) });
    return;
  }
  set({ sending: without(state.sending, place) });
  // A very short answer can be finished before this point.
  if (threadId) sendNext(engagementId, threadId);
}

/**
 * Sends the message that has waited longest. After an answer that went wrong the line waits for the
 * user, because the next message was probably written with a good answer in mind.
 */
export function sendNext(engagementId: string, threadId: string, evenAfterTrouble = false): void {
  const thread = state.threads[threadId];
  const [next, ...rest] = thread?.queue ?? [];
  if (!thread || !next || thread.running || state.sending[threadId]) return;
  const last = thread.turns?.[thread.turns.length - 1];
  const fine = last?.role !== "assistant" || (last.status === "complete" && !last.hasCalls);
  if (!fine && !evenAfterTrouble) return;
  void deliver(engagementId, threadId, next, () => patchThread(threadId, { queue: rest }));
}

export function removeWaiting(threadId: string, messageId: string): void {
  const thread = threadState(state, threadId);
  patchThread(threadId, { queue: thread.queue.filter((m) => m.id !== messageId) });
  if (thread.running) offerWaiting(threadId);
}

export async function retryAnswer(threadId: string, model: ModelPick): Promise<void> {
  if (threadState(state, threadId).running) return;
  setError(threadId, null);
  patchThread(threadId, { running: true, phase: THINKING, model });
  try {
    await api.retryChatAnswer({ threadId, ...model });
    await loadTurns(threadId);
  } catch (err) {
    patchThread(threadId, { running: false });
    setError(threadId, toChatError(err, "Could not ask for this answer again."));
  }
}

export async function stopAnswer(threadId: string): Promise<void> {
  try {
    await api.stopChatAnswer(threadId);
  } catch (err) {
    setError(threadId, toChatError(err, "Could not stop this answer."));
  }
}

export async function forkThread(
  engagementId: string,
  threadId: string,
  turnId: string,
): Promise<void> {
  try {
    const fork = await api.forkChatThread(threadId, turnId);
    await loadThreads(engagementId);
    openThread(engagementId, fork.id);
  } catch (err) {
    setError(threadId, toChatError(err, "Could not fork this chat."));
  }
}

export async function deleteThread(engagementId: string, threadId: string): Promise<void> {
  try {
    await api.deleteChatThread(threadId);
  } catch (err) {
    setError(threadId, toChatError(err, "Could not delete this chat."));
    return;
  }
  const next = state.lists[engagementId]?.find((t) => t.id !== threadId)?.id ?? null;
  openThread(engagementId, next);
  set({
    threads: without(state.threads, threadId),
    drafts: without(state.drafts, threadId),
    picks: without(state.picks, threadId),
    errors: without(state.errors, threadId),
  });
  await loadThreads(engagementId);
}
