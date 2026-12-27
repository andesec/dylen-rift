import { useCallback, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { DotsThree } from "@phosphor-icons/react";
import { placeNear } from "../lib/placeNear";
import { useDismiss } from "../lib/useDismiss";
import { IconButton } from "./IconButton";

export interface MenuItem {
  label: string;
  icon: ReactNode;
  /** Red, for something that removes data. */
  danger?: boolean;
  onSelect: () => void;
}

/** A ⋯ button with a short list of less common actions for one row. */
export function MenuButton({ label, items }: { label: string; items: MenuItem[] }) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useLayoutEffect(() => {
    if (!open || !menuRef.current || !wrapRef.current) return;
    placeNear(menuRef.current, wrapRef.current, "end", 4);
    menuRef.current.querySelector("button")?.focus();
  }, [open]);

  const close = useCallback(() => setOpen(false), []);
  useDismiss(open, wrapRef, menuRef, close);

  return (
    <span
      ref={wrapRef}
      className="menu-wrap"
      onBlur={(e) => {
        // Tabbing away closes it. A click gives no related target and is handled above.
        const next = e.relatedTarget;
        if (next && !wrapRef.current?.contains(next)) setOpen(false);
      }}
    >
      <IconButton label={label} aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <DotsThree size={16} weight="bold" />
      </IconButton>
      {open && (
        <div ref={menuRef} className="menu" role="group" aria-label={label}>
          {items.map((item) => (
            <button
              key={item.label}
              type="button"
              className={`menu-item ${item.danger ? "danger" : ""}`}
              onClick={() => {
                setOpen(false);
                wrapRef.current?.querySelector("button")?.focus();
                item.onSelect();
              }}
            >
              {item.icon}
              {item.label}
            </button>
          ))}
        </div>
      )}
    </span>
  );
}
