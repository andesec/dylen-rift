import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { placeNear } from "../lib/placeNear";

/**
 * One tooltip for the whole window. Any element with `data-tip` shows it on hover
 * and on keyboard focus, so icon-only controls are never a guess.
 */
export function TooltipLayer() {
  const [target, setTarget] = useState<{ el: Element; text: string } | null>(null);
  const tipRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const find = (node: EventTarget | null) => {
      const el = node instanceof Element ? node.closest("[data-tip]") : null;
      const text = el?.getAttribute("data-tip");
      return el && text ? { el, text } : null;
    };
    const onOver = (e: MouseEvent) => setTarget(find(e.target));
    const onFocus = (e: FocusEvent) => {
      const next = find(e.target);
      if (next?.el.matches(":focus-visible")) setTarget(next);
    };
    const hide = () => setTarget(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") hide();
    };

    document.addEventListener("mouseover", onOver);
    document.addEventListener("focusin", onFocus);
    document.addEventListener("focusout", hide);
    document.addEventListener("click", hide);
    document.addEventListener("scroll", hide, true);
    document.addEventListener("keydown", onKey);
    document.documentElement.addEventListener("mouseleave", hide);
    return () => {
      document.removeEventListener("mouseover", onOver);
      document.removeEventListener("focusin", onFocus);
      document.removeEventListener("focusout", hide);
      document.removeEventListener("click", hide);
      document.removeEventListener("scroll", hide, true);
      document.removeEventListener("keydown", onKey);
      document.documentElement.removeEventListener("mouseleave", hide);
    };
  }, []);

  useLayoutEffect(() => {
    if (target && tipRef.current) placeNear(tipRef.current, target.el, "center", 6);
  }, [target]);

  if (!target) return null;
  return (
    <div ref={tipRef} className="tip" aria-hidden="true">
      {target.text}
    </div>
  );
}
