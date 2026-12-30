import { useCallback, useSyncExternalStore } from "react";
import { listen } from "@tauri-apps/api/event";
import { api, toUserError } from "../../lib/api";
import type {
  HttpComparison,
  HttpEvent,
  HttpKeeping,
  HttpMessage,
  HttpPage,
  HttpRow,
  VaultSecretMeta,
} from "../../lib/types";
import {
  copyOf,
  draftFrom,
  followingCopy,
  isChanged,
  redirectOf,
  type CopyFields,
  type RequestCopy,
} from "./requestCopy";

/**
 * What HTTP shows, per engagement: the list and its filter, the open request and unsent changes.
 * It outlives the view, so other pages, full width and other engagements lose nothing. A late reply
 * always lands in the engagement it was asked for, and nowhere once that was forgotten.
 */

const PAGE = 200;
/** How long typing has to pause before the filter applies. */
const TYPING_PAUSE = 250;
const KEEPING_PAUSE = 2_000;

export interface PickedRun {
  id: string;
  title: string;
}

export type CopyKind = "edit" | "follow";

/** The copies made from one message, and which version of its request is on screen. */
export interface Copies {
  shown: "original" | CopyKind;
  edit?: RequestCopy;
  follow?: RequestCopy;
}

export interface CopyPlace {
  engagementId: string;
  messageId: number;
  kind: CopyKind;
}

export interface Comparison {
  left: number;
  right: number;
  result: HttpComparison | null;
  error: string | null;
}

export interface HttpState {
  typed: string;
  run: PickedRun | null;
  /** The filter in use. Follows `typed` after a short pause. */
  filter: string;
  /** Changes with the filter. The rows on screen belong to `shown`. */
  query: number;
  shown: number;
  /** Newest first. `null` until loaded. */
  rows: HttpRow[] | null;
  matching: number;
  total: number;
  /** New ones that aren't in `rows` yet, because the user is reading further down. */
  waiting: number;
  end: boolean;
  error: string | null;
  loadingMore: boolean;
  moreError: string | null;

  selected: number | null;
  message: HttpMessage | null;
  messageError: string | null;
  copies: Record<number, Copies>;
  view: "readable" | "raw";
  /** Which side a narrow pane shows. */
  side: "request" | "answer";
  /** The message to compare with one the user is about to pick. */
  picking: number | null;
  comparison: Comparison | null;

  logins: VaultSecretMeta[] | null;
  keeping: HttpKeeping | null;
}

const EMPTY: HttpState = {
  typed: "",
  run: null,
  filter: "",
  query: 0,
  shown: -1,
  rows: null,
  matching: 0,
  total: 0,
  waiting: 0,
  end: false,
  error: null,
  loadingMore: false,
  moreError: null,
  selected: null,
  message: null,
  messageError: null,
  copies: {},
  view: "readable",
  side: "answer",
  picking: null,
  comparison: null,
  logins: null,
  keeping: null,
};

let states: Record<string, HttpState> = {};
const listeners = new Set<() => void>();
/** How far each list is scrolled. Not part of the state, so scrolling draws nothing again. */
const places = new Map<string, number>();
const typing = new Map<string, number>();
const keepingTimers = new Map<string, number>();
const refreshing = new Map<string, { again: boolean }>();
/** Never repeats, so nothing asked before an engagement was forgotten fits one after. */
let lastQuery = 0;
let watched: string | null = null;

function publish(next: Record<string, HttpState>): void {
  states = next;
  for (const listener of listeners) listener();
}

function ensure(engagementId: string): HttpState {
  if (!states[engagementId]) {
    publish({ ...states, [engagementId]: { ...EMPTY, query: ++lastQuery } });
  }
  return states[engagementId];
}

/** The state right now, or `undefined` once the engagement was forgotten. */
function current(engagementId: string): HttpState | undefined {
  return states[engagementId];
}

