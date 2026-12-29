import { memo, useMemo, useState, type ReactNode } from "react";
import { formatCount } from "../../lib/webFormat";

/**
 * Characters that can't be seen or that change the direction of what follows. A target can use them
 * to make text look like something else, so they are shown as marks and have no effect.
 */
const HIDDEN =
  "[\\u0000-\\u0008\\u000B-\\u001F\\u007F-\\u009F\\u00AD\\u034F\\u061C\\u115F\\u1160\\u17B4\\u17B5" +
  "\\u180B-\\u180F\\u200B-\\u200F\\u2028-\\u202E\\u2060-\\u206F\\u3164\\uFE00-\\uFE0E\\uFEFF\\uFFA0" +
  "\\uFFF0-\\uFFFB\\u{E0000}-\\u{E0FFF}]";
const ANY_HIDDEN = new RegExp(HIDDEN, "u");
const EACH_HIDDEN = new RegExp(HIDDEN, "gu");
const HIDDEN_RUN = new RegExp(`(${HIDDEN})\\1*`, "gu");

const NAMES: Record<string, string> = {
  "\u0000": "Null character",
  "\r": "Carriage return",
  "\u001B": "Escape character",
  "\u00AD": "Soft hyphen",
  "\u200B": "Zero-width space",
  "\u200C": "Zero-width non-joiner",
  "\u200D": "Zero-width joiner",
  "\u200E": "Left-to-right mark",
  "\u200F": "Right-to-left mark",
  "\u202A": "Left-to-right embedding",
  "\u202B": "Right-to-left embedding",
  "\u202C": "End of a direction change",
  "\u202D": "Left-to-right override",
  "\u202E": "Right-to-left override: reverses the text after it",
  "\u2066": "Left-to-right isolate",
  "\u2067": "Right-to-left isolate",
  "\u2068": "Isolate",
  "\u2069": "End of an isolate",
  "\uFEFF": "Byte order mark",
};

/** Text with its hidden characters shown as marks. */
export function marked(text: string): ReactNode {
  if (!ANY_HIDDEN.test(text)) return text;
  const parts: ReactNode[] = [];
  let at = 0;
  for (const match of text.matchAll(HIDDEN_RUN)) {
    const char = match[1];
    const count = match[0].length / char.length;
    const code = (char.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0");
    parts.push(
      text.slice(at, match.index),
      <span key={match.index} className="ivc" data-tip={NAMES[char] ?? "Invisible character"}>
        U+{code}
        {count > 1 && ` ×${formatCount(count)}`}
      </span>,
    );
    at = match.index + match[0].length;
  }
  parts.push(text.slice(at));
  return parts;
}

/** How many hidden characters there are, and the line of the first one. For text being edited. */
export function findHidden(text: string): { count: number; line: number } | null {
  const first = text.search(ANY_HIDDEN);
  if (first === -1) return null;
  return {
    count: text.match(EACH_HIDDEN)?.length ?? 0,
    line: text.slice(0, first).split("\n").length,
  };
}

/** The beginning of a text, without splitting a character in two. */
export function beginning(text: string, length: number): string {
  if (text.length <= length) return text;
  const last = text.charCodeAt(length - 1);
  return text.slice(0, last >= 0xd800 && last <= 0xdbff ? length - 1 : length);
}

const FIRST_LOOK = 50_000;
const MORE = 200_000;
const BLOCK = 8_000;

/** Pieces that are laid out one by one, cut at line ends where there are any. */
function blocksOf(text: string): string[] {
  const blocks: string[] = [];
  let at = 0;
  while (at < text.length) {
    let block = beginning(text.slice(at, at + BLOCK + 1), BLOCK);
    let next = at + block.length;
    if (next < text.length) {
      const lineEnd = block.lastIndexOf("\n");
      if (lineEnd !== -1) {
        block = block.slice(0, lineEnd);
        next = at + lineEnd + 1;
      }
    }
    // An empty line at the end of a block has no height of its own.
    blocks.push(block === "" || block.endsWith("\n") ? `${block}\n` : block);
    at = next;
  }
  return blocks;
}

const Block = memo(function Block({ text }: { text: string }) {
  return <div className="txt-block">{marked(text)}</div>;
});

/**
 * Text from a target, never rendered as anything else. A long one is shown in steps, so a line with
 * a million characters doesn't stop the window. Use a `key` that changes with the text.
 */
export function VisibleText({ text, className = "" }: { text: string; className?: string }) {
  const [length, setLength] = useState(FIRST_LOOK);
  const clean = useMemo(() => text.replace(/\r\n/g, "\n"), [text]);
  const blocks = useMemo(() => blocksOf(beginning(clean, length)), [clean, length]);
  const left = clean.length - length;
  return (
    <div className={`txt ${className}`}>
      {blocks.map((block, index) => (
        <Block key={index} text={block} />
      ))}
      {left > 0 && (
        <button type="button" className="link-btn" onClick={() => setLength(length + MORE)}>
          Show more ({formatCount(left)} characters left)
        </button>
      )}
    </div>
  );
}
