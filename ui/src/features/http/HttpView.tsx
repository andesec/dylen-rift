import { useEffect, useMemo, useRef, useState } from "react";
import { Trash, X } from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { MenuButton } from "../../components/MenuButton";
import { PopoverButton } from "../../components/PopoverButton";
import { toUserError } from "../../lib/api";
import type { HttpRow, QueueItem, QueueView } from "../../lib/types";
import { useAtLeast } from "../../lib/useAtLeast";
import { formatCount, formatSize, requestCount } from "../../lib/webFormat";
import { clockTime, isActive } from "../queue/queueStore";
import { Compare } from "./Compare";
import { HttpDetail } from "./HttpDetail";
import { HttpList } from "./HttpList";
import {
  clearFilter,
  clearTraffic,
  hasUnsentChanges,
  loadKeeping,
  pickRun,
  refresh,
  stopPicking,
  typeFilter,
  unlockTraffic,
  useHttp,
  watchHttp,
  type HttpState,
  type PickedRun,
} from "./httpStore";

/** Wide enough for the list beside the request. */
const LIST_BESIDE = 900;
/** Wide enough for the number and the time of each request. */
const ROOMY = 520;

/** What can be typed into the filter, for anyone who doesn't know it. */
const WORDS = [
  { word: "host:", tip: "Part of the host, such as host:shop.example" },
  { word: "path:", tip: "Part of the path, such as path:/api" },
  { word: "status:4xx", tip: "Answers with a code from 400 to 499. status:200 works, too" },
  { word: "method:POST", tip: "Requests that send something" },
  { word: "from:agent", tip: "Who sent it: you, agent, shell, editor or rift" },
];

interface HttpViewProps {
  engagementId: string;
  queue: QueueView | null;
  containerRunning: boolean;
  startingContainer: boolean;
  onStartContainer: () => void;
  onOpenTerminal: () => void;
  onAskInChat: (row: HttpRow) => void;
}

