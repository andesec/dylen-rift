import { useRef, useState } from "react";
import {
  ArrowBendDownRight,
  ArrowsLeftRight,
  ChatCircle,
  Check,
  CircleNotch,
  Copy as CopyIcon,
  PencilSimple,
  Prohibit,
  WifiSlash,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { Segmented } from "../../components/Segmented";
import type { HttpMessage, HttpRow, HttpText } from "../../lib/types";
import { useAtLeast } from "../../lib/useAtLeast";
import { useNow } from "../../lib/useNow";
import { endingOf, formatSize, formatTook, wasStopped } from "../../lib/webFormat";
import { elapsed } from "../queue/queueStore";
import { Editor } from "./Editor";
import {
  cancelSending,
  closeMessage,
  compareAnswers,
  editRequest,
  followRedirect,
  loadAnswer,
  openMessage,
  setSide,
  setView,
  showVersion,
  startPicking,
  type CopyPlace,
  type HttpState,
} from "./httpStore";
import { isChanged, redirectOf, shownText, type RequestCopy } from "./requestCopy";
import { beginning, marked, VisibleText } from "./VisibleText";

/** Longer addresses are cut in the title. The request below has them whole. */
const LONGEST_URL = 400;
/** Wide enough for the request and its answer side by side. */
const SIDE_BY_SIDE = 620;

interface HttpDetailProps {
  engagementId: string;
  http: HttpState;
  id: number;
  /** The names of runs, by their ID. */
  runs: Map<string, string>;
  containerRunning: boolean;
  startingContainer: boolean;
  onStartContainer: () => void;
  onAskInChat: (row: HttpRow) => void;
}

function sourceOf(row: HttpRow, runs: Map<string, string>): string {
  const run = row.runId === null ? undefined : runs.get(row.runId);
  switch (row.source) {
    case "you":
      return run ?? "A run you started";
    case "agent":
      return run ? `Agent · ${run}` : "The agent";
    case "shell":
      return "Your shell";
    case "editor":
      return "Sent by you from here";
    case "rift":
      return "Rift, checking the target";
  }
}

/** One request and its answer, and the copies made from it. */
export function HttpDetail({
  engagementId,
  http,
  id,
  runs,
  containerRunning,
  startingContainer,
  onStartContainer,
  onAskInChat,
}: HttpDetailProps) {
  const [sizeRef, both] = useAtLeast(SIDE_BY_SIDE);
  const wantsFocus = useRef(false);
  const { message, messageError, view, side } = http;
  const row = message?.row ?? http.rows?.find((r) => r.id === id) ?? null;
  const copies = http.copies[id];
  const shown = copies?.shown ?? "original";
  const copy = shown === "original" ? undefined : copies?.[shown];
  const place: CopyPlace | null =
    copy && shown !== "original" ? { engagementId, messageId: id, kind: shown } : null;

  const versions: { value: "original" | "edit" | "follow"; label: string }[] = [
    { value: "original", label: "Original" },
  ];
  if (copies?.edit) {
    versions.push({ value: "edit", label: isChanged(copies.edit) ? "Changed" : "Copy" });
  }
  if (copies?.follow) versions.push({ value: "follow", label: "Next request" });

  const jump = (to: number) => openMessage(engagementId, to);
  const url = message?.url;

  return (
    <section ref={sizeRef} className="http-detail" aria-label={`Request #${id}`}>
      <div className="http-top">
        <div className="http-url">
          {url
            ? marked(beginning(url, LONGEST_URL) + (url.length > LONGEST_URL ? "…" : ""))
            : `#${id}`}
        </div>
        {row && row.method !== null && (
          <IconButton
            label="Ask in Chat: attaches this request with its answer"
            onClick={() => onAskInChat(row)}
          >
            <ChatCircle size={15} />
          </IconButton>
        )}
        {url && <CopyButton label="Copy the address" text={() => url} />}
        <IconButton label="Close this request" onClick={() => closeMessage(engagementId)}>
          <X size={15} />
        </IconButton>
      </div>
      {row && (
        <div className="http-facts">
          <span>#{row.id}</span>
          <span className="http-run">{sourceOf(row, runs)}</span>
          {row.loginLabel && <span>As {row.loginLabel}</span>}
          <span>{new Date(row.at).toLocaleString()}</span>
          {row.parentId !== null && (
            <span>
              Made from <Jump id={row.parentId} onJump={jump} />
            </span>
          )}
        </div>
      )}
      {message?.remark && <p className="http-note">{message.remark}</p>}

      {messageError ? (
        <div className="notice notice-err http-notice" role="alert">
          <div className="notice-sub">{messageError}</div>
          <button type="button" className="pbtn" onClick={() => jump(id)}>
            Try again
          </button>
        </div>
      ) : !message ? (
        <p className="http-note" role="status">
          Loading…
        </p>
      ) : (
        <>
          <div className="http-pickers">
            {!both && (
              <Segmented
                label="Side"
                value={side}
                options={[
                  { value: "request", label: "Request" },
                  { value: "answer", label: "Answer" },
                ]}
                onChange={(next) => setSide(engagementId, next)}
              />
            )}
            <Segmented
              label="Form"
              value={view}
              options={[
                { value: "readable", label: "Readable" },
                { value: "raw", label: "As it was" },
              ]}
              onChange={(next) => setView(engagementId, next)}
            />
          </div>

          <div className={`http-sides ${both ? "both" : ""}`}>
            <div className={`http-side ${both || side === "request" ? "" : "off"}`}>
              <div className="http-side-head">
                <h2>Request</h2>
                {versions.length > 1 && (
                  <Segmented
                    label="Version"
                    value={shown}
                    options={versions}
                    onChange={(next) => showVersion(engagementId, id, next)}
                  />
                )}
                <span className="http-gap" />
                {!copies?.edit && shown === "original" && message.request.head.trim() !== "" && (
                  <button
                    type="button"
                    className="pbtn"
                    data-tip="Changes a copy. What was sent stays as it is."
                    onClick={() => {
                      wantsFocus.current = true;
                      void editRequest(engagementId, message);
                    }}
                  >
                    <PencilSimple size={13} />
                    Edit and send
                  </button>
                )}
                <CopyButton
                  label="Copy the request"
                  text={() => copy?.fields.text ?? shownText(message.request, view)}
                />
              </div>
              {place && copy ? (
                <Editor
                  key={`${id} ${shown}`}
                  place={place}
                  copy={copy}
                  logins={http.logins}
                  wantsFocus={wantsFocus}
                  containerRunning={containerRunning}
                  startingContainer={startingContainer}
                  onStartContainer={onStartContainer}
                />
              ) : (
                <SideText key={`${id} ${view}`} name="Request" side={message.request} view={view} />
              )}
            </div>

            <div className={`http-side ${both || side === "answer" ? "" : "off"}`}>
              {place && copy && (copy.sending.length > 0 || copy.answerId !== null) ? (
                <CopyAnswer
                  engagementId={engagementId}
                  place={place}
                  copy={copy}
                  view={view}
                  onJump={jump}
                />
              ) : (
                <Answer
                  engagementId={engagementId}
                  message={message}
                  title={copy ? `Answer to #${id}` : "Answer"}
                  compareWith={row?.parentId ?? null}
                  view={view}
                  onJump={jump}
                />
              )}
            </div>
          </div>
        </>
      )}
    </section>
  );
}

/** The answer to what was last sent from a copy. */
function CopyAnswer({
  engagementId,
  place,
  copy,
  view,
  onJump,
}: {
  engagementId: string;
  place: CopyPlace;
  copy: RequestCopy;
  view: HttpState["view"];
  onJump: (id: number) => void;
}) {
  const latest = copy.sending[copy.sending.length - 1];
  const now = useNow(latest !== undefined);
  if (latest) {
    const cancelling = copy.sending.every((s) => s.cancelled);
    return (
      <>
        <div className="http-side-head">
          <h2>Answer</h2>
        </div>
        <div className="http-state">
          <span className="phase">
            <CircleNotch size={14} className="spin" />
            <span role="status">{cancelling ? "Cancelling…" : "Sending…"}</span>
            <span>{elapsed(latest.startedAt, now)}</span>
          </span>
          <button
            type="button"
            className="pbtn"
            disabled={cancelling}
            onClick={() => cancelSending(place)}
          >
            Cancel
          </button>
        </div>
      </>
    );
  }
  if (!copy.answer) {
    return (
      <>
        <div className="http-side-head">
          <h2>Answer</h2>
        </div>
        <div className="http-state" role={copy.answerError ? "alert" : "status"}>
          <span>{copy.answerError ?? "Loading…"}</span>
          {copy.answerError && (
            <button type="button" className="pbtn" onClick={() => void loadAnswer(place)}>
              Try again
            </button>
          )}
        </div>
      </>
    );
  }
  return (
    <Answer
      engagementId={engagementId}
      message={copy.answer}
      title={`Answer to #${copy.answer.row.id}`}
      compareWith={copy.base.id}
      view={view}
      onJump={onJump}
    />
  );
}

function Answer({
  engagementId,
  message,
  title,
  compareWith,
  view,
  onJump,
}: {
  engagementId: string;
  message: HttpMessage;
  title: string;
  /** The message this one was made from. */
  compareWith: number | null;
  view: HttpState["view"];
  onJump: (id: number) => void;
}) {
  const { row, answer } = message;
  const next = redirectOf(message);
  const answered = row.outcome === "answered";
  return (
    <>
      <div className="http-side-head">
        <h2>{title}</h2>
        <span className="http-meta" role="status">
          {[endingOf(row), answered ? formatSize(row.size) : null, formatTook(row.tookMs)]
            .filter(Boolean)
            .join(" · ")}
        </span>
        <span className="http-gap" />
        {answered && row.method !== null && (
          <button
            type="button"
            className="pbtn"
            data-tip={
              compareWith === null
                ? "Pick another answer from the list"
                : `With the answer of #${compareWith}, which it was made from`
            }
            onClick={() =>
              compareWith === null
                ? startPicking(engagementId, row.id)
                : void compareAnswers(engagementId, compareWith, row.id)
            }
          >
            <ArrowsLeftRight size={13} />
            Compare
          </button>
        )}
        {answer && (
          <CopyButton label="Copy the answer" text={() => shownText(answer, view)} />
        )}
      </div>

      {next && (
        <div className="http-state">
          <span className="http-next">Sends you on to {marked(beginning(next.href, LONGEST_URL))}</span>
          <button
            type="button"
            className="pbtn"
            data-tip="Prepares that request. You send it yourself."
            onClick={() => void followRedirect(engagementId, message)}
          >
            <ArrowBendDownRight size={13} />
            Follow
          </button>
        </div>
      )}

      {!answered && (
        <div className="http-state">
          <span className={`http-ending ${wasStopped(row) ? "blocked" : ""}`}>
            {wasStopped(row) ? <Prohibit size={15} /> : <WifiSlash size={15} />}
            {endingOf(row)}
          </span>
          {row.note && <span>{row.note}</span>}
          {row.method !== null && (row.outcome === "blocked" || row.outcome === "outside_hours") && (
            <span>It was never sent to the target.</span>
          )}
        </div>
      )}
      {answered && <KeptNote row={row} onJump={onJump} />}
      {answer ? (
        <SideText key={`${row.id} ${view}`} name="Answer" side={answer} view={view} row={row} />
      ) : (
        answered &&
        row.answerKept.kind === "whole" && (
          <p className="http-note">
            {row.method === null
              ? "This connection wasn’t web traffic, so what went through it isn’t shown."
              : "There is nothing to show of this answer."}
          </p>
        )
      )}
    </>
  );
}

/** Says when an answer isn't here in full, and where to find one like it. */
function KeptNote({ row, onJump }: { row: HttpRow; onJump: (id: number) => void }) {
  const kept = row.answerKept;
  switch (kept.kind) {
    case "whole":
      return null;
    case "same_as":
      return (
        <p className="http-note">
          Exactly the same contents as the answer of <Jump id={kept.id} onJump={onJump} />.
        </p>
      );
    case "like":
      return (
        <p className="http-note">
          Looks like the answer of <Jump id={kept.id} onJump={onJump} />, so its contents weren’t
          kept.
        </p>
      );
    case "shortened":
      return (
        <p className="http-note">
          This answer was too long to keep whole. Only its beginning is here.
        </p>
      );
    case "left_out":
      return (
        <p className="http-note">
          The contents of this answer couldn’t be kept. Send the request again to see them.
        </p>
      );
  }
}

function Jump({ id, onJump }: { id: number; onJump: (id: number) => void }) {
  return (
    <button type="button" className="http-jump" onClick={() => onJump(id)}>
      #{id}
    </button>
  );
}

function SideText({
  name,
  side,
  view,
  row,
}: {
  name: string;
  side: HttpText;
  view: HttpState["view"];
  /** The message, for an answer: some answers are kept without their contents. */
  row?: HttpRow;
}) {
  const body = view === "readable" ? side.readable : side.body;
  const explained = row?.answerKept.kind === "like" || row?.answerKept.kind === "left_out";
  return (
    <div className="http-text" role="region" aria-label={name} tabIndex={0}>
      {side.head && <VisibleText text={side.head.replace(/\n+$/, "")} className="txt-head" />}
      {side.kind === "binary" ? (
        <p className="http-note">
          {row?.contentType && <>{marked(beginning(row.contentType, 100))}, </>}
          {formatSize(side.size)}. It isn’t text, so it can’t be shown.
        </p>
      ) : (
        body && <VisibleText text={body} />
      )}
      {side.kind === "empty" && row && !explained && (
        <p className="http-note">No contents after the headers.</p>
      )}
      {side.shortened && !row && (
        <p className="http-note">Only the beginning of the contents was kept.</p>
      )}
    </div>
  );
}

/** Copies all of what is shown, also the part behind "Show more". */
function CopyButton({ label, text }: { label: string; text: () => string }) {
  const [done, setDone] = useState<"copied" | "failed" | null>(null);
  return (
    <>
      <IconButton
        label={done === "copied" ? "Copied" : done === "failed" ? "Could not copy" : label}
        onBlur={() => setDone(null)}
        onPointerLeave={() => setDone(null)}
        onClick={() => {
          navigator.clipboard
            .writeText(text())
            .then(() => setDone("copied"))
            .catch((err) => {
              console.error("[Dylen Rift] copy", err);
              setDone("failed");
            });
        }}
      >
        {done === "copied" ? <Check size={14} /> : <CopyIcon size={14} />}
      </IconButton>
      <span className="sr-only" role="status">
        {done === "copied" ? "Copied" : done === "failed" ? "Could not copy" : ""}
      </span>
    </>
  );
}
