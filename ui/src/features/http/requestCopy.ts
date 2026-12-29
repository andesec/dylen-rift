import type { HttpDraft, HttpMessage, HttpRow, HttpText, VaultSecretMeta } from "../../lib/types";

/** What can be changed about a request before it is sent. */
export interface CopyFields {
  encrypted: boolean;
  host: string;
  /** As typed. */
  port: string;
  text: string;
  loginId: string | null;
}

export interface Sending {
  id: string;
  startedAt: string;
  cancelled: boolean;
}

/** A request being written, made from one that was sent. */
export interface RequestCopy {
  base: HttpRow;
  start: CopyFields;
  fields: CopyFields;
  /** Every line of the body ended with CR LF. A text field only keeps LF, so they are put back. */
  crlf: boolean;
  /** What the copy couldn't take over. */
  notes: string[];
  sending: Sending[];
  error: string | null;
  /** The latest message sent from this copy. */
  answerId: number | null;
  answer: HttpMessage | null;
  answerError: string | null;
}

/** First line, headers, an empty line and the body. */
export function joined(head: string, body: string): string {
  return `${head.replace(/\n+$/, "")}\n\n${body}`;
}

/** The text of one side the way it is shown. */
export function shownText(side: HttpText, view: "readable" | "raw"): string {
  return joined(side.head, view === "readable" ? side.readable : side.body);
}

export function isChanged({ start, fields }: RequestCopy): boolean {
  return (Object.keys(start) as (keyof CopyFields)[]).some((key) => start[key] !== fields[key]);
}

/** Only these can be sent with a request. A password can't. */
export function usableLogins(logins: VaultSecretMeta[]): VaultSecretMeta[] {
  return logins.filter((s) => s.kind === "api_token" || s.kind === "session_cookie");
}

function newCopy(
  base: HttpRow,
  fields: CopyFields,
  crlf: boolean,
  notes: string[],
): RequestCopy {
  return {
    base,
    start: fields,
    fields,
    crlf,
    notes,
    sending: [],
    error: null,
    answerId: null,
    answer: null,
    answerError: null,
  };
}

function bodyNotes({ kind, body, shortened }: HttpText): string[] {
  if (kind === "binary") {
    return ["The contents of this request aren’t text, so the copy starts without them."];
  }
  const notes: string[] = [];
  if (shortened) notes.push("Only the beginning of the contents was kept, so the copy ends there.");
  if (body.includes("\uFFFD")) {
    notes.push("Some characters can’t be shown as text. They would be sent as “\uFFFD”.");
  }
  if (/\r\n/.test(body) && /(^|[^\r])\n/.test(body)) {
    notes.push("The contents mix two kinds of line ends. The copy only has the simple kind.");
  }
  return notes;
}

function loginOf(row: HttpRow, logins: VaultSecretMeta[]): { id: string | null; notes: string[] } {
  if (row.loginLabel === null) return { id: null, notes: [] };
  const login = usableLogins(logins).find((s) => s.label === row.loginLabel);
  if (login) return { id: login.id, notes: [] };
  return {
    id: null,
    notes: [`“${row.loginLabel}” is no longer saved. Choose another login or send without one.`],
  };
}

function allCrlf(body: string): boolean {
  return body.includes("\r\n") && !/(^|[^\r])\n/.test(body);
}

export function copyOf({ row, request }: HttpMessage, logins: VaultSecretMeta[]): RequestCopy {
  const login = loginOf(row, logins);
  return newCopy(
    row,
    {
      encrypted: row.encrypted,
      host: row.host,
      port: String(row.port),
      text: joined(request.head, request.body.replace(/\r\n/g, "\n")),
      loginId: login.id,
    },
    allCrlf(request.body),
    [...login.notes, ...bodyNotes(request)],
  );
}

const REDIRECTS = [301, 302, 303, 307, 308];

/** Where an answer sends a browser next, if it does. */
export function redirectOf({ row, url, answer }: HttpMessage): URL | null {
  if (row.status === null || !REDIRECTS.includes(row.status)) return null;
  const location = /^location:[ \t]*(\S.*)$/im.exec(answer?.head ?? "")?.[1].trim();
  if (!location) return null;
  try {
    const next = new URL(location, url);
    return next.protocol === "http:" || next.protocol === "https:" ? next : null;
  } catch {
    return null;
  }
}

/** The request a browser would send next. Logins and cookies only go along to the same host. */
export function followingCopy(
  message: HttpMessage,
  next: URL,
  logins: VaultSecretMeta[],
): RequestCopy {
  const { row, request } = message;
  const encrypted = next.protocol === "https:";
  const sameHost =
    new URL(message.url).hostname === next.hostname && (encrypted || !row.encrypted);
  const method = row.method ?? "GET";
  const becomesGet =
    (row.status === 303 && method !== "HEAD") ||
    ((row.status === 301 || row.status === 302) && method === "POST");

  const left = new Set<string>();
  if (!sameHost) ["authorization", "cookie"].forEach((name) => left.add(name));
  if (becomesGet) {
    ["content-length", "content-type", "content-encoding", "transfer-encoding"].forEach((name) =>
      left.add(name),
    );
  }
  const headers = request.head
    .replace(/\n+$/, "")
    .split("\n")
    .slice(1)
    .filter((line) => !left.has(line.split(":")[0].trim().toLowerCase()))
    .map((line) => (/^host:/i.test(line) ? `${line.slice(0, 4)}: ${next.host}` : line));
  if (!headers.some((line) => /^host:/i.test(line))) headers.unshift(`Host: ${next.host}`);

  const first = `${becomesGet ? "GET" : method} ${next.pathname}${next.search} HTTP/1.1`;
  const body = becomesGet ? "" : request.body;
  const login = sameHost ? loginOf(row, logins) : { id: null, notes: [] };
  const notes = [...login.notes, ...(becomesGet ? [] : bodyNotes(request))];
  if (!sameHost && row.loginLabel !== null) {
    notes.push(`This goes to another place, so it doesn’t use “${row.loginLabel}”.`);
  }
  return newCopy(
    row,
    {
      encrypted,
      host: next.hostname.replace(/^\[|\]$/g, ""),
      port: next.port || (encrypted ? "443" : "80"),
      text: joined([first, ...headers].join("\n"), body.replace(/\r\n/g, "\n")),
      loginId: login.id,
    },
    allCrlf(body),
    notes,
  );
}

/** The contents as they are sent, or `null` without an empty line before them. */
function sentBody({ fields, crlf }: RequestCopy): { head: string; body: string } | null {
  const at = fields.text.indexOf("\n\n");
  if (at === -1) return null;
  const body = fields.text.slice(at + 2);
  return { head: fields.text.slice(0, at), body: crlf ? body.replace(/\n/g, "\r\n") : body };
}

export function draftFrom(copy: RequestCopy, port: number): HttpDraft {
  const { encrypted, host, text, loginId } = copy.fields;
  const parts = sentBody(copy);
  return {
    encrypted,
    host: host.trim(),
    port,
    text: parts ? `${parts.head}\n\n${parts.body}` : text,
    parentId: copy.base.id,
    loginId,
  };
}

/** The length that is filled in on sending, when the one written there is another. */
export function correctedLength(copy: RequestCopy): number | null {
  const parts = sentBody(copy);
  const written = /^content-length:[ \t]*(\S*)/im.exec(parts?.head ?? "")?.[1];
  if (!parts || written === undefined) return null;
  const length = new TextEncoder().encode(parts.body).length;
  return written === String(length) ? null : length;
}