/** Every web request of an engagement with its answer. */
export function HttpView({
  engagementId,
  queue,
  containerRunning,
  startingContainer,
  onStartContainer,
  onOpenTerminal,
  onAskInChat,
}: HttpViewProps) {
  const http = useHttp(engagementId);
  const [mainRef, beside] = useAtLeast(LIST_BESIDE);
  const [listRef, roomy] = useAtLeast(ROOMY);
  const [clearing, setClearing] = useState<{ run: PickedRun | null } | null>(null);
  const runs = useMemo(
    () =>
      [...(queue?.open.filter(isActive) ?? []), ...(queue?.past ?? [])].filter(
        (item) => item.startedAt !== null,
      ),
    [queue],
  );
  const runTitles = useMemo(() => new Map(runs.map((item) => [item.id, item.title])), [runs]);

  useEffect(() => watchHttp(engagementId), [engagementId]);

  const { rows, selected, comparison, picking } = http;
  const filtered = http.filter !== "";
  const nothing = rows !== null && http.total === 0 && http.matching === 0;

  let list: React.ReactNode;
  if (!rows) {
    list = !http.error && (
      <p className="http-note" role="status">
        Loading requests…
      </p>
    );
  } else if (rows.length > 0) {
    list = (
      <HttpList
        engagementId={engagementId}
        rows={rows}
        revision={http.shown}
        matching={http.matching}
        waiting={http.waiting}
        end={http.end}
        loadingMore={http.loadingMore}
        moreError={http.moreError}
        selected={selected}
        picking={picking}
        roomy={roomy}
      />
    );
  } else if (nothing) {
    list = (
      <div className="http-empty">
        <p>
          Nothing here yet. Every web request that a tool, a command or the agent sends is listed
          here with its answer. You can open one, change it and send it again.
        </p>
        {containerRunning ? (
          <>
            <p>
              Run a tool from Tools, or try <span className="mono">curl</span> with the address of
              your target in a terminal tab.
            </p>
            <button type="button" className="pbtn" onClick={onOpenTerminal}>
              Open the terminal
            </button>
          </>
        ) : (
          <>
            <p>The container is off, so nothing is being sent.</p>
            <button
              type="button"
              className="pbtn pbtn-primary"
              disabled={startingContainer}
              onClick={onStartContainer}
            >
              {startingContainer ? "Starting…" : "Start container"}
            </button>
          </>
        )}
      </div>
    );
  } else {
    list = (
      <div className="http-empty" role="status">
        <p>
          {http.run && http.typed.trim() === ""
            ? `There are no requests of ${http.run.title}.`
            : "No request matches this filter."}
        </p>
        <button type="button" className="pbtn" onClick={() => clearFilter(engagementId)}>
          Show all requests
        </button>
      </div>
    );
  }

  return (
    <div className="http">
      <KeepingNote engagementId={engagementId} http={http} />
      <div ref={mainRef} className={`http-main ${beside ? "beside" : ""}`}>
        <div ref={listRef} className={`http-left ${selected === null ? "alone" : ""}`}>
          <FilterBar engagementId={engagementId} http={http} runs={runs} />
          <div className="http-count">
            <span>
              {rows === null
                ? ""
                : filtered
                  ? `${formatCount(http.matching)} of ${requestCount(http.total)}`
                  : requestCount(http.total)}
              {http.keeping && http.keeping.bytes > 0 && (
                <span data-tip="Space the traffic takes on this computer">
                  {" "}
                  · {formatSize(http.keeping.bytes)}
                </span>
              )}
            </span>
            <span className="http-gap" />
            {filtered && !nothing && (
              <button
                type="button"
                className="link-btn"
                onClick={() => clearFilter(engagementId)}
              >
                Clear filter
              </button>
            )}
            {http.total > 0 && (
              <MenuButton
                label="More for this list"
                items={[
                  ...(http.run
                    ? [
                        {
                          label: "Clear traffic of this run",
                          icon: <Trash size={15} />,
                          danger: true,
                          onSelect: () => setClearing({ run: http.run }),
                        },
                      ]
                    : []),
                  {
                    label: "Clear all traffic",
                    icon: <Trash size={15} />,
                    danger: true,
                    onSelect: () => setClearing({ run: null }),
                  },
                ]}
              />
            )}
          </div>
          {clearing && (
            <ClearQuestion
              key={clearing.run?.id ?? "all"}
              engagementId={engagementId}
              run={clearing.run}
              losesChanges={hasUnsentChanges(http, clearing.run)}
              onClose={() => setClearing(null)}
            />
          )}
          {picking !== null && (
            <div className="notice http-notice" role="status">
              <div className="notice-sub">
                Choose the answer to compare with #{picking}. It has to be a request that got one.
              </div>
              <button
                type="button"
                className="pbtn"
                onClick={() => stopPicking(engagementId)}
              >
                Cancel
              </button>
            </div>
          )}
          {http.error && (
            <div className="notice notice-err http-notice" role="alert">
              <div className="notice-sub">{http.error}</div>
              <button type="button" className="pbtn" onClick={() => void refresh(engagementId)}>
                Try again
              </button>
            </div>
          )}
          {list}
        </div>

        {comparison ? (
          <Compare
            key={`${comparison.left} ${comparison.right}`}
            engagementId={engagementId}
            comparison={comparison}
          />
        ) : (
          selected !== null && (
            <HttpDetail
              engagementId={engagementId}
              http={http}
              id={selected}
              runs={runTitles}
              containerRunning={containerRunning}
              startingContainer={startingContainer}
              onStartContainer={onStartContainer}
              onAskInChat={onAskInChat}
            />
          )
        )}
      </div>
    </div>
  );
}

