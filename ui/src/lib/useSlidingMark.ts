import { useLayoutEffect, useRef } from "react";

/**
 * Keeps one marker under the active option of a picker or tab strip, so changing the
 * choice slides it there instead of making it jump. The active option carries `active`.
 */
export function useSlidingMark<T extends HTMLElement>(activeKey: string) {
  const groupRef = useRef<T | null>(null);
  const markRef = useRef<HTMLSpanElement | null>(null);

  useLayoutEffect(() => {
    const group = groupRef.current;
    const mark = markRef.current;
    if (!group || !mark) return;

    const place = () => {
      const active = group.querySelector<HTMLElement>(":scope > .active");
      mark.hidden = !active;
      if (!active) return;
      mark.style.width = `${active.offsetWidth}px`;
      mark.style.transform = `translateX(${active.offsetLeft}px)`;
    };
    place();
    // Only slide from here on: the first position should simply be there.
    const frame = requestAnimationFrame(() => mark.classList.add("ready"));
    // Labels can change width, for example when a count goes up.
    const observer = new ResizeObserver(place);
    for (const option of group.querySelectorAll("button")) observer.observe(option);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [activeKey]);

  return { groupRef, markRef };
}
