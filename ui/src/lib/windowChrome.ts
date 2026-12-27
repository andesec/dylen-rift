import { useEffect, useState, useSyncExternalStore } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";
import type { ResolvedThemeMode } from "./types";

const darkQuery = window.matchMedia("(prefers-color-scheme: dark)");

function subscribeToSystemMode(onChange: () => void) {
  darkQuery.addEventListener("change", onChange);
  return () => darkQuery.removeEventListener("change", onChange);
}

/** The operating system's current appearance, updated live when it changes. */
export function useSystemThemeMode(): ResolvedThemeMode {
  return useSyncExternalStore(subscribeToSystemMode, () =>
    darkQuery.matches ? "dark" : "light",
  );
}

const narrowQuery = window.matchMedia("(max-width: 1200px)");

function subscribeToNarrowWindow(onChange: () => void) {
  narrowQuery.addEventListener("change", onChange);
  return () => narrowQuery.removeEventListener("change", onChange);
}

/** True when the window is too narrow for the full sidebar beside an open terminal. */
export function useNarrowWindow(): boolean {
  return useSyncExternalStore(subscribeToNarrowWindow, () => narrowQuery.matches);
}

const IS_MACOS = navigator.userAgent.includes("Macintosh");

/**
 * True while the macOS window buttons sit on top of the app's titlebar.
 * macOS hides them in full screen; Windows and Linux keep their own title bar.
 */
export function useInsetWindowControls(): boolean {
  const [fullscreen, setFullscreen] = useState(false);

  useEffect(() => {
    if (!IS_MACOS) return;
    let cancelled = false;
    const appWindow = getCurrentWindow();
    const sync = async () => {
      try {
        const next = await appWindow.isFullscreen();
        if (!cancelled) setFullscreen(next);
      } catch (err) {
        console.error("[Dylen Rift] failed to read full screen state", err);
      }
    };
    void sync();
    const unlisten = appWindow.onResized(() => void sync());
    return () => {
      cancelled = true;
      void unlisten.then((stop) => stop());
    };
  }, []);

  return IS_MACOS && !fullscreen;
}
