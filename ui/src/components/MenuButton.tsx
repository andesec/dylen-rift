import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { DotsThree } from "@phosphor-icons/react";
import { placeNear } from "../lib/placeNear";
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

  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    const onPointer = (e: PointerEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) close();
    };
    const onScroll = (e: Event) => {
      if (!menuRef.current?.contains(e.target as Node)) close();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      close();
      wrapRef.current?.querySelector("button")?.focus();
    };
    document.addEventListener("pointerdown", onPointer);
    document.addEventListener("scroll", onScroll, true);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("pointerdown", onPointer);
      document.removeEventListener("scroll", onScroll, true);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", close);
    };
  }, [open]);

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
