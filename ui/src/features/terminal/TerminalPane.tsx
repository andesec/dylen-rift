import { useCallback, useEffect, useImperativeHandle, useRef, useState, forwardRef } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import { WebglAddon } from "@xterm/addon-webgl";
import "@xterm/xterm/css/xterm.css";
import {
  ClockCounterClockwise,
  Pause,
  Play,
  Plus,
  TerminalWindow,
  X,
} from "@phosphor-icons/react";
import { api, toUserError } from "../../lib/api";
import type {
  TerminalCommandBlock,
  TerminalEventPayload,
  ResolvedThemeMode,
} from "../../lib/types";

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
  engagementName: string;
  containerRunning: boolean;
  isOpen: boolean;
  themeMode: ResolvedThemeMode;
  onBlockFinished: () => void;
  onClose: () => void;
}

function xtermThemeForMode(mode: ResolvedThemeMode) {
  if (mode === "dark") {
    return {
      background: "rgb(21, 22, 25)",
      foreground: "rgb(240, 242, 245)",
      cursor: "rgb(104, 172, 252)",
      selectionBackground: "rgb(38, 54, 78)",
      black: "rgb(29, 30, 34)",
      red: "rgb(252, 132, 132)",
      green: "rgb(62, 216, 120)",
      yellow: "rgb(252, 182, 72)",
      blue: "rgb(104, 172, 252)",
      magenta: "rgb(168, 142, 252)",
      cyan: "rgb(68, 196, 248)",
      white: "rgb(240, 242, 245)",
    };
  }
  return {
    background: "rgb(246, 247, 249)",
    foreground: "rgb(15, 17, 20)",
    cursor: "rgb(29, 78, 216)",
    selectionBackground: "rgb(222, 232, 250)",
    black: "rgb(15, 17, 20)",
    red: "rgb(185, 28, 28)",
    green: "rgb(21, 128, 61)",
    yellow: "rgb(154, 82, 8)",
    blue: "rgb(29, 78, 216)",
    magenta: "rgb(109, 40, 217)",
    cyan: "rgb(3, 105, 161)",
    white: "rgb(238, 241, 245)",
  };
}

