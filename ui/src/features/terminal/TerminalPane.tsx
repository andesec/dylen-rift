import { useCallback, useEffect, useImperativeHandle, useRef, useState, forwardRef } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import { WebglAddon } from "@xterm/addon-webgl";
import "@xterm/xterm/css/xterm.css";
import {
  ArrowsInSimple,
  ArrowsOutSimple,
  ClockCounterClockwise,
  Pause,
  Play,
  PlugsConnected,
  Plus,
  Prohibit,
  User,
  Wrench,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { api, toUserError } from "../../lib/api";
import type { TerminalCommandBlock, TerminalEventPayload } from "../../lib/types";

interface TabEntry {
  sessionId: string;
  title: string;
  cwd: string;
  interactive: boolean;
  interactiveReason: string;
  paused: boolean;
  exited: boolean;
}

export interface TerminalPaneHandle {
  dispatchCommand: (params: {
    toolId?: string | null;
    command: string;
    secretId?: string | null;
    planCheckId?: string | null;
  }) => Promise<void>;
  showHistoryBlock: (blockId: string) => void;
  ensureActiveSession: () => Promise<string | null>;
}

interface TerminalPaneProps {
  engagementId: string;
  containerRunning: boolean;
  isOpen: boolean;
  /** Changes whenever the theme, light/dark or Monochrome does. */
  themeKey: string;
  onBlockFinished: () => void;
  onClose: () => void;
}

/** The terminal uses the same colors as the rest of the window, read from the active theme. */
function xtermThemeFromTokens() {
  const tokens = getComputedStyle(document.body);
  const color = (name: string) => tokens.getPropertyValue(`--${name}`).trim();
  const ink = color("ink-1");
  const [red, green, yellow, blue, cyan] = [
    color("red"),
    color("ok"),
    color("warn"),
    color("accent"),
    color("accent-hi"),
  ];
  return {
    background: color("bg-1"),
    foreground: ink,
    cursor: color("accent"),
    cursorAccent: color("bg-1"),
    selectionBackground: color("bg-active"),
    black: color("bg-3"),
    red,
    green,
    yellow,
    blue,
    magenta: cyan,
    cyan,
    white: color("ink-2"),
    brightBlack: color("ink-4"),
    brightRed: red,
    brightGreen: green,
    brightYellow: yellow,
    brightBlue: blue,
    brightMagenta: cyan,
    brightCyan: cyan,
    brightWhite: ink,
  };
}

export const TerminalPane = forwardRef<TerminalPaneHandle, TerminalPaneProps>(
  function TerminalPane(
    {
      engagementId,
      containerRunning,
      isOpen,
      themeKey,
      onBlockFinished,
      onClose,
    },
    ref,
  ) {
    const [tabs, setTabs] = useState<TabEntry[]>([]);
    const [activeTabId, setActiveTabId] = useState<string | null>(null);
    const [viewMode, setViewMode] = useState<"live" | "history">("live");
    const [wide, setWide] = useState(false);
    // Slides in when opened, but not when switching to an engagement with it already open.
    const [slides, setSlides] = useState(!isOpen);
    useEffect(() => {
      if (!isOpen) setSlides(true);
    }, [isOpen]);
    const [opening, setOpening] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [historyBlocks, setHistoryBlocks] = useState<TerminalCommandBlock[]>([]);
    const [highlightedBlockId, setHighlightedBlockId] = useState<string | null>(null);
    const [statusToast, setStatusToast] = useState<string | null>(null);

    const mountRefs = useRef<Record<string, HTMLDivElement | null>>({});
    const instancesRef = useRef<
      Record<
        string,
        {
          term: Terminal;
          fit: FitAddon;
          webgl: WebglAddon | null;
        }
      >
    >({});
    const tabCounterRef = useRef(0);
    const aliveRef = useRef(true);

    const loadHistory = useCallback(async () => {
      try {
        const blocks = await api.listTerminalBlocks(engagementId, null, 80);
        setHistoryBlocks(blocks);
      } catch (err) {
        console.error("[Dylen Rift] terminal history fetch error", err);
      }
    }, [engagementId]);

    useEffect(() => {
      void loadHistory();
    }, [loadHistory]);

    // Rendered with `key={engagementId}`: leaving an engagement closes its shells, so none
    // keeps running out of sight and nothing carries over to the next engagement.
    useEffect(() => {
      aliveRef.current = true;
      return () => {
        aliveRef.current = false;
        for (const [sid, inst] of Object.entries(instancesRef.current)) {
          try {
            inst.webgl?.dispose();
          } catch {
            // ignore disposal error on lost GPU context
          }
          inst.term.dispose();
          void api.closeTerminalSession(sid).catch(() => {});
        }
        instancesRef.current = {};
      };
    }, []);

    // Pool a single WebGL context strictly for the currently visible active tab so
    // Linux / Chromebook WebView instances never exhaust WebGL contexts.
    useEffect(() => {
      for (const [sid, inst] of Object.entries(instancesRef.current)) {
        const shouldUseWebgl = isOpen && viewMode === "live" && sid === activeTabId;
        if (shouldUseWebgl && !inst.webgl) {
          try {
            const addon = new WebglAddon();
            addon.onContextLoss(() => {
              addon.dispose();
              if (instancesRef.current[sid]) {
                instancesRef.current[sid].webgl = null;
              }
            });
            inst.term.loadAddon(addon);
            inst.webgl = addon;
          } catch {
            inst.webgl = null;
          }
          requestAnimationFrame(() => {
            try {
              inst.fit.fit();
              void api.resizeTerminal(sid, inst.term.cols, inst.term.rows);
            } catch {
              // ignore resize if hidden
            }
          });
        } else if (!shouldUseWebgl && inst.webgl) {
          try {
            inst.webgl.dispose();
          } catch {
            // ignore
          }
          inst.webgl = null;
        }
      }
    }, [activeTabId, isOpen, viewMode, tabs.length]);

    // Keep open terminals in the active theme's colors.
    useEffect(() => {
      const nextTheme = xtermThemeFromTokens();
      for (const inst of Object.values(instancesRef.current)) {
        inst.term.options.theme = nextTheme;
      }
    }, [themeKey]);

    const fitActive = useCallback(() => {
      if (!isOpen || viewMode !== "live" || !activeTabId) return;
      const inst = instancesRef.current[activeTabId];
      if (!inst) return;
      try {
        inst.fit.fit();
        void api.resizeTerminal(activeTabId, inst.term.cols, inst.term.rows);
      } catch {
        // ignore
      }
    }, [activeTabId, isOpen, viewMode]);

    // Refit when the pane opens, its tab changes, or the window resizes. The wide toggle
    // animates, so that one refits when the pane reaches its new width (onTransitionEnd).
    useEffect(() => {
      const raf = requestAnimationFrame(fitActive);
      window.addEventListener("resize", fitActive);
      return () => {
        cancelAnimationFrame(raf);
        window.removeEventListener("resize", fitActive);
      };
    }, [fitActive]);

    const handlePtyEvent = useCallback(
      (payload: TerminalEventPayload) => {
        const { sessionId, event, assetsIngested } = payload;
        setTabs((prev) =>
          prev.map((tab) => {
            if (tab.sessionId !== sessionId) return tab;
            switch (event.event) {
              case "ready":
                return { ...tab, cwd: event.cwd };
              case "cwd_changed":
                return { ...tab, cwd: event.cwd };
              case "interactive_changed":
                return {
                  ...tab,
                  interactive: event.interactive,
                  interactiveReason: event.reason,
                };
              case "paused_changed":
                return { ...tab, paused: event.paused };
              case "exited":
                return { ...tab, exited: true };
              default:
                return tab;
            }
          }),
        );
        if (event.event === "block_finished") {
          void loadHistory();
          onBlockFinished();
          if (assetsIngested && assetsIngested > 0) {
            setStatusToast(`Added or updated ${assetsIngested} ${assetsIngested === 1 ? "item" : "items"} in Files & logins.`);
          }
        } else if (event.event === "exited") {
          onBlockFinished();
        } else if (event.event === "error") {
          setError(event.message);
        }
      },
      [loadHistory, onBlockFinished],
    );

    const openNewTab = useCallback(async (): Promise<string | null> => {
      if (!containerRunning) {
        setError("Start the engagement container first to open a Shared Terminal.");
        return null;
      }
      setOpening(true);
      setError(null);
      try {
        tabCounterRef.current += 1;
        const title = `Shell ${tabCounterRef.current}`;

        const pendingBuffer: Uint8Array[] = [];
        let assignedSessionId: string | null = null;

        const record = await api.openTerminalSession({
          engagementId,
          title,
          cols: 100,
          rows: 30,
          onRawBytes: (bytes) => {
            if (assignedSessionId && instancesRef.current[assignedSessionId]) {
              instancesRef.current[assignedSessionId].term.write(bytes);
            } else {
              pendingBuffer.push(bytes);
            }
          },
          onEvent: handlePtyEvent,
        });

        // The user may have moved to another engagement while the shell was opening.
        if (!aliveRef.current) {
          void api.closeTerminalSession(record.id).catch(() => {});
          return null;
        }

        assignedSessionId = record.id;

        setTabs((prev) => [
          ...prev,
          {
            sessionId: record.id,
            title: record.title,
            cwd: "",
            interactive: false,
            interactiveReason: "Shell prompt ready",
            paused: false,
            exited: false,
          },
        ]);
        setActiveTabId(record.id);
        setViewMode("live");

        // Initialize xterm once its container element mounts on next frame.
        requestAnimationFrame(() => {
          if (!aliveRef.current) {
            void api.closeTerminalSession(record.id).catch(() => {});
            return;
          }
          const el = mountRefs.current[record.id];
          if (!el || instancesRef.current[record.id]) return;

          const term = new Terminal({
            fontFamily:
              'ui-monospace, "JetBrains Mono", "SFMono-Regular", Menlo, Consolas, monospace',
            fontSize: 12.5,
            cursorBlink: true,
            scrollback: 10000,
            // Programs may pick colors that are hard to read on some themes; xterm corrects them.
            minimumContrastRatio: 4.5,
            theme: xtermThemeFromTokens(),
          });
          const fit = new FitAddon();
          term.loadAddon(fit);
          term.open(el);
          fit.fit();

          term.onData((data: string) => {
            void api.sendTerminalInput(record.id, data);
          });

          instancesRef.current[record.id] = { term, fit, webgl: null };
          for (const chunk of pendingBuffer) {
            term.write(chunk);
          }
          void api.resizeTerminal(record.id, term.cols, term.rows);
          term.focus();
        });

        return record.id;
      } catch (err) {
        setError(toUserError(err, "Could not open a Shared Terminal tab."));
        return null;
      } finally {
        setOpening(false);
      }
    }, [containerRunning, engagementId, handlePtyEvent]);

    const closeTab = async (sessionId: string) => {
      const inst = instancesRef.current[sessionId];
      if (inst) {
        try {
          inst.webgl?.dispose();
        } catch {
          // ignore
        }
        inst.term.dispose();
        delete instancesRef.current[sessionId];
      }
      setTabs((prev) => {
        const remaining = prev.filter((t) => t.sessionId !== sessionId);
        if (activeTabId === sessionId) {
          setActiveTabId(remaining[remaining.length - 1]?.sessionId ?? null);
        }
        return remaining;
      });
      await api.closeTerminalSession(sessionId).catch(() => {});
    };

    useImperativeHandle(
      ref,
      () => ({
        ensureActiveSession: async () => {
          if (activeTabId && tabs.some((t) => t.sessionId === activeTabId && !t.exited)) {
            return activeTabId;
          }
          return openNewTab();
        },
        dispatchCommand: async ({ toolId, command, secretId, planCheckId }) => {
          const targetSession =
            activeTabId && tabs.some((t) => t.sessionId === activeTabId && !t.exited)
              ? activeTabId
              : await openNewTab();
          if (!targetSession) return;
          setViewMode("live");
          setError(null);
          try {
            await api.runDispatchInTerminal({
              engagementId,
              sessionId: targetSession,
              toolId,
              command,
              secretId,
              planCheckId,
            });
          } catch (err) {
            setError(toUserError(err, "Could not run command in Shared Terminal."));
          }
        },
        showHistoryBlock: (blockId: string) => {
          setHighlightedBlockId(blockId);
          setViewMode("history");
          void loadHistory();
        },
      }),
      [activeTabId, engagementId, loadHistory, openNewTab, tabs],
    );

    const activeTab = tabs.find((t) => t.sessionId === activeTabId) ?? null;

    const ownerState = activeTab?.paused
      ? { label: "Paused", icon: <Pause size={13} /> }
      : activeTab?.exited
        ? { label: "Disconnected", icon: <Prohibit size={13} /> }
        : activeTab?.interactive
          ? { label: "Interactive stream", icon: <PlugsConnected size={13} /> }
          : { label: "Human-owned", icon: <User size={13} /> };

    return (
      <aside
        className={`terminal-pane ${wide ? "wide" : ""} ${slides ? "slides" : ""} ${isOpen ? "" : "closed"}`}
        aria-label="Shared Terminal"
        aria-hidden={!isOpen}
        onTransitionEnd={(e) => {
          if (e.target === e.currentTarget && e.propertyName === "width") fitActive();
        }}
      >
        <div className="term-header">
          <div className="term-tabs">
            {tabs.map((tab) => (
              <div
                key={tab.sessionId}
                className={`term-tab ${viewMode === "live" && activeTabId === tab.sessionId ? "active" : ""}`}
              >
                <button
                  type="button"
                  className="term-tab-name"
                  onClick={() => {
                    setActiveTabId(tab.sessionId);
                    setViewMode("live");
                  }}
                >
                  {tab.title}
                </button>
                <button
                  type="button"
                  className="term-tab-close"
                  aria-label={`Close ${tab.title}`}
                  data-tip="Close tab"
                  onClick={() => void closeTab(tab.sessionId)}
                >
                  ×
                </button>
              </div>
            ))}

            <IconButton
              label="New terminal tab"
              disabled={opening || !containerRunning}
              onClick={() => void openNewTab()}
            >
              <Plus size={14} />
            </IconButton>
          </div>

          <div className="term-actions">
            <IconButton
              label="Saved commands (secrets removed)"
              active={viewMode === "history"}
              aria-pressed={viewMode === "history"}
              onClick={() => {
                setViewMode((v) => (v === "history" ? "live" : "history"));
                void loadHistory();
              }}
            >
              <ClockCounterClockwise size={15} />
            </IconButton>
            <IconButton
              label={wide ? "Make terminal narrower" : "Make terminal wider"}
              onClick={() => setWide((v) => !v)}
            >
              {wide ? <ArrowsInSimple size={15} /> : <ArrowsOutSimple size={15} />}
            </IconButton>
            <IconButton label="Hide Shared Terminal" onClick={onClose}>
              <X size={15} />
            </IconButton>
          </div>
        </div>

        {activeTab && viewMode === "live" && (
          <div className="term-status-bar">
            <div className="term-status-left">
              <span className={`term-state ${activeTab.paused ? "paused" : ""}`}>
                {ownerState.icon}
                {ownerState.label}
              </span>
              {activeTab.cwd && <span className="term-cwd">{activeTab.cwd}</span>}
            </div>
            {activeTab.exited ? (
              containerRunning && (
                <button
                  type="button"
                  className="pbtn pbtn-quiet"
                  onClick={() => void openNewTab()}
                >
                  <Plus size={12} />
                  New shell
                </button>
              )
            ) : activeTab.paused ? (
              <button
                type="button"
                className="pbtn pbtn-quiet"
                onClick={() => void api.resumeTerminal(activeTab.sessionId)}
              >
                <Play size={12} />
                Resume
              </button>
            ) : (
              <button
                type="button"
                className="pbtn pbtn-quiet"
                data-tip="Sends Ctrl+C and pauses queued runs"
                onClick={() => void api.pauseTerminal(activeTab.sessionId)}
              >
                <Pause size={12} />
                Pause
              </button>
            )}
          </div>
        )}

        {error && (
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{error}</div>
            <IconButton label="Dismiss" onClick={() => setError(null)}>
              <X size={15} />
            </IconButton>
          </div>
        )}

        {statusToast && (
          <div className="notice" role="status">
            <div className="notice-sub">{statusToast}</div>
            <IconButton label="Dismiss" onClick={() => setStatusToast(null)}>
              <X size={15} />
            </IconButton>
          </div>
        )}

        <div className="term-body">
          {tabs.map((tab) => (
            <div
              key={tab.sessionId}
              className={`term-surface ${viewMode === "live" && activeTabId === tab.sessionId ? "" : "hidden"}`}
              ref={(node) => {
                mountRefs.current[tab.sessionId] = node;
              }}
            />
          ))}

          {viewMode === "live" && tabs.length === 0 && (
            <div className="term-empty">
              <div>
                {containerRunning
                  ? "Open a shell tab to run scoped tools visibly."
                  : "Start the engagement container in Scope & Rules (or launch a Practice Lab) to open a terminal."}
              </div>
              {containerRunning && (
                <button
                  type="button"
                  className="pbtn pbtn-primary"
                  disabled={opening}
                  onClick={() => void openNewTab()}
                >
                  <Plus size={14} />
                  {opening ? "Opening shell…" : "Open shell tab"}
                </button>
              )}
            </div>
          )}

          {viewMode === "history" && (
            <div className="term-history">
              {historyBlocks.length === 0 ? (
                <div className="term-empty">
                  Saved command blocks appear here after commands finish. Known saved logins and tokens are removed before saving.
                </div>
              ) : (
                historyBlocks.map((block) => (
                  <div
                    key={block.id}
                    className={`cmd-card ${highlightedBlockId === block.id ? "highlighted" : ""}`}
                  >
                    <div className="cmd-card-head">
                      <span>
                        {block.origin === "dispatch" ? (
                          <Wrench size={13} />
                        ) : (
                          <User size={13} />
                        )}
                        {block.origin === "dispatch" ? block.toolId ?? "Tool" : "Human"}
                      </span>
                      <span>
                        {block.exitCode !== null ? `exit ${block.exitCode}` : "running"}
                        {block.durationMs !== null ? ` · ${block.durationMs} ms` : ""}
                      </span>
                    </div>
                    <div className="cmd-card-cmd">{block.command}</div>
                    {block.outputScrubbed && (
                      <pre className="cmd-card-out">{block.outputScrubbed}</pre>
                    )}
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      </aside>
    );
  },
);
