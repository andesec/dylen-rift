import { useCallback, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { CaretDown } from "@phosphor-icons/react";
import { placeNear } from "../lib/placeNear";
import { useDismiss } from "../lib/useDismiss";

interface PopoverButtonProps {
  /** The current choice, shown on the button. */
  text: string;
  /** What it chooses. Read out, and shown as the tooltip. */
  label: string;
  className?: string;
  /** Gets a function that closes the popover. */
  children: (close: () => void) => ReactNode;
}

/** A quiet text button that shows a choice and opens a popover to change it. */
export function PopoverButton({ text, label, className = "", children }: PopoverButtonProps) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const close = useCallback(() => setOpen(false), []);
  useDismiss(open, wrapRef, menuRef, close);

  // What is inside can still load and grow, so it is placed again whenever its size changes.
  useLayoutEffect(() => {
    const menu = menuRef.current;
    const wrap = wrapRef.current;
    if (!open || !menu || !wrap) return;
    const place = () => placeNear(menu, wrap, "end", 6);
    place();
    const observer = new ResizeObserver(place);
    observer.observe(menu);
    return () => observer.disconnect();
  }, [open]);

  return (
    <span ref={wrapRef} className="menu-wrap">
      <button
        type="button"
        className="c-meta"
        aria-label={`${label}: ${text}`}
        aria-expanded={open}
        data-tip={open ? undefined : label}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="c-meta-text">{text}</span>
        <CaretDown size={11} />
      </button>
      {open && (
        <div ref={menuRef} className={`menu ${className}`} role="group" aria-label={label}>
          {children(close)}
        </div>
      )}
    </span>
  );
}
