import { useMemo, useState } from "react";
import { ArrowsLeftRight, X } from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import type { ComparedPart, HttpComparison } from "../../lib/types";
import { endingOf, formatCount, formatSize } from "../../lib/webFormat";
import { useAtLeast } from "../../lib/useAtLeast";
import {
  closeComparison,
  compareAnswers,
  openMessage,
  startPicking,
  type Comparison,
} from "./httpStore";
import { beginning, marked } from "./VisibleText";

type Line = HttpComparison["lines"][number];

/** Equal lines kept around a difference, to see where it is. */
const AROUND = 3;
const FIRST_LINES = 1_000;
const FIRST_CHARS = 2_000;
const MORE_CHARS = 50_000;

type Kind = "same" | "changed" | "left" | "right";
const KINDS: Record<Kind, { sign: string; label: string }> = {
  same: { sign: "", label: "" },
  changed: { sign: "≠", label: "Different" },
  left: { sign: "−", label: "Only on the left" },
  right: { sign: "+", label: "Only on the right" },
};

function kindOf({ left, right }: Line): Kind {
  if (!right) return "left";
  if (!left) return "right";
  return [...left, ...right].some((part) => part.differs) ? "changed" : "same";
}

type Piece = { kind: "line"; line: Line; at: number } | { kind: "fold"; from: number; to: number };

/** The lines, with long equal stretches folded away unless they were opened. */
function piecesOf(lines: Line[], opened: Set<number>): Piece[] {
  const pieces: Piece[] = [];
  const add = (from: number, to: number) => {
    for (let at = from; at < to; at++) pieces.push({ kind: "line", line: lines[at], at });
  };
  let at = 0;
  while (at < lines.length) {
    let next = at;
    while (next < lines.length && kindOf(lines[next]) === "same") next++;
    const from = at === 0 ? 0 : at + AROUND;
    const to = next === lines.length ? next : next - AROUND;
    if (to - from > AROUND && !opened.has(from)) {
      add(at, from);
      pieces.push({ kind: "fold", from, to });
      add(to, next);
    } else {
      add(at, next);
    }
    if (next < lines.length) add(next, next + 1);
    at = next + 1;
  }
  return pieces;
}

/** Two answers next to each other, or below each other when there is little room. */
export function Compare({
  engagementId,
  comparison: { left, right, result, error },
}: {
  engagementId: string;
  comparison: Comparison;
}) {
  const [wideRef, wide] = useAtLeast(560);
  const [opened, setOpened] = useState<Set<number>>(new Set());
  const [shown, setShown] = useState(FIRST_LINES);
  const pieces = useMemo(() => piecesOf(result?.lines ?? [], opened), [result, opened]);
  const different = useMemo(
    () => (result?.lines ?? []).filter((line) => kindOf(line) !== "same").length,
    [result],
  );

  // What wasn't kept could be the same or not.
  const partly =
    result !== null &&
    [result.left, result.right].some(({ answerKept }) =>
      ["like", "left_out", "shortened"].includes(answerKept.kind),
    );
  let summary = "Comparing…";
  if (partly && (result.onlySizes || different === 0)) {
    summary =
      "Rift didn’t keep both answers completely, so it can’t tell whether they are the same.";
  } else if (result?.same) summary = "The contents of both answers are exactly the same.";
  else if (result?.onlySizes) {
    summary =
      "The answers differ. They are too long or not text, so they can’t be shown line by line.";
  } else if (result) {
    summary =
      different === 0
        ? "The answers differ only in ways that don’t show in this form, such as spacing."
        : `${formatCount(different)} ${different === 1 ? "line differs" : "lines differ"}.`;
  }

  return (
    <section className="http-detail" aria-label={`Comparing #${left} with #${right}`}>
      <div className="http-top">
        <strong>
          #{left} and #{right}
        </strong>
        <span className="http-gap" />
        <button
          type="button"
          className="pbtn"
          onClick={() => startPicking(engagementId, right)}
          data-tip={`Pick another answer to compare with #${right}`}
        >
          <ArrowsLeftRight size={13} />
          Compare with another
        </button>
        <IconButton label="Close the comparison" onClick={() => closeComparison(engagementId)}>
          <X size={15} />
        </IconButton>
      </div>

      {error ? (
        <div className="notice notice-err http-notice" role="alert">
          <div className="notice-sub">{error}</div>
          <button
            type="button"
            className="pbtn"
            onClick={() => void compareAnswers(engagementId, left, right)}
          >
            Try again
          </button>
        </div>
      ) : (
        <p className="http-note" role="status">
          {summary}
        </p>
      )}

      {result && (
        <div
          ref={wideRef}
          className={`cmp ${wide ? "wide" : ""}`}
          role="region"
          aria-label="Differences"
          tabIndex={0}
        >
          <div className="cmp-row cmp-head">
            {[result.left, result.right].map((row) => (
              <div key={row.id} className="cmp-side">
                <button
                  type="button"
                  className="link-btn"
                  data-tip="Open this request"
                  onClick={() => openMessage(engagementId, row.id)}
                >
                  #{row.id}
                </button>
                <span>
                  {[endingOf(row), formatSize(row.size), row.loginLabel && `as ${row.loginLabel}`]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </div>
            ))}
          </div>
          {!result.same &&
            pieces.slice(0, shown).map((piece) => {
              if (piece.kind === "fold") {
                return (
                  <button
                    key={`fold-${piece.from}`}
                    type="button"
                    className="link-btn cmp-fold"
                    onClick={() => setOpened(new Set(opened).add(piece.from))}
                  >
                    Show {formatCount(piece.to - piece.from)} equal lines
                  </button>
                );
              }
              const kind = kindOf(piece.line);
              return (
                <div key={piece.at} className={`cmp-row ${kind}`}>
                  <Side parts={piece.line.left} kind={kind} />
                  <Side parts={piece.line.right} kind={kind} />
                </div>
              );
            })}
          {!result.same && pieces.length > shown && (
            <button
              type="button"
              className="link-btn cmp-fold"
              onClick={() => setShown(shown + FIRST_LINES)}
            >
              Show more lines
            </button>
          )}
        </div>
      )}
    </section>
  );
}

function Side({ parts, kind }: { parts: ComparedPart[] | null; kind: Kind }) {
  const [length, setLength] = useState(FIRST_CHARS);
  if (!parts) return <div className="cmp-side none" />;
  const { sign, label } = KINDS[kind];
  let room = length;
  const shown: ComparedPart[] = [];
  for (const part of parts) {
    if (room <= 0) break;
    shown.push({ ...part, text: beginning(part.text, room) });
    room -= part.text.length;
  }
  return (
    <div className="cmp-side">
      <span className="cmp-sign" role={sign ? "img" : undefined} aria-label={label || undefined}>
        {sign}
      </span>
      <span className="cmp-text">
        {shown.map((part, index) =>
          part.differs ? (
            <mark key={index}>{marked(part.text)}</mark>
          ) : (
            <span key={index}>{marked(part.text)}</span>
          ),
        )}
        {room < 0 && (
          <button
            type="button"
            className="link-btn"
            onClick={() => setLength(length + MORE_CHARS)}
          >
            Show more of this line
          </button>
        )}
      </span>
    </div>
  );
}
