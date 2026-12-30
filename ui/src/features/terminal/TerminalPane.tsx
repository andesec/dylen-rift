import { useCallback, useEffect, useImperativeHandle, useRef, useState, forwardRef } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import { WebglAddon } from "@xterm/addon-webgl";
import "@xterm/xterm/css/xterm.css";
import {
  ClockCounterClockwise,
  CircleNotch,
  Pause,
  PlugsConnected,
  Plus,
  Prohibit,
  Robot,
  Stop,
  User,
  Wrench,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { api, toUserError } from "../../lib/api";
import type { QueueItem, QueueView, TerminalCommandBlock, TerminalEventPayload } from "../../lib/types";
import { useNow } from "../../lib/useNow";
import { elapsed, isActive } from "../queue/queueStore";

interface TabEntry {
  sessionId: string;
  title: string;
  cwd: string;
  interactive: boolean;
  interactiveReason: string;
  exited: boolean;
}

/**
 * The tabs where tools run. The first is always there. Another one comes up for each run that goes
 * on beside it, so that what they print isn't mixed. None has a shell in it.
 */
const RUNS_TAB = /^runs-(\d+)$/;
const runsTab = (lane: number) => `runs-${lane}`;

/** Which of the Runs tabs this is, counted from 0, or `null` for a shell. */
function laneOf(tabId: string): number | null {
  const match = RUNS_TAB.exec(tabId);
  return match ? Number(match[1]) : null;
}

/** A single request prints nothing, so it isn't shown here. */
function isInRuns(item: QueueItem): boolean {
  return isActive(item) && item.request === null;
}

export interface TerminalPaneHandle {
  /** Shows what is running in one of the Runs tabs, live. */
  showRuns: (lane?: number) => void;
  showHistoryBlock: (blockId: string) => void;
}

interface TerminalPaneProps {
  engagementId: string;
  containerRunning: boolean;
  /** Whether it is on screen. It stays mounted when it isn't. */
  isOpen: boolean;
  /** Changes whenever the theme, light/dark or Monochrome does. */
  themeKey: string;
  queue: QueueView | null;
  onBlockFinished: () => void;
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
      queue,
      onBlockFinished,
    },
    ref,
  ) {
    const [tabs, setTabs] = useState<TabEntry[]>([]);
    const [activeTabId, setActiveTabId] = useState<string>(runsTab(0));
    const [viewMode, setViewMode] = useState<"live" | "history">("live");
    const [opening, setOpening] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [historyBlocks, setHistoryBlocks] = useState<TerminalCommandBlock[]>([]);
    const [highlightedBlockId, setHighlightedBlockId] = useState<string | null>(null);

    const bodyRef = useRef<HTMLDivElement | null>(null);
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
    const detachRefs = useRef<(() => void)[]>([]);

    // A Runs tab stays once it was needed, so what it showed can still be read.
    const [laneCount, setLaneCount] = useState(1);
    const lanesInUse = Math.max(
      0,
      ...(queue?.open ?? []).filter(isInRuns).map((item) => item.lane + 1),
    );
    if (lanesInUse > laneCount) setLaneCount(lanesInUse);
    const lanes = Array.from({ length: Math.max(laneCount, lanesInUse) }, (_, lane) => lane);

    const loadHistory = useCallback(async () => {
      try {
        const blocks = await api.listTerminalBlocks(engagementId, null, 80);
        setHistoryBlocks(blocks);
      } catch (err) {
        console.error("[Dylen Rift] terminal history fetch error", err);
      }
    }, [engagementId]);

    const lastRunId = queue?.past[0]?.id;
    useEffect(() => {
      void loadHistory();
    }, [loadHistory, lastRunId]);

    const resize = useCallback(
      (id: string, term: Terminal) => {
        const lane = laneOf(id);
        const resized =
          lane !== null
            ? api.resizeRuns(engagementId, lane, term.cols, term.rows)
            : api.resizeTerminal(id, term.cols, term.rows);
        resized.catch((err) => console.error("[Dylen Rift] terminal resize", err));
      },
      [engagementId],
    );

    const newTerm = useCallback((el: HTMLDivElement) => {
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
      return { term, fit, webgl: null };
    }, []);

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
          if (laneOf(sid) === null) void api.closeTerminalSession(sid).catch(() => {});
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
              resize(sid, inst.term);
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
    }, [activeTabId, isOpen, viewMode, tabs.length, laneCount, resize]);

    // Keep open terminals in the active theme's colors.
    useEffect(() => {
      const nextTheme = xtermThemeFromTokens();
      for (const inst of Object.values(instancesRef.current)) {
        inst.term.options.theme = nextTheme;
      }
    }, [themeKey]);

    const fitActive = useCallback(() => {
      if (!isOpen || viewMode !== "live") return;
      const inst = instancesRef.current[activeTabId];
      if (!inst) return;
      try {
        inst.fit.fit();
        resize(activeTabId, inst.term);
      } catch {
        // ignore
      }
    }, [activeTabId, isOpen, viewMode, resize]);

    // Made when the pane is first opened, because a terminal needs a size. It then shows what ran
    // before, too. The others are made when they are first shown, for the same reason.
    useEffect(() => {
      if (!isOpen) return;
      for (let lane = 0; lane < laneCount; lane += 1) {
        const id = runsTab(lane);
        if (lane > 0 && activeTabId !== id) continue;
        const el = mountRefs.current[id];
        if (!el || instancesRef.current[id]) continue;
        const instance = newTerm(el);
        const { term } = instance;
        instancesRef.current[id] = instance;
        term.onData((data: string) => {
          const sent =
            data === "\x03"
              ? api.interruptRun(engagementId, lane)
              : api.sendRunInput(engagementId, lane, data);
          sent.catch((err) => setError(toUserError(err, "Could not reach that run.")));
        });
        detachRefs.current.push(
          api.attachRuns(engagementId, lane, (bytes) => term.write(bytes)),
        );
        requestAnimationFrame(fitActive);
      }
    }, [activeTabId, engagementId, fitActive, isOpen, laneCount, newTerm]);
    useEffect(
      () => () => {
        for (const detach of detachRefs.current) detach();
        detachRefs.current = [];
      },
      [],
    );

    // Refit when it is shown, its tab changes, or its size does: the pane can get wider, take the
    // full width, or move with the sidebar. A size that is still changing is waited out, so
    // programs in the shell aren't told every step of an animation.
    useEffect(() => {
      const raf = requestAnimationFrame(fitActive);
      const body = bodyRef.current;
      let settled = 0;
      const observer = new ResizeObserver(() => {
        window.clearTimeout(settled);
        settled = window.setTimeout(fitActive, 60);
      });
      if (body) observer.observe(body);
      return () => {
        cancelAnimationFrame(raf);
        window.clearTimeout(settled);
        observer.disconnect();
      };
    }, [fitActive]);

    const handlePtyEvent = useCallback(
      (payload: TerminalEventPayload) => {
        const { sessionId, event } = payload;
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

          const instance = newTerm(el);
          const { term, fit } = instance;
          fit.fit();

          term.onData((data: string) => {
            void api.sendTerminalInput(record.id, data);
          });

          instancesRef.current[record.id] = instance;
          for (const chunk of pendingBuffer) {
            term.write(chunk);
          }
          resize(record.id, term);
          term.focus();
        });

        return record.id;
      } catch (err) {
        setError(toUserError(err, "Could not open a Shared Terminal tab."));
        return null;
      } finally {
        setOpening(false);
      }
    }, [containerRunning, engagementId, handlePtyEvent, newTerm, resize]);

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
          setActiveTabId(remaining[remaining.length - 1]?.sessionId ?? runsTab(0));
        }
        return remaining;
      });
      await api.closeTerminalSession(sessionId).catch(() => {});
    };

    useImperativeHandle(
      ref,
      () => ({
        showRuns: (lane = 0) => {
          setActiveTabId(runsTab(lane));
          setViewMode("live");
        },
        showHistoryBlock: (blockId: string) => {
          setHighlightedBlockId(blockId);
          setViewMode("history");
          void loadHistory();
        },
      }),
      [loadHistory],
    );

    const activeTab = tabs.find((t) => t.sessionId === activeTabId) ?? null;

    const ownerState = activeTab?.exited
      ? { label: "Disconnected", icon: <Prohibit size={13} /> }
      : activeTab?.interactive
        ? { label: "Interactive stream", icon: <PlugsConnected size={13} /> }
        : { label: "Human-owned", icon: <User size={13} /> };
    const activeLane = laneOf(activeTabId);
    const running =
      queue?.open.find((item) => isInRuns(item) && item.lane === activeLane) ?? null;
    const now = useNow(isOpen && running !== null);

    return (
      <div
        className={`term-view ${isOpen ? "" : "hidden"}`}
        role="region"
        aria-label="Shared Terminal"
        aria-hidden={!isOpen}
      >
        <div className="term-header">
          <div className="term-tabs">
            {lanes.map((lane) => (
              <div
                key={runsTab(lane)}
                className={`term-tab ${viewMode === "live" && activeLane === lane ? "active" : ""}`}
              >
                <button
                  type="button"
                  className="term-tab-name"
                  data-tip={
                    lane === 0
                      ? "Tools run here, one after the other"
                      : "What runs alongside is shown here"
                  }
                  onClick={() => {
                    setActiveTabId(runsTab(lane));
                    setViewMode("live");
                  }}
                >
                  {lane === 0 ? "Runs" : `Runs ${lane + 1}`}
                </button>
              </div>
            ))}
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
          </div>
        </div>

        {activeLane !== null && viewMode === "live" && (
          <div className="term-status-bar">
            <div className="term-status-left">
              <span className="term-state">
                {!running ? (
                  <Wrench size={13} />
                ) : running.state === "running" ? (
                  <CircleNotch size={13} className="spin" />
                ) : (
                  <Pause size={13} />
                )}
                {running
                  ? `${running.askedBy === "agent" ? "Agent" : "You"} · ${running.state === "running" ? elapsed(running.startedAt ?? running.createdAt, now) : "On hold"}`
                  : "Nothing is running"}
              </span>
              {running && <span className="term-cwd">{running.title}</span>}
            </div>
            {running && (
              <button
                type="button"
                className="pbtn pbtn-quiet"
                data-tip={
                  running.askedBy === "agent"
                    ? "Stops this run. The agent goes on with something else."
                    : "Stops this run"
                }
                onClick={() => {
                  api
                    .stopQueueItem(running.id)
                    .catch((err) => setError(toUserError(err, "Could not stop that run.")));
                }}
              >
                <Stop size={12} />
                Stop
              </button>
            )}
          </div>
        )}

        {activeTab && viewMode === "live" && (
          <div className="term-status-bar">
            <div className="term-status-left">
              <span className="term-state">
                {ownerState.icon}
                {ownerState.label}
              </span>
              {activeTab.cwd && <span className="term-cwd">{activeTab.cwd}</span>}
            </div>
            {activeTab.exited && containerRunning && (
              <button
                type="button"
                className="pbtn pbtn-quiet"
                onClick={() => void openNewTab()}
              >
                <Plus size={12} />
                New shell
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

        <div ref={bodyRef} className="term-body">
          {lanes.map((lane) => (
            <div
              key={runsTab(lane)}
              className={`term-surface ${viewMode === "live" && activeLane === lane ? "" : "hidden"}`}
              ref={(node) => {
                mountRefs.current[runsTab(lane)] = node;
              }}
            />
          ))}
          {tabs.map((tab) => (
            <div
              key={tab.sessionId}
              className={`term-surface ${viewMode === "live" && activeTabId === tab.sessionId ? "" : "hidden"}`}
              ref={(node) => {
                mountRefs.current[tab.sessionId] = node;
              }}
            />
          ))}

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
                        {block.origin === "human" ? (
                          <User size={13} />
                        ) : block.origin === "agent" ? (
                          <Robot size={13} />
                        ) : (
                          <Wrench size={13} />
                        )}
                        {block.origin === "human"
                          ? "Human"
                          : [block.origin === "agent" ? "Agent" : null, block.toolId ?? "Command"]
                              .filter(Boolean)
                              .join(" · ")}
                      </span>
                      <span>
                        {block.exitCode !== null ? `exit ${block.exitCode}` : "stopped"}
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
      </div>
    );
  },
);
