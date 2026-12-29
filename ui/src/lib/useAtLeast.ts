import { useCallback, useState } from "react";

/**
 * Whether an element is at least this wide. Put the returned ref on it. For layouts that depend on
 * the pane and not on the window; container queries would misplace menus inside the element.
 */
export function useAtLeast(
  px: number,
): [(el: HTMLElement | null) => (() => void) | undefined, boolean] {
  const [is, setIs] = useState(false);
  const ref = useCallback(
    (el: HTMLElement | null) => {
      if (!el) return undefined;
      const read = () => setIs(el.clientWidth >= px);
      read();
      const observer = new ResizeObserver(read);
      observer.observe(el);
      return () => observer.disconnect();
    },
    [px],
  );
  return [ref, is];
}
