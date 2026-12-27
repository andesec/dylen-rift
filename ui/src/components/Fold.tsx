import { useState, type ReactNode } from "react";
import { CaretRight } from "@phosphor-icons/react";

interface FoldProps {
  title: string;
  meta: ReactNode;
  defaultOpen?: boolean;
  children: ReactNode;
}

/** A collapsible group. Its content only animates when the user opens it, not on page load. */
export function Fold({ title, meta, defaultOpen = false, children }: FoldProps) {
  const [touched, setTouched] = useState(false);
  const [open, setOpen] = useState(defaultOpen);
  return (
    <details
      className={`fold ${touched ? "touched" : ""}`}
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary onClick={() => setTouched(true)}>
        <span className="fold-name">
          <CaretRight size={13} />
          {title}
        </span>
        <span>{meta}</span>
      </summary>
      <div className="fold-body">{children}</div>
    </details>
  );
}