function FilterBar({
  engagementId,
  http,
  runs,
}: {
  engagementId: string;
  http: HttpState;
  runs: QueueItem[];
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [focused, setFocused] = useState(false);
  const { typed, run } = http;
  return (
    <div
      className="http-filter"
      onFocus={() => setFocused(true)}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setFocused(false);
      }}
    >
      <div className="http-filter-row">
        <input
          ref={inputRef}
          type="search"
          className="field-in field-mono"
          placeholder="Filter, such as /api status:4xx"
          aria-label="Filter requests"
          spellCheck={false}
          autoCapitalize="off"
          value={typed}
          onChange={(e) => typeFilter(engagementId, e.target.value)}
        />
        <PopoverButton
          text={run?.title ?? "All runs"}
          label="Show the requests of"
          className="model-menu"
        >
          {(close) => (
            <div className="model-menu-list">
              <button
                type="button"
                className="pop-opt"
                aria-pressed={run === null}
                onClick={() => {
                  pickRun(engagementId, null);
                  close();
                }}
              >
                <strong>All runs</strong>
                <span>And everything sent without one</span>
              </button>
              {runs.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className="pop-opt"
                  aria-pressed={run?.id === item.id}
                  onClick={() => {
                    pickRun(engagementId, { id: item.id, title: item.title });
                    close();
                  }}
                >
                  <strong>{item.title}</strong>
                  <span>
                    {item.askedBy === "agent" ? "Agent" : "You"} ·{" "}
                    {isActive(item) ? "now" : clockTime(item.startedAt ?? item.createdAt)}
                  </span>
                </button>
              ))}
            </div>
          )}
        </PopoverButton>
      </div>
      {focused && (
        <div className="http-words" role="group" aria-label="Add to the filter">
          {WORDS.map(({ word, tip }) => (
            <button
              key={word}
              type="button"
              className="link-btn"
              data-tip={tip}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => {
                typeFilter(engagementId, `${typed.trimEnd()} ${word}`.trimStart());
                inputRef.current?.focus();
              }}
            >
              {word}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function ClearQuestion({
  engagementId,
  run,
  losesChanges,
  onClose,
}: {
  engagementId: string;
  run: PickedRun | null;
  losesChanges: boolean;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const handleClear = async () => {
    setBusy(true);
    setError(null);
    try {
      await clearTraffic(engagementId, run);
      onClose();
    } catch (err) {
      setError(toUserError(err, "Could not clear the traffic."));
      setBusy(false);
    }
  };
  return (
    <div className="notice notice-warn http-notice" role="alert">
      <div className="notice-sub">
        {error ??
          [
            run
              ? `This deletes all requests of ${run.title} and their answers.`
              : "This deletes all requests of this engagement and their answers.",
            losesChanges ? "Changes you haven’t sent go, too." : null,
            "It can’t be undone.",
          ]
            .filter(Boolean)
            .join(" ")}
      </div>
      <div className="row-acts">
        <button
          type="button"
          className="pbtn pbtn-danger"
          disabled={busy}
          onClick={() => void handleClear()}
        >
          <Trash size={14} />
          {busy ? "Clearing…" : "Clear traffic"}
        </button>
        <IconButton label="Keep it" autoFocus disabled={busy} onClick={onClose}>
          <X size={15} />
        </IconButton>
      </div>
    </div>
  );
}

/** Says when traffic isn't being saved, and what helps. */
function KeepingNote({ engagementId, http }: { engagementId: string; http: HttpState }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const state = http.keeping?.state;
  if (state !== "locked" && state !== "failing") return null;

  const handleUnlock = async () => {
    setBusy(true);
    setError(null);
    try {
      await unlockTraffic(engagementId);
    } catch (err) {
      setError(toUserError(err, "Your computer’s key store is still locked."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="http-keeping" role="status">
      <span>
        {error ??
          (state === "locked"
            ? "Traffic is only here until Rift closes, because your computer’s key store is locked."
            : "Saving traffic has stopped. The disk may be full. Requests still go out.")}
      </span>
      <button
        type="button"
        className="pbtn"
        disabled={busy}
        onClick={() =>
          state === "locked" ? void handleUnlock() : void loadKeeping(engagementId)
        }
      >
        {state === "locked" ? (busy ? "Unlocking…" : "Unlock") : "Check again"}
      </button>
    </div>
  );
}
