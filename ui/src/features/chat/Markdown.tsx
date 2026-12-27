import { memo } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { Copy } from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { api } from "../../lib/api";

const PLUGINS = [remarkGfm];
const SHOWN_ADDRESS = 80;

function textOf(node: unknown): string {
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (node && typeof node === "object" && "props" in node) {
    return textOf((node as { props: { children?: unknown } }).props.children);
  }
  return "";
}

/**
 * What a model writes can be steered by a target, and an address can carry data to whoever owns it.
 * So pictures are never loaded, and a link shows where it goes and only opens on a click.
 */
const COMPONENTS: Components = {
  img: ({ alt, src }) => (
    <span className="md-note">
      [Picture not loaded{alt ? `: ${alt}` : ""}
      {typeof src === "string" && src ? `, ${src.slice(0, SHOWN_ADDRESS)}` : ""}]
    </span>
  ),
  a: ({ href, children }) => {
    if (!href || !/^https?:\/\//i.test(href)) return <>{children}</>;
    const short = href.length > SHOWN_ADDRESS ? `${href.slice(0, SHOWN_ADDRESS)}…` : href;
    return (
      <>
        <button
          type="button"
          className="md-link"
          data-tip={`Open ${href}`}
          onClick={() =>
            void api.openLink(href).catch((err) => console.error("[Dylen Rift] open link", err))
          }
        >
          {children}
        </button>
        {textOf(children) !== href && <span className="md-note"> ({short})</span>}
      </>
    );
  },
  pre: ({ children }) => (
    <div className="md-code">
      <pre>{children}</pre>
      <IconButton
        label="Copy code"
        onClick={() => void navigator.clipboard.writeText(textOf(children).trimEnd())}
      >
        <Copy size={14} />
      </IconButton>
    </div>
  ),
};

/** Shows a model's answer. HTML in it stays text. */
export const Markdown = memo(function Markdown({ text }: { text: string }) {
  return (
    <div className="md">
      <ReactMarkdown remarkPlugins={PLUGINS} components={COMPONENTS}>
        {text}
      </ReactMarkdown>
    </div>
  );
});