function patch(engagementId: string, change: Partial<HttpState>): void {
  const known = current(engagementId);
  if (known) publish({ ...states, [engagementId]: { ...known, ...change } });
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useHttp(engagementId: string): HttpState {
  return useSyncExternalStore(
    subscribe,
    useCallback(() => states[engagementId] ?? EMPTY, [engagementId]),
  );
}

/** Starts listening. Called once, from the app's start. */
export function startHttpEvents(): Promise<() => void> {
  return listen<HttpEvent>("http-event", ({ payload }) => {
    if (payload.engagementId === watched) void refresh(payload.engagementId);
  });
}

/** Keeps the list of an engagement up to date while it is on screen. */
export function watchHttp(engagementId: string): () => void {
  ensure(engagementId);
  watched = engagementId;
  void refresh(engagementId);
  void loadLogins(engagementId);
  void loadKeeping(engagementId);
  return () => {
    if (watched === engagementId) watched = null;
  };
}

export function forgetHttp(engagementId: string): void {
  window.clearTimeout(typing.get(engagementId));
  window.clearTimeout(keepingTimers.get(engagementId));
  typing.delete(engagementId);
  keepingTimers.delete(engagementId);
  places.delete(engagementId);
  const rest = { ...states };
  delete rest[engagementId];
  publish(rest);
}

/* --- The list --- */

export function scrollPlace(engagementId: string): number {
  return places.get(engagementId) ?? 0;
}

/** Remembers the scroll place. Back at the top, what came in meanwhile joins the list. */
export function setScrollPlace(engagementId: string, scrollTop: number): void {
  // Scrolling past the edge on a trackpad gives negative numbers.
  const top = Math.max(0, scrollTop);
  const before = scrollPlace(engagementId);
  places.set(engagementId, top);
  if (top === 0 && before !== 0) void refresh(engagementId);
}

/** Looks for new rows, one look at a time. */
export async function refresh(engagementId: string): Promise<void> {
  const running = refreshing.get(engagementId);
  if (running) {
    running.again = true;
    return;
  }
  const run = { again: false };
  refreshing.set(engagementId, run);
  do {
    run.again = false;
    await lookForRows(engagementId);
  } while (run.again);
  refreshing.delete(engagementId);
  keepingSoon(engagementId);
}

function isEnd(loaded: number, page: HttpPage): boolean {
  return page.rows.length === 0 || loaded >= page.matching;
}

async function lookForRows(engagementId: string): Promise<void> {
  const before = current(engagementId);
  if (!before) return;
  const { query, filter } = before;
  const replaces = query !== before.shown;
  const atTop = replaces || scrollPlace(engagementId) === 0;
  let page: HttpPage;
  try {
    // Further down only the number of new ones is needed.
    page = await api.listHttpMessages(engagementId, filter, null, atTop ? PAGE : 1);
  } catch (err) {
    if (current(engagementId)?.query === query) {
      patch(engagementId, { error: toUserError(err, "Could not load the requests.") });
    }
    return;
  }
  const now = current(engagementId);
  if (!now || now.query !== query) return;
  const { matching, total } = page;

  if (replaces || !now.rows) {
    places.set(engagementId, 0);
    patch(engagementId, {
      rows: page.rows,
      shown: query,
      matching,
      total,
      waiting: 0,
      end: isEnd(page.rows.length, page),
      error: null,
      moreError: null,
    });
    return;
  }
  if (!atTop || scrollPlace(engagementId) !== 0) {
    patch(engagementId, {
      total,
      waiting: Math.max(0, matching - now.matching),
      error: null,
    });
    return;
  }
  const newest = now.rows[0]?.id ?? 0;
  const fresh = page.rows.filter((row) => row.id > newest);
  // So many came in at once that some are missing in between: start over from the newest.
  const joins = fresh.length < page.rows.length;
  patch(engagementId, {
    ...(fresh.length === 0
      ? {}
      : joins
        ? { rows: [...fresh, ...now.rows] }
        : { rows: page.rows, end: isEnd(page.rows.length, page), moreError: null }),
    matching,
    total,
    waiting: 0,
    error: null,
  });
}

/** Reads on at the end of the list. */
export async function loadMore(engagementId: string, again = false): Promise<void> {
  const before = current(engagementId);
  const last = before?.rows?.[before.rows.length - 1];
  if (!before || !last || before.end || before.loadingMore || before.query !== before.shown) return;
  // After a page that failed, only the user tries again.
  if (before.moreError && !again) return;
  patch(engagementId, { loadingMore: true, moreError: null });
  try {
    const page = await api.listHttpMessages(engagementId, before.filter, last.id, PAGE);
    const rows = current(engagementId)?.rows;
    // The list may have started over meanwhile.
    if (
      rows &&
      current(engagementId)?.shown === before.shown &&
      rows[rows.length - 1]?.id === last.id
    ) {
      const longer = [...rows, ...page.rows];
      patch(engagementId, { rows: longer, end: isEnd(longer.length, page) });
    }
  } catch (err) {
    patch(engagementId, { moreError: toUserError(err, "Could not load older requests.") });
  } finally {
    patch(engagementId, { loadingMore: false });
  }
}

function applyFilter(engagementId: string): void {
  window.clearTimeout(typing.get(engagementId));
  typing.delete(engagementId);
  const now = current(engagementId);
  if (!now) return;
  const filter = [now.run && `run:${now.run.id}`, now.typed.trim()].filter(Boolean).join(" ");
  if (filter === now.filter) return;
  patch(engagementId, { filter, query: ++lastQuery, error: null });
  void refresh(engagementId);
}

export function typeFilter(engagementId: string, typed: string): void {
  patch(engagementId, { typed });
  window.clearTimeout(typing.get(engagementId));
  typing.set(
    engagementId,
    window.setTimeout(() => applyFilter(engagementId), TYPING_PAUSE),
  );
}

export function pickRun(engagementId: string, run: PickedRun | null): void {
  patch(engagementId, { run });
  applyFilter(engagementId);
}

export function clearFilter(engagementId: string): void {
  patch(engagementId, { typed: "", run: null });
  applyFilter(engagementId);
}

/** Filters to a run, a host or an endpoint before HTTP is opened from somewhere else. */
export function showRequests(engagementId: string, what: PickedRun | string): void {
  ensure(engagementId);
  patch(engagementId, {
    ...(typeof what === "string" ? { typed: what, run: null } : { typed: "", run: what }),
    picking: null,
    comparison: null,
  });
  applyFilter(engagementId);
}

/** Opens one request, whether or not HTTP was open before. */
export function openRequest(engagementId: string, id: number): void {
  ensure(engagementId);
  openMessage(engagementId, id);
}

/* --- One request and its answer --- */

export function openMessage(engagementId: string, id: number): void {
  const now = current(engagementId);
  if (!now) return;
  const known = now.selected === id && now.message !== null;
  patch(engagementId, {
    selected: id,
    comparison: null,
    picking: null,
    ...(known ? {} : { message: null, messageError: null }),
  });
  if (!known) void loadMessage(engagementId, id);
}

async function loadMessage(engagementId: string, id: number): Promise<void> {
  try {
    const message = await api.readHttpMessage(engagementId, id);
    if (current(engagementId)?.selected === id) patch(engagementId, { message, messageError: null });
  } catch (err) {
    if (current(engagementId)?.selected === id) {
      patch(engagementId, { messageError: toUserError(err, "Could not load this request.") });
    }
  }
}

export function closeMessage(engagementId: string): void {
  patch(engagementId, {
    selected: null,
    message: null,
    messageError: null,
    comparison: null,
    picking: null,
  });
}

export function setView(engagementId: string, view: HttpState["view"]): void {
  patch(engagementId, { view });
}

export function setSide(engagementId: string, side: HttpState["side"]): void {
  patch(engagementId, { side });
}

/* --- Changing and sending --- */

export async function loadLogins(engagementId: string): Promise<VaultSecretMeta[]> {
  try {
    const logins = await api.listVaultSecrets(engagementId);
    patch(engagementId, { logins });
    return logins;
  } catch (err) {
    console.error("[Dylen Rift] logins", err);
    return [];
  }
}

function copyAt({ engagementId, messageId, kind }: CopyPlace): RequestCopy | undefined {
  return current(engagementId)?.copies[messageId]?.[kind];
}

function patchCopies(engagementId: string, messageId: number, change: Partial<Copies>): void {
  const now = current(engagementId);
  if (!now) return;
  const known: Copies = now.copies[messageId] ?? { shown: "original" };
  patch(engagementId, { copies: { ...now.copies, [messageId]: { ...known, ...change } } });
}

function put(kind: CopyKind, copy: RequestCopy | undefined): Partial<Copies> {
  return kind === "edit" ? { edit: copy } : { follow: copy };
}

function patchCopy(place: CopyPlace, change: Partial<RequestCopy>): void {
  const known = copyAt(place);
  if (known) {
    patchCopies(place.engagementId, place.messageId, put(place.kind, { ...known, ...change }));
  }
}

export function showVersion(
  engagementId: string,
  messageId: number,
  shown: Copies["shown"],
): void {
  patchCopies(engagementId, messageId, { shown });
}

/** Opens the copy of a request for changing. What was sent stays as it is. */
export async function editRequest(engagementId: string, message: HttpMessage): Promise<void> {
  const logins = current(engagementId)?.logins ?? (await loadLogins(engagementId));
  const known = current(engagementId)?.copies[message.row.id]?.edit;
  patchCopies(engagementId, message.row.id, {
    shown: "edit",
    edit: known ?? copyOf(message, logins),
  });
  patch(engagementId, { side: "request" });
}

/** Prepares the request a redirect asks for. Doesn't send it. */
export async function followRedirect(engagementId: string, message: HttpMessage): Promise<void> {
  const next = redirectOf(message);
  if (!next) return;
  const logins = current(engagementId)?.logins ?? (await loadLogins(engagementId));
  const known = current(engagementId)?.copies[message.row.id]?.follow;
  patchCopies(engagementId, message.row.id, {
    shown: "follow",
    follow: known ?? followingCopy(message, next, logins),
  });
  patch(engagementId, {
    selected: message.row.id,
    message,
    messageError: null,
    comparison: null,
    side: "request",
  });
}

export function changeCopy(place: CopyPlace, change: Partial<CopyFields>): void {
  const known = copyAt(place);
  if (known) patchCopy(place, { fields: { ...known.fields, ...change } });
}

export function dismissCopyError(place: CopyPlace): void {
  patchCopy(place, { error: null });
}

export function discardCopy(place: CopyPlace): void {
  cancelSending(place);
  patchCopies(place.engagementId, place.messageId, {
    shown: "original",
    ...put(place.kind, undefined),
  });
}

export async function sendCopy(place: CopyPlace): Promise<void> {
  const { engagementId, messageId } = place;
  const copy = copyAt(place);
  if (!copy) return;
  const port = Number(copy.fields.port);
  if (copy.fields.host.trim() === "" || port < 1 || port > 65_535) {
    patchCopy(place, { error: "Say where it goes: a host, and a port from 1 to 65535." });
    return;
  }
  const id = crypto.randomUUID();
  patchCopy(place, {
    error: null,
    sending: [...copy.sending, { id, startedAt: new Date().toISOString(), cancelled: false }],
  });
  patch(engagementId, { side: "answer" });
  const others = () => copyAt(place)?.sending.filter((sending) => sending.id !== id) ?? [];
  try {
    const row = await api.sendHttpRequest(engagementId, id, draftFrom(copy, port));
    const newer = row.id > (copyAt(place)?.answerId ?? 0);
    patchCopy(place, {
      sending: others(),
      ...(newer ? { answerId: row.id, answer: null, answerError: null } : {}),
    });
    if (newer) await loadAnswer(place);
  } catch (err) {
    const cancelled = copyAt(place)?.sending.some((s) => s.id === id && s.cancelled);
    patchCopy(place, {
      sending: others(),
      ...(cancelled ? {} : { error: toUserError(err, "Could not send this request.") }),
    });
    // The reason is shown where the text is.
    if (current(engagementId)?.selected === messageId) patch(engagementId, { side: "request" });
  }
}

export async function loadAnswer(place: CopyPlace): Promise<void> {
  const id = copyAt(place)?.answerId;
  if (id === null || id === undefined) return;
  patchCopy(place, { answerError: null });
  try {
    const answer = await api.readHttpMessage(place.engagementId, id);
    if (copyAt(place)?.answerId === id) patchCopy(place, { answer });
  } catch (err) {
    if (copyAt(place)?.answerId === id) {
      patchCopy(place, { answerError: toUserError(err, "Could not load the answer.") });
    }
  }
}

/** Cancels everything this copy is still sending. */
export function cancelSending(place: CopyPlace): void {
  const sending = copyAt(place)?.sending ?? [];
  if (sending.length === 0) return;
  patchCopy(place, { sending: sending.map((s) => ({ ...s, cancelled: true })) });
  for (const { id } of sending) {
    api.cancelHttpRequest(id).catch((err) => {
      patchCopy(place, {
        sending: (copyAt(place)?.sending ?? []).map((s) =>
          s.id === id ? { ...s, cancelled: false } : s,
        ),
        error: toUserError(err, "Could not cancel this request."),
      });
    });
  }
}

/* --- Comparing --- */

export function startPicking(engagementId: string, id: number): void {
  patch(engagementId, { picking: id, comparison: null });
}

export function stopPicking(engagementId: string): void {
  patch(engagementId, { picking: null });
}

/** Shows two answers next to each other, the older one on the left. */
export async function compareAnswers(engagementId: string, one: number, two: number): Promise<void> {
  const [left, right] = one < two ? [one, two] : [two, one];
  const change = (result: HttpComparison | null, error: string | null) =>
    patch(engagementId, { comparison: { left, right, result, error }, picking: null });
  const wanted = () => {
    const shown = current(engagementId)?.comparison;
    return shown?.left === left && shown.right === right;
  };
  change(null, null);
  try {
    const result = await api.compareHttpMessages(engagementId, left, right);
    if (wanted()) change(result, null);
  } catch (err) {
    if (wanted()) change(null, toUserError(err, "Could not compare these answers."));
  }
}

export function closeComparison(engagementId: string): void {
  patch(engagementId, { comparison: null });
}

/* --- Keeping and clearing --- */

export async function loadKeeping(engagementId: string): Promise<void> {
  try {
    patch(engagementId, { keeping: await api.getHttpKeeping(engagementId) });
  } catch (err) {
    console.error("[Dylen Rift] space used by traffic", err);
  }
}

/** During a scan the space used is only read again every now and then. */
function keepingSoon(engagementId: string): void {
  if (keepingTimers.has(engagementId) || !current(engagementId)) return;
  keepingTimers.set(
    engagementId,
    window.setTimeout(() => {
      keepingTimers.delete(engagementId);
      void loadKeeping(engagementId);
    }, KEEPING_PAUSE),
  );
}

/** Throws when the key store refuses again. */
export async function unlockTraffic(engagementId: string): Promise<void> {
  patch(engagementId, { keeping: await api.unlockHttpMessages(engagementId) });
  void refresh(engagementId);
}

/** Deletes all traffic, or that of one run, with the copies made from it. Throws when it fails. */
export async function clearTraffic(engagementId: string, run: PickedRun | null): Promise<void> {
  await api.clearHttpMessages(engagementId, run?.id ?? null);
  const now = current(engagementId);
  if (!now) return;
  const isGone = (row: HttpRow | undefined) => run === null || row?.runId === run.id;
  const open = now.message?.row ?? now.rows?.find((row) => row.id === now.selected);
  if (now.selected !== null && isGone(open)) closeMessage(engagementId);
  patch(engagementId, {
    copies: Object.fromEntries(
      Object.entries(now.copies).filter(
        ([, { edit, follow }]) => !isGone((edit ?? follow)?.base),
      ),
    ),
    run: run && now.run?.id === run.id ? null : now.run,
    comparison: null,
    picking: null,
    // The rows on screen are out of date, whatever the filter is.
    filter: "",
    query: ++lastQuery,
  });
  applyFilter(engagementId);
  void refresh(engagementId);
  void loadKeeping(engagementId);
}

/** Whether clearing would also delete changes that weren't sent. */
export function hasUnsentChanges(state: HttpState, run: PickedRun | null): boolean {
  return Object.values(state.copies)
    .flatMap(({ edit, follow }) => [edit, follow])
    .some((copy) => copy && isChanged(copy) && (run === null || copy.base.runId === run.id));
}