export const TerminalPane = forwardRef<TerminalPaneHandle, TerminalPaneProps>(
  function TerminalPane(
    {
      engagementId,
      engagementName,
      containerRunning,
      isOpen,
      themeMode,
      onBlockFinished,
      onClose,
    },
    ref,
  ) {
    const [tabs, setTabs] = useState<TabEntry[]>([]);
    const [activeTabId, setActiveTabId] = useState<string | null>(null);
    const [viewMode, setViewMode] = useState<"live" | "history">("live");
    const [widthPreset, setWidthPreset] = useState<"compact" | "normal" | "wide">("normal");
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
    const activeEngagementRef = useRef(engagementId);

    const loadHistory = useCallback(async () => {
      try {
        const blocks = await api.listTerminalBlocks(engagementId, null, 80);
        setHistoryBlocks(blocks);
      } catch (err) {
        console.error("[Dylen Rift] terminal history fetch error", err);
      }
    }, [engagementId]);

    useEffect(() => {
      if (activeEngagementRef.current !== engagementId) {
        activeEngagementRef.current = engagementId;
        // Close previous engagement's active PTY sessions cleanly so no hidden shells stay alive.
        const previousIds = Object.keys(instancesRef.current);
        for (const sid of previousIds) {
          const inst = instancesRef.current[sid];
          try {
            inst.webgl?.dispose();
          } catch {
            // ignore disposal error on lost GPU context
          }
          inst.term.dispose();
          void api.closeTerminalSession(sid).catch(() => {});
        }
        instancesRef.current = {};
        setTabs([]);
        setActiveTabId(null);
        setError(null);
        setHighlightedBlockId(null);
      }
      void loadHistory();
    }, [engagementId, loadHistory]);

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

    // Keep xterm theme synced with Dylen Orbit Dark/Light mode.
    useEffect(() => {
      const nextTheme = xtermThemeForMode(themeMode);
      for (const inst of Object.values(instancesRef.current)) {
        inst.term.options.theme = nextTheme;
      }
    }, [themeMode]);

    // Resize active terminal cleanly when pane visibility, width preset, or window changes.
    useEffect(() => {
      if (!isOpen) return;
      const handleResize = () => {
        if (viewMode !== "live" || !activeTabId) return;
        const inst = instancesRef.current[activeTabId];
        if (!inst) return;
        try {
          inst.fit.fit();
          void api.resizeTerminal(activeTabId, inst.term.cols, inst.term.rows);
        } catch {
          // ignore
        }
      };
      const raf = requestAnimationFrame(handleResize);
      window.addEventListener("resize", handleResize);
      return () => {
        cancelAnimationFrame(raf);
        window.removeEventListener("resize", handleResize);
      };
    }, [activeTabId, isOpen, widthPreset, viewMode]);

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
            setStatusToast(`Added/updated ${assetsIngested} asset(s) in Files & Logins.`);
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
          const el = mountRefs.current[record.id];
          if (!el || instancesRef.current[record.id]) return;

          const term = new Terminal({
            fontFamily:
              'ui-monospace, "JetBrains Mono", "SFMono-Regular", Menlo, Consolas, monospace',
            fontSize: 12.5,
            cursorBlink: true,
            scrollback: 10000,
            theme: xtermThemeForMode(themeMode),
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
    }, [containerRunning, engagementId, handlePtyEvent, themeMode]);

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

    const cycleWidth = () => {
      setWidthPreset((prev) =>
        prev === "compact" ? "normal" : prev === "normal" ? "wide" : "compact",
      );
    };

    return (
      <aside
        className={`terminal-pane ${widthPreset === "wide" ? "wide" : widthPreset === "compact" ? "compact" : ""} ${isOpen ? "" : "closed"}`}
        aria-label="Shared Terminal"
        aria-hidden={!isOpen}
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
                  className="term-tab-close"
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
                  onClick={() => void closeTab(tab.sessionId)}
                >
                  ×
                </button>
              </div>
            ))}

            <button
              type="button"
              className="icon-btn"
              aria-label="New terminal tab"
              title="New terminal tab"
              disabled={opening || !containerRunning}
              onClick={() => void openNewTab()}
            >
              <Plus size={14} />
            </button>
          </div>

          <div className="term-actions">
            <button
              type="button"
              className={`icon-btn ${viewMode === "history" ? "active" : ""}`}
              aria-label="Toggle command block history"
              aria-pressed={viewMode === "history"}
              title="Saved command blocks (secret-scrubbed)"
              onClick={() => {
                setViewMode((v) => (v === "history" ? "live" : "history"));
                void loadHistory();
              }}
            >
              <ClockCounterClockwise size={15} />
            </button>
            <button
              type="button"
              className="pbtn btn-tight"
              title="Cycle terminal pane width"
              onClick={cycleWidth}
            >
              {widthPreset === "compact" ? "S" : widthPreset === "normal" ? "M" : "L"}
            </button>
            <button
              type="button"
              className="icon-btn"
              aria-label="Close terminal pane"
              title="Close terminal pane"
              onClick={onClose}
            >
              <X size={15} />
            </button>
          </div>
        </div>

        <div className="term-status-bar">
          <div className="sb-left">
            <span
              className={`term-state-pill ${
                activeTab?.paused
                  ? "paused"
                  : activeTab?.interactive
                    ? "interactive"
                    : ""
              }`}
            >
              <span
                className={`live-dot ${activeTab?.paused ? "warn" : ""}`}
              />
              {activeTab?.paused
                ? "Paused"
                : activeTab?.exited
                  ? "Disconnected"
                  : activeTab?.interactive
                    ? "Interactive stream"
                    : activeTab
                      ? "Human-owned"
                      : engagementName}
            </span>
            {activeTab?.cwd && <span className="mono">{activeTab.cwd}</span>}
          </div>

          {activeTab && activeTab.exited && containerRunning && (
            <div className="term-actions">
              <button
                type="button"
                className="pbtn btn-tight"
                onClick={() => void openNewTab()}
              >
                <Plus size={12} />
                New shell
              </button>
            </div>
          )}

          {activeTab && !activeTab.exited && (
            <div className="term-actions">
              {activeTab.paused ? (
                <button
                  type="button"
                  className="pbtn btn-tight"
                  onClick={() => void api.resumeTerminal(activeTab.sessionId)}
                >
                  <Play size={12} />
                  Resume
                </button>
              ) : (
                <button
                  type="button"
                  className="pbtn btn-tight"
                  title="Send Ctrl+C and pause queued runs"
                  onClick={() => void api.pauseTerminal(activeTab.sessionId)}
                >
                  <Pause size={12} />
                  Pause
                </button>
              )}
            </div>
          )}
        </div>

        {error && (
          <div className="notice notice-err">
            <div className="notice-body">
              <div className="notice-sub">{error}</div>
            </div>
            <button
              type="button"
              className="pbtn btn-tight"
              onClick={() => setError(null)}
            >
              Dismiss
            </button>
          </div>
        )}

        {statusToast && (
          <div className="notice notice-ok">
            <div className="notice-body">
              <div className="notice-sub">{statusToast}</div>
            </div>
            <button
              type="button"
              className="pbtn btn-tight"
              onClick={() => setStatusToast(null)}
            >
              OK
            </button>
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
              <TerminalWindow size={28} />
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
                  Saved command blocks appear here after commands finish. Known vault secrets and tokens are redacted before saving.
                </div>
              ) : (
                historyBlocks.map((block) => (
                  <div
                    key={block.id}
                    className={`cmd-card ${highlightedBlockId === block.id ? "highlighted" : ""}`}
                  >
                    <div className="cmd-card-head">
                      <span className="tag tag-blue">
                        {block.origin === "dispatch" ? block.toolId ?? "Tool" : "Human"}
                      </span>
                      <span className="mono">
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
