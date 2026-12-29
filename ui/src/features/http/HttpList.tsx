import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ArrowUp, Heartbeat, PencilSimple, Robot, TerminalWindow, User } from "@phosphor-icons/react";
import type { HttpRow, TrafficSource } from "../../lib/types";
import { endingOf, formatCount, formatSize, hostOf, wasStopped } from "../../lib/webFormat";
import {
  closeMessage,
  compareAnswers,
  loadMore,
  openMessage,
  scrollPlace,
  setScrollPlace,
  stopPicking,
} from "./httpStore";
import { beginning, marked } from "./VisibleText";

/** The height of `.hrow`. Every row has it, so the place of each is known without drawing it. */
const ROW = 28;
const SPARE = 10;
/** Older ones are loaded when fewer rows than this are left below. */
const LOAD_AHEAD = 40;
const LONGEST_PATH = 300;

const SOURCES: Record<TrafficSource, { label: string; Icon: typeof User }> = {
  you: { label: "A run you started", Icon: User },
  agent: { label: "The agent", Icon: Robot },
  shell: { label: "Your shell", Icon: TerminalWindow },
  editor: { label: "Sent by you from here", Icon: PencilSimple },
  rift: { label: "Rift, checking the target", Icon: Heartbeat },
};

interface HttpListProps {
  engagementId: string;
  rows: HttpRow[];
  /** Changes when the list starts over. */
  revision: number;
  matching: number;
  waiting: number;
  end: boolean;
  loadingMore: boolean;
  moreError: string | null;
  selected: number | null;
  picking: number | null;
  roomy: boolean;
}

