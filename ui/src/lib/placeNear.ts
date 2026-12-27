const EDGE = 8;

/**
 * Positions a `position: fixed` element beside its anchor, flipping above it and
 * staying inside the window when there is no room below.
 */
export function placeNear(
  el: HTMLElement,
  anchor: Element,
  align: "center" | "end" | "start",
  gap: number,
): void {
  const a = anchor.getBoundingClientRect();
  const box = el.getBoundingClientRect();
  const wanted =
    align === "center"
      ? a.left + a.width / 2 - box.width / 2
      : align === "end"
        ? a.right - box.width
        : a.left;
  const left = Math.max(EDGE, Math.min(window.innerWidth - box.width - EDGE, wanted));
  const fitsBelow = a.bottom + gap + box.height < window.innerHeight;
  const top = fitsBelow ? a.bottom + gap : Math.max(EDGE, a.top - box.height - gap);
  el.style.left = `${left}px`;
  el.style.top = `${top}px`;
}