/** All requests, newest first. Only the rows in sight are drawn. */
export const HttpList = memo(function HttpList({
  engagementId,
  rows,
  revision,
  matching,
  waiting,
  end,
  loadingMore,
  moreError,
  selected,
  picking,
  roomy,
}: HttpListProps) {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const spaceRef = useRef<HTMLDivElement | null>(null);
  const drawnRef = useRef<HTMLDivElement | null>(null);
  const [range, setRange] = useState({ first: 0, count: 4 * SPARE });
  // While picking, the arrow keys move this instead of opening every row on the way.
  const [cursor, setCursor] = useState<number | null>(null);
  useEffect(() => setCursor(null), [picking]);
  const at = picking === null ? selected : (cursor ?? selected);
  const index = useMemo(() => rows.findIndex((row) => row.id === at), [rows, at]);

  const look = useCallback(() => {
    const box = boxRef.current;
    if (!box) return;
    // In steps, so not every pixel of scrolling draws the rows again.
    const step = Math.floor(box.scrollTop / ROW / SPARE) * SPARE;
    const first = Math.max(0, step - SPARE);
    const count = Math.ceil(box.clientHeight / ROW) + 3 * SPARE;
    setRange((prev) => (prev.first === first && prev.count === count ? prev : { first, count }));
    const below = box.scrollHeight - box.scrollTop - box.clientHeight;
    if (below < LOAD_AHEAD * ROW) void loadMore(engagementId);
  }, [engagementId]);

  useLayoutEffect(() => {
    if (spaceRef.current) spaceRef.current.style.height = `${rows.length * ROW}px`;
  }, [rows.length]);
  useLayoutEffect(() => {
    if (drawnRef.current) drawnRef.current.style.transform = `translateY(${range.first * ROW}px)`;
  }, [range.first]);
  // Where it was scrolled to before, or the top after the filter changed.
  useLayoutEffect(() => {
    if (boxRef.current) boxRef.current.scrollTop = scrollPlace(engagementId);
  }, [engagementId, revision]);
  useEffect(look, [look, rows, revision]);

  const indexRef = useRef(index);
  indexRef.current = index;
  const keepInSight = useCallback((from: number, to: number) => {
    const box = boxRef.current;
    const top = indexRef.current * ROW;
    // Only a row that was in sight between these heights has to stay there.
    if (!box || top < 0 || top < box.scrollTop + from || top >= box.scrollTop + to) return;
    box.scrollTop = Math.max(0, top + ROW - box.clientHeight);
  }, []);

  // Opening a request takes some of the height. The row that was clicked stays in sight.
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    let height = box.clientHeight;
    const observer = new ResizeObserver(() => {
      keepInSight(box.clientHeight - ROW + 1, height);
      height = box.clientHeight;
      look();
    });
    observer.observe(box);
    return () => observer.disconnect();
  }, [keepInSight, look]);

  // Follows the arrow keys and jumps, but not rows that come in above.
  const seen = useRef(at);
  useLayoutEffect(() => {
    const box = boxRef.current;
    if (seen.current === at) return;
    seen.current = at;
    if (!box || index === -1) return;
    const top = index * ROW;
    if (top < box.scrollTop) box.scrollTop = top;
    else if (top + ROW > box.scrollTop + box.clientHeight) {
      box.scrollTop = top + ROW - box.clientHeight;
    }
  }, [at, index]);

  const choose = (row: HttpRow) => {
    if (picking === null) openMessage(engagementId, row.id);
    else if (row.outcome === "answered" && row.id !== picking) {
      void compareAnswers(engagementId, picking, row.id);
    } else setCursor(row.id);
  };

  const handleKey = (e: React.KeyboardEvent) => {
    const box = boxRef.current;
    if (!box || rows.length === 0 || e.metaKey || e.ctrlKey || e.altKey) return;
    const page = Math.max(1, Math.floor(box.clientHeight / ROW) - 1);
    const from = index === -1 ? Math.ceil(box.scrollTop / ROW) : index;
    let to: number;
    switch (e.key) {
      case "ArrowDown":
        to = index === -1 ? from : from + 1;
        break;
      case "ArrowUp":
        to = index === -1 ? from : from - 1;
        break;
      case "PageDown":
        to = from + page;
        break;
      case "PageUp":
        to = from - page;
        break;
      case "Home":
        to = 0;
        break;
      case "End":
        to = rows.length - 1;
        break;
      case "Enter":
        if (index !== -1) choose(rows[index]);
        return;
      case "Escape":
        if (picking !== null) stopPicking(engagementId);
        else closeMessage(engagementId);
        return;
      default:
        return;
    }
    e.preventDefault();
    const row = rows[Math.max(0, Math.min(rows.length - 1, to))];
    if (picking === null) openMessage(engagementId, row.id);
    else setCursor(row.id);
  };

  const drawn = rows.slice(range.first, range.first + range.count);
  return (
    <div className={`http-list ${roomy ? "roomy" : ""}`}>
      <div className="hrow hrow-head" aria-hidden="true">
        <span />
        {roomy && <span>No.</span>}
        <span>Method</span>
        <span>Host</span>
        <span>Path</span>
        <span className="num">Code</span>
        <span className="num">Size</span>
        {roomy && <span className="num">Time</span>}
      </div>
      <div className="http-rows-wrap">
        {waiting > 0 && (
          <button
            type="button"
            className="pbtn pbtn-primary http-new"
            onClick={() => {
              if (boxRef.current) boxRef.current.scrollTop = 0;
            }}
          >
            <ArrowUp size={12} />
            {formatCount(waiting)} new
          </button>
        )}
        <span className="sr-only" role="status">
          {waiting > 0 ? "New requests came in above" : ""}
        </span>
        <div
          ref={boxRef}
          className="http-rows"
          role="listbox"
          aria-label={picking === null ? "Requests" : "Choose an answer to compare"}
          tabIndex={0}
          aria-activedescendant={
            index >= range.first && index < range.first + drawn.length ? `http-row-${at}` : undefined
          }
          onKeyDown={handleKey}
          onScroll={(e) => {
            setScrollPlace(engagementId, e.currentTarget.scrollTop);
            look();
          }}
        >
          <div ref={spaceRef} className="http-space" role="presentation">
            <div ref={drawnRef} role="presentation">
              {drawn.map((row, offset) => (
                <Row
                  key={row.id}
                  row={row}
                  isSelected={row.id === selected}
                  isAt={row.id === at}
                  position={range.first + offset + 1}
                  matching={matching}
                  roomy={roomy}
                  onChoose={() => choose(row)}
                />
              ))}
            </div>
          </div>
          {!end && (
            <div className="http-more" role={moreError ? "alert" : undefined}>
              {moreError ? (
                <>
                  {moreError}
                  <button
                    type="button"
                    className="link-btn"
                    onClick={() => void loadMore(engagementId, true)}
                  >
                    Try again
                  </button>
                </>
              ) : (
                loadingMore && "Loading older requests…"
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
});

function Row({
  row,
  isSelected,
  isAt,
  position,
  matching,
  roomy,
  onChoose,
}: {
  row: HttpRow;
  isSelected: boolean;
  isAt: boolean;
  position: number;
  matching: number;
  roomy: boolean;
  onChoose: () => void;
}) {
  const { label, Icon } = SOURCES[row.source];
  const host = hostOf(row);
  const ending = endingOf(row);
  const path =
    row.method === null
      ? "Not web traffic"
      : beginning(row.path, LONGEST_PATH) + (row.hasQuery ? "?…" : "");
  const time = new Date(row.at).toLocaleTimeString([], { hour12: false });
  return (
    <div
      id={`http-row-${row.id}`}
      role="option"
      aria-selected={isSelected}
      aria-posinset={position}
      aria-setsize={matching}
      aria-label={[
        `Number ${row.id}`,
        `${row.method ?? "Connection"} ${host} ${path}`,
        ending,
        row.outcome === "answered" ? formatSize(row.size) : null,
        label,
      ]
        .filter(Boolean)
        .join(", ")}
      className={`hrow ${isSelected ? "sel" : ""} ${isAt ? "at" : ""}`}
      onClick={onChoose}
    >
      <span className="hrow-source" data-tip={label}>
        <Icon size={13} />
      </span>
      {roomy && <span className="hrow-dim">#{row.id}</span>}
      <span>{row.method === null ? "–" : marked(beginning(row.method, 20))}</span>
      <span className="hrow-host">{marked(beginning(host, LONGEST_PATH))}</span>
      <span className={row.method === null ? "hrow-dim" : ""}>{marked(path)}</span>
      {row.outcome === "answered" ? (
        <>
          <span className="num" data-tip={row.status === null ? ending : undefined}>
            {row.status ?? "–"}
          </span>
          <span className="num">{formatSize(row.size)}</span>
        </>
      ) : (
        <span
          className={`hrow-ending ${wasStopped(row) ? "blocked" : ""}`}
          data-tip={row.note ?? undefined}
        >
          {ending}
        </span>
      )}
      {roomy && <span className="num hrow-dim">{time}</span>}
    </div>
  );
}
