import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  ArrowsLeftRight,
  ChatCircle,
  Cube,
  Flask,
  FolderOpen,
  GearSix,
  ListChecks,
  Pause,
  Play,
  Plus,
  ShieldCheck,
  SidebarSimple,
  SlidersHorizontal,
  TerminalWindow,
  Wrench,
} from "@phosphor-icons/react";
import { BrandMark } from "./components/BrandMark";
import { IconButton } from "./components/IconButton";
import { PermissionGateDock } from "./components/PermissionGateDock";
import { TooltipLayer } from "./components/TooltipLayer";
import { FilesLoginsView } from "./features/assets/FilesLoginsView";
import { PracticeLabsView } from "./features/labs/PracticeLabsView";
import { WelcomeView } from "./features/onboarding/WelcomeView";
import { PlanChecklistView } from "./features/plan/PlanChecklistView";
import { ScopeRulesView } from "./features/scope/ScopeRulesView";
import { AiActivityView } from "./features/activity/AiActivityView";
import {
  openThread,
  prepareMention,
  prepareMessage,
  startChatEvents,
  useAgentWorks,
} from "./features/chat/chatStore";
import { ChatView } from "./features/chat/ChatView";
import {
  forgetHttp,
  openRequest,
  showRequests,
  startHttpEvents,
  type PickedRun,
} from "./features/http/httpStore";
import { HttpView } from "./features/http/HttpView";
import { HoursBanner } from "./features/queue/HoursBanner";
import { QueueButton } from "./features/queue/QueueButton";
import { forgetQueue, loadQueue, startQueueEvents, useQueues } from "./features/queue/queueStore";
import { SettingsView } from "./features/settings/SettingsView";
import { NewEngagementView } from "./features/setup/NewEngagementView";
import { SidePane, type SideView } from "./features/side/SidePane";
import { TerminalPane, type TerminalPaneHandle } from "./features/terminal/TerminalPane";
import { ToolsView } from "./features/tools/ToolsView";
import { api, toUserError } from "./lib/api";
import {
  useInsetWindowControls,
  useNarrowWindow,
  useSystemThemeMode,
} from "./lib/windowChrome";
import type {
  AppSettings,
  ContainerIsolationMode,
  ContainerProvisionStatus,
  CreateEngagementInput,
  Engagement,
  NewEngagementDraft,
  PermissionDecision,
  PracticeLabRecord,
  QueueItem,
  RuntimeDiscoveryStatus,
  VaultBackendStatus,
} from "./lib/types";

function emptyEngagementDraft(
  defaultContainerMode: ContainerIsolationMode,
): NewEngagementDraft {
  return {
    name: "",
    preset: "web_app_api",
    allowedTargets: [],
    allowedDraft: "",
    excludedTargets: [],
    excludedDraft: "",
    focusGoals: "",
    containerMode: defaultContainerMode,
    localAiOnly: false,
    logins: [],
  };
}

type ActiveScreen =
  | { kind: "welcome" }
  | { kind: "new_engagement" }
  | { kind: "practice_labs" }
  | { kind: "engagement_plan"; engagementId: string }
  | { kind: "engagement_chat"; engagementId: string }
  | { kind: "engagement_activity"; engagementId: string }
  | { kind: "engagement_assets"; engagementId: string }
  | { kind: "engagement_scope"; engagementId: string }
  | { kind: "engagement_tools"; engagementId: string }
  | { kind: "settings" };

const DEFAULT_SETTINGS: AppSettings = {
  orbitTheme: "classic",
  themeMode: "system",
  monochrome: false,
  defaultContainerMode: "shared",
  containerSocketOverride: null,
  disableWebkitDmabuf: false,
  desktopAlerts: true,
};

const PAGE_NAMES: Record<ActiveScreen["kind"], string> = {
  welcome: "Welcome",
  new_engagement: "New engagement",
  practice_labs: "Practice labs",
  engagement_plan: "Plan & checklist",
  engagement_chat: "Chat",
  engagement_activity: "AI activity",
  engagement_assets: "Files & logins",
  engagement_scope: "Scope & rules",
  engagement_tools: "Tools",
  settings: "Settings",
};

const ENGAGEMENT_PAGES = [
  { kind: "engagement_plan", Icon: ListChecks },
  { kind: "engagement_chat", Icon: ChatCircle },
  { kind: "engagement_assets", Icon: FolderOpen },
  { kind: "engagement_scope", Icon: SlidersHorizontal },
  { kind: "engagement_tools", Icon: Wrench },
] as const;

function screenEngagementId(screen: ActiveScreen): string | null {
  switch (screen.kind) {
    case "engagement_plan":
    case "engagement_chat":
    case "engagement_activity":
    case "engagement_assets":
    case "engagement_scope":
    case "engagement_tools":
      return screen.engagementId;
    default:
      return null;
  }
}

export function App() {
  const narrowWindow = useNarrowWindow();
  const [railChoice, setRailChoice] = useState<boolean | null>(null);
  const rail = railChoice ?? narrowWindow;
  const [sideOpen, setSideOpen] = useState(false);
  const [sideView, setSideView] = useState<SideView>("terminal");
  const [sideFull, setSideFull] = useState(false);
  const openSide = useCallback((view: SideView) => {
    setSideView(view);
    setSideOpen(true);
  }, []);
  const [settings, setSettings] = useState<AppSettings>(DEFAULT_SETTINGS);
  const [engagements, setEngagements] = useState<Engagement[]>([]);
  const [labs, setLabs] = useState<PracticeLabRecord[]>([]);
  const [screen, setScreen] = useState<ActiveScreen>({ kind: "welcome" });
  const [runtime, setRuntime] = useState<RuntimeDiscoveryStatus | null>(null);
  const [vaultStatus, setVaultStatus] = useState<VaultBackendStatus | null>(null);
  const [checkingRuntime, setCheckingRuntime] = useState(false);

  const [newDraft, setNewDraft] = useState<NewEngagementDraft>(() =>
    emptyEngagementDraft(DEFAULT_SETTINGS.defaultContainerMode),
  );

  const [containerStatuses, setContainerStatuses] = useState<
    Record<string, ContainerProvisionStatus>
  >({});
  const [provisioningId, setProvisioningId] = useState<string | null>(null);
  const [progressLine, setProgressLine] = useState<string | null>(null);

  const [labBusy, setLabBusy] = useState(false);
  const [labProgress, setLabProgress] = useState<string | null>(null);
  const [labError, setLabError] = useState<string | null>(null);

  const queues = useQueues();
  const [resolvingApproval, setResolvingApproval] = useState(false);
  const [approvalError, setApprovalError] = useState<string | null>(null);

  const [creatingEngagement, setCreatingEngagement] = useState(false);
  const [setupError, setSetupError] = useState<string | null>(null);
  const [assetsRefreshToken, setAssetsRefreshToken] = useState(0);
  const terminalRef = useRef<TerminalPaneHandle | null>(null);

  // Going to a page brings it back when the side pane had taken its place.
  useEffect(() => setSideFull(false), [screen, sideOpen]);

  const systemMode = useSystemThemeMode();
  const resolvedMode =
    settings.themeMode === "system" ? systemMode : settings.themeMode;
  const insetWindowControls = useInsetWindowControls();

  // A layout effect, so the colors are in place before the terminal reads them.
  useLayoutEffect(() => {
    document.body.classList.toggle("theme-dark", resolvedMode === "dark");
    document.body.setAttribute("data-orbit", settings.orbitTheme);
    document.body.setAttribute("data-mono", settings.monochrome ? "on" : "off");
  }, [settings.orbitTheme, settings.monochrome, resolvedMode]);

  const refreshVault = useCallback(() => {
    api
      .getVaultStatus()
      .then(setVaultStatus)
      .catch((err) => console.error("[Dylen Rift] vault status error", err));
  }, []);

  // Answers and runs go on on every screen, so this listens for as long as the app is open.
  useEffect(() => {
    const listening = Promise.all([startChatEvents(), startQueueEvents(), startHttpEvents()]);
    listening.catch((err) => console.error("[Dylen Rift] events", err));
    return () => void listening.then((stops) => stops.forEach((stop) => stop()));
  }, []);

  // Saving the first login changes how logins are protected, so Settings asks again.
  useEffect(() => {
    if (screen.kind === "settings") refreshVault();
  }, [screen.kind, refreshVault]);

  // Crossing the width limit goes back to the automatic choice.
  useEffect(() => setRailChoice(null), [narrowWindow]);

  const refreshLabs = useCallback(async () => {
    try {
      const list = await api.listPracticeLabs();
      setLabs(list);
    } catch (err) {
      console.error("[Dylen Rift] failed to refresh labs", err);
    }
  }, []);

  const checkRuntime = useCallback(async (socketOverride?: string | null) => {
    setCheckingRuntime(true);
    try {
      const status = await api.discoverRuntime(socketOverride);
      setRuntime(status);
    } catch (err) {
      setRuntime({
        available: false,
        runtimeLabel: "Local container runtime",
        socketPath: socketOverride ?? null,
        imageReady: false,
        message: toUserError(
          err,
          "Could not connect to Docker Desktop, OrbStack, or Podman.",
        ),
      });
    } finally {
      setCheckingRuntime(false);
    }
  }, []);

  useEffect(() => {
    const bootstrap = async () => {
      try {
        const [loadedSettings, loadedEngagements, loadedVault, loadedLabs] =
          await Promise.all([
            api.getSettings(),
            api.listEngagements(),
            api.getVaultStatus(),
            api.listPracticeLabs(),
          ]);
        setSettings(loadedSettings);
        setEngagements(loadedEngagements);
        setVaultStatus(loadedVault);
        setLabs(loadedLabs);
        setNewDraft((prev) =>
          prev.name || prev.allowedTargets.length > 0
            ? prev
            : emptyEngagementDraft(loadedSettings.defaultContainerMode),
        );
        if (loadedEngagements.length > 0) {
          setScreen({
            kind: "engagement_plan",
            engagementId: loadedEngagements[0].id,
          });
        }
        await Promise.all([
          checkRuntime(loadedSettings.containerSocketOverride),
          ...loadedEngagements.map((engagement) => loadQueue(engagement.id)),
        ]);
      } catch (err) {
        console.error("[Dylen Rift] bootstrap error", err);
      }
    };
    void bootstrap();
  }, [checkRuntime]);

  const activeEngagementId = screenEngagementId(screen);
  const activeEngagement = activeEngagementId
    ? engagements.find((e) => e.id === activeEngagementId) ?? null
    : null;

  // The terminal belongs to the engagement opened last. It stays mounted, hidden, on screens
  // such as Settings, so visiting them never drops a running shell.
  const [lastEngagementId, setLastEngagementId] = useState<string | null>(null);
  useEffect(() => {
    if (activeEngagementId) setLastEngagementId(activeEngagementId);
  }, [activeEngagementId]);
  const terminalEngagement =
    activeEngagement ?? engagements.find((e) => e.id === lastEngagementId) ?? null;

  useEffect(() => {
    if (!activeEngagement) return;
    let cancelled = false;
    api
      .getContainerStatus(activeEngagement.id)
      .then((st) => {
        if (!cancelled) {
          setContainerStatuses((prev) => ({
            ...prev,
            [activeEngagement.id]: st,
          }));
        }
      })
      .catch((err) => {
        console.error("[Dylen Rift] container status fetch error", err);
      });
    return () => {
      cancelled = true;
    };
  }, [activeEngagement?.id]);

  const handleSaveSettings = async (next: AppSettings) => {
    const previous = settings;
    setSettings(next);
    try {
      await api.saveSettings(next);
    } catch (err) {
      setSettings((current) => (current === next ? previous : current));
      throw err;
    }
  };

  const handleProvision = async (engagementId: string) => {
    setProvisioningId(engagementId);
    setProgressLine("Checking container image and starting isolated runner…");
    try {
      const status = await api.provisionEngagementContainer(
        engagementId,
        (line) => {
          const clean = line.trim();
          if (clean) setProgressLine(clean);
        },
      );
      setContainerStatuses((prev) => ({ ...prev, [engagementId]: status }));
    } catch (err) {
      setContainerStatuses((prev) => ({
        ...prev,
        [engagementId]: {
          engagementId,
          containerName: "Local container",
          mode:
            engagements.find((e) => e.id === engagementId)?.containerMode ??
            settings.defaultContainerMode,
          running: false,
          runnerReachable: false,
          selfTest: null,
          message: toUserError(err, "Could not start the engagement container."),
        },
      }));
    } finally {
      setProvisioningId(null);
      setProgressLine(null);
    }
  };

  const handleRunSelfTest = async (engagementId: string) => {
    setProvisioningId(engagementId);
    setProgressLine("Running fail-closed DNS and egress firewall self-test…");
    try {
      const report = await api.runFirewallSelfTest(engagementId);
      setContainerStatuses((prev) => {
        const existing = prev[engagementId];
        if (!existing) return prev;
        return {
          ...prev,
          [engagementId]: { ...existing, selfTest: report },
        };
      });
    } catch (err) {
      console.error("[Dylen Rift] firewall self-test error", err);
    } finally {
      setProvisioningId(null);
      setProgressLine(null);
    }
  };

  const handleCreateEngagement = async (
    input: CreateEngagementInput,
    startContainer: boolean,
  ) => {
    setCreatingEngagement(true);
    setSetupError(null);
    try {
      const created = await api.createEngagement(input);
      void loadQueue(created.id);
      setEngagements((prev) => [created, ...prev]);
      setNewDraft(emptyEngagementDraft(settings.defaultContainerMode));
      setScreen({ kind: "engagement_plan", engagementId: created.id });
      if (startContainer) {
        void handleProvision(created.id);
      }
    } catch (err) {
      setSetupError(toUserError(err, "Could not save the new engagement."));
    } finally {
      setCreatingEngagement(false);
    }
  };

  const handleLaunchJuiceShop = async () => {
    setLabBusy(true);
    setLabError(null);
    setLabProgress("Preparing isolated OWASP Juice Shop Practice Lab…");
    try {
      const res = await api.launchPracticeLab((line) => {
        const clean = line.trim();
        if (clean) setLabProgress(clean);
      });
      setEngagements((prev) => {
        const exists = prev.some((e) => e.id === res.engagement.id);
        return exists
          ? prev.map((e) => (e.id === res.engagement.id ? res.engagement : e))
          : [res.engagement, ...prev];
      });
      await Promise.all([refreshLabs(), loadQueue(res.engagement.id)]);
      const st = await api.getContainerStatus(res.engagement.id);
      setContainerStatuses((prev) => ({ ...prev, [res.engagement.id]: st }));
      setScreen({ kind: "engagement_plan", engagementId: res.engagement.id });
      openSide("terminal");
    } catch (err) {
      setLabError(toUserError(err, "Could not launch OWASP Juice Shop lab."));
      await refreshLabs();
    } finally {
      setLabBusy(false);
      setLabProgress(null);
    }
  };

  const handleResetLab = async (engagementId: string) => {
    setLabBusy(true);
    setLabError(null);
    setLabProgress("Recreating clean OWASP Juice Shop container…");
    try {
      const res = await api.resetPracticeLab(engagementId, (line) => {
        const clean = line.trim();
        if (clean) setLabProgress(clean);
      });
      setEngagements((prev) =>
        prev.map((e) => (e.id === res.engagement.id ? res.engagement : e)),
      );
      await refreshLabs();
      const st = await api.getContainerStatus(res.engagement.id);
      setContainerStatuses((prev) => ({ ...prev, [res.engagement.id]: st }));
    } catch (err) {
      setLabError(toUserError(err, "Could not reset Practice Lab."));
      await refreshLabs();
    } finally {
      setLabBusy(false);
      setLabProgress(null);
    }
  };

  const handleOpenLabBrowser = async (url: string) => {
    try {
      await api.openLabInBrowser(url);
    } catch (err) {
      setLabError(toUserError(err, "Could not open Practice Lab in your browser."));
    }
  };

  /** Shows a run the user started, unless it still has to be allowed. */
  const handleQueued = useCallback((item: QueueItem) => {
    if (item.state === "needs_approval") return;
    openSide("terminal");
    terminalRef.current?.showRuns();
  }, [openSide]);

  const handleAnswerApproval = async (
    itemId: string,
    decision: PermissionDecision,
    editedCommand: string | null,
    message: string | null,
  ) => {
    setResolvingApproval(true);
    setApprovalError(null);
    try {
      await api.answerApproval({ itemId, decision, editedCommand, message });
    } catch (err) {
      setApprovalError(toUserError(err, "Could not save that answer."));
    } finally {
      setResolvingApproval(false);
    }
  };

  const activeQueue = activeEngagementId ? queues[activeEngagementId] ?? null : null;
  // Plan steps, approvals and what was found change with the queue.
  useEffect(() => {
    if (activeQueue) setAssetsRefreshToken((n) => n + 1);
  }, [activeQueue]);

  const handleJumpToBlock = (blockId: string) => {
    openSide("terminal");
    requestAnimationFrame(() => {
      terminalRef.current?.showHistoryBlock(blockId);
    });
  };

  const handleShowRequests = (engagementId: string, what: PickedRun | string) => {
    showRequests(engagementId, what);
    openSide("http");
  };

  const handleAskInChat = (item: QueueItem) => {
    void prepareMessage(
      item.engagementId,
      `The run “${item.title}” is on hold. ${item.note ?? "The target stopped answering."} What could be the cause, and what should I try?`,
    );
    setScreen({ kind: "engagement_chat", engagementId: item.engagementId });
  };

  const approvals = Object.values(queues)
    .flatMap((queue) => queue.open)
    .filter((item) => item.state === "needs_approval");
  const activeApproval =
    approvals.find((item) => item.engagementId === activeEngagementId) ?? approvals[0] ?? null;
  // An error belongs to the request it was about.
  useEffect(() => setApprovalError(null), [activeApproval?.id]);

  // Something on hold needs an answer wherever the user is, so any engagement can show it.
  const hoursQueue =
    Object.values(queues).find((q) => q.open.some((item) => item.state === "held_by_hours")) ??
    activeQueue;
  const hoursEngagement = engagements.find((e) => e.id === hoursQueue?.engagementId);
  const agentPaused = activeQueue?.switches.agentPaused ?? false;
  const agentWorks = useAgentWorks(activeEngagementId);

  const activeContainer = activeEngagement
    ? containerStatuses[activeEngagement.id] ?? null
    : null;
  const activeLab = activeEngagement
    ? labs.find((l) => l.engagementId === activeEngagement.id) ?? null
    : null;

  const otherApprovalEngagement =
    activeApproval && activeApproval.engagementId !== activeEngagementId
      ? engagements.find((e) => e.id === activeApproval.engagementId)?.name ?? null
      : null;

  const paneOpen = sideOpen && activeEngagement !== null;
  const terminalShown = paneOpen && sideView === "terminal";
  const httpShown = paneOpen && sideView === "http";

  return (
    <div className="app-frame">
      <header
        className={`titlebar ${insetWindowControls ? "inset-controls" : ""}`}
        data-tauri-drag-region
      >
        <div className="tb-left" data-tauri-drag-region>
          <IconButton
            label={rail ? "Expand sidebar" : "Collapse sidebar to icons"}
            aria-expanded={!rail}
            onClick={() => setRailChoice(!rail)}
          >
            <SidebarSimple size={17} />
          </IconButton>

          <div className="brand-lockup" data-tauri-drag-region>
            <BrandMark />
            <span className="brand-name">Dylen</span>
            <span className="brand-sub">Rift</span>
          </div>

          <div className="crumb" data-tauri-drag-region>
            {activeEngagement && (
              <>
                <strong>{activeEngagement.name}</strong>
                <span>/</span>
              </>
            )}
            <span>{PAGE_NAMES[screen.kind]}</span>
          </div>
        </div>

        <div className="tb-right" data-tauri-drag-region>
          {activeEngagement && activeQueue && (
            <>
              <QueueButton
                key={activeEngagement.id}
                queue={activeQueue}
                maxRequestsPerSec={activeEngagement.scope.maxRequestsPerSec}
                startingContainer={provisioningId === activeEngagement.id}
                onStartContainer={() => void handleProvision(activeEngagement.id)}
                onOpenScope={() =>
                  setScreen({ kind: "engagement_scope", engagementId: activeEngagement.id })
                }
                onWatch={({ lane }) => {
                  openSide("terminal");
                  terminalRef.current?.showRuns(lane);
                }}
                onShowOutput={handleJumpToBlock}
                onShowRequests={({ engagementId, id, title }) =>
                  handleShowRequests(engagementId, { id, title })
                }
                onAskInChat={handleAskInChat}
              />
              {(agentWorks || agentPaused) && (
                <button
                  type="button"
                  className="tb-btn"
                  aria-label={agentPaused ? "Resume agent" : "Pause agent"}
                  data-tip={
                    agentPaused
                      ? "Let the agent go on"
                      : "The agent takes no new step. What runs now goes on."
                  }
                  onClick={() => {
                    api
                      .pauseAgent(activeEngagement.id, !agentPaused)
                      .catch((err) => console.error("[Dylen Rift] pause agent", err));
                  }}
                >
                  {agentPaused ? <Play size={14} /> : <Pause size={14} />}
                  <span className="tb-btn-text">
                    {agentPaused ? "Resume agent" : "Pause agent"}
                  </span>
                </button>
              )}
            </>
          )}
          {runtime && !runtime.available && (
            <button
              type="button"
              className="tb-btn tb-btn-warn"
              data-tip="Open Settings to check the container engine"
              onClick={() => setScreen({ kind: "settings" })}
            >
              <Cube size={14} />
              Runtime offline
            </button>
          )}

          {activeEngagement && activeEngagement.scope.allowedTargets[0] && (
            <button
              type="button"
              className="tb-btn"
              data-tip={`In scope: ${activeEngagement.scope.allowedTargets.join(", ")}`}
              onClick={() =>
                setScreen({
                  kind: "engagement_scope",
                  engagementId: activeEngagement.id,
                })
              }
            >
              <span className="st st-ok">
                <ShieldCheck size={14} />
              </span>
              <span className="tb-btn-text">
                {activeEngagement.scope.allowedTargets[0]}
              </span>
              {activeEngagement.scope.allowedTargets.length > 1 && (
                <span className="tb-btn-more">
                  +{activeEngagement.scope.allowedTargets.length - 1}
                </span>
              )}
            </button>
          )}

          {activeEngagement && (
            <>
              <IconButton
                label={httpShown ? "Hide HTTP" : "Open HTTP"}
                active={httpShown}
                aria-pressed={httpShown}
                onClick={() => (httpShown ? setSideOpen(false) : openSide("http"))}
              >
                <ArrowsLeftRight size={17} />
              </IconButton>
              <IconButton
                label={terminalShown ? "Hide Shared Terminal" : "Open Shared Terminal"}
                active={terminalShown}
                aria-pressed={terminalShown}
                onClick={() => (terminalShown ? setSideOpen(false) : openSide("terminal"))}
              >
                <TerminalWindow size={17} />
                {activeContainer?.running && <span className="live-dot" />}
              </IconButton>
            </>
          )}
        </div>
      </header>

      <div className={`body-row ${paneOpen && sideFull ? "pane-full" : ""}`}>
        <aside className={`sidebar ${rail ? "rail" : ""}`} aria-label="Navigation">
          <div className="sb-top">
            <button
              type="button"
              className={`sb-row ${screen.kind === "new_engagement" ? "active" : ""}`}
              aria-label="New engagement"
              data-tip={rail ? "New engagement" : undefined}
              onClick={() => {
                setSetupError(null);
                setScreen({ kind: "new_engagement" });
              }}
            >
              <span className="sb-left">
                <Plus size={15} />
                <span className="sb-text">New engagement</span>
              </span>
            </button>

            <div className="sb-head">Engagements</div>

            {engagements.length === 0 ? (
              <div className="sb-empty">No engagements yet.</div>
            ) : (
              engagements.map((eng) => {
                const isSelected = activeEngagementId === eng.id;
                const pendingCount = approvals.filter(
                  (item) => item.engagementId === eng.id,
                ).length;
                const st = containerStatuses[eng.id];
                const failed = Boolean(st?.selfTest && !st.selfTest.passed);
                // Only known once the engagement has been opened.
                const state = failed
                  ? "Firewall check failed"
                  : st?.running
                    ? "Container running"
                    : st
                      ? "Container not running"
                      : null;

                return (
                  <div key={eng.id}>
                    <button
                      type="button"
                      className={`sb-row ${isSelected ? "current" : "muted"}`}
                      aria-label={[
                        eng.name,
                        state,
                        pendingCount > 0 ? `${pendingCount} waiting for approval` : null,
                      ]
                        .filter(Boolean)
                        .join(", ")}
                      data-tip={
                        rail
                          ? [eng.name, state].filter(Boolean).join(" · ")
                          : state ?? undefined
                      }
                      onClick={() =>
                        setScreen({
                          kind: "engagement_plan",
                          engagementId: eng.id,
                        })
                      }
                    >
                      <span className="sb-left">
                        <span
                          className={`sdot ${failed ? "sdot-err" : st?.running ? "" : "sdot-idle"}`}
                        />
                        <span className="sb-initial">
                          {Array.from(eng.name)[0]?.toUpperCase()}
                        </span>
                        <span className="sb-text">{eng.name}</span>
                      </span>
                      {pendingCount > 0 && (
                        <span className="sb-count">{pendingCount}</span>
                      )}
                    </button>

                    {isSelected && (
                      <div className="sb-subs">
                        {ENGAGEMENT_PAGES.map(({ kind, Icon }) => {
                          // AI activity is opened from Chat and has no entry of its own.
                          const isCurrent =
                            screen.kind === kind ||
                            (kind === "engagement_chat" && screen.kind === "engagement_activity");
                          return (
                            <button
                              key={kind}
                              type="button"
                              className={`sb-sub ${isCurrent ? "active" : ""}`}
                              aria-label={PAGE_NAMES[kind]}
                              aria-current={isCurrent ? "page" : undefined}
                              data-tip={rail ? PAGE_NAMES[kind] : undefined}
                              onClick={() => setScreen({ kind, engagementId: eng.id })}
                            >
                              <span className="sb-left">
                                <Icon size={14} />
                                <span className="sb-text">{PAGE_NAMES[kind]}</span>
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>

          <div className="sb-foot">
            <button
              type="button"
              className={`sb-row ${screen.kind === "practice_labs" ? "active" : "muted"}`}
              aria-label="Practice labs"
              data-tip={rail ? "Practice labs" : undefined}
              onClick={() => {
                setLabError(null);
                setScreen({ kind: "practice_labs" });
              }}
            >
              <span className="sb-left">
                <Flask size={15} />
                <span className="sb-text">Practice labs</span>
              </span>
            </button>
            <button
              type="button"
              className={`sb-row ${screen.kind === "settings" ? "active" : "muted"}`}
              aria-label="Settings"
              data-tip={rail ? "Settings" : undefined}
              onClick={() => setScreen({ kind: "settings" })}
            >
              <span className="sb-left">
                <GearSix size={15} />
                <span className="sb-text">Settings</span>
              </span>
            </button>
          </div>
        </aside>

        <main className="center">
          {hoursQueue && hoursEngagement && (
            <HoursBanner
              name={hoursEngagement.name}
              queue={hoursQueue}
              onOpenScope={() =>
                setScreen({ kind: "engagement_scope", engagementId: hoursEngagement.id })
              }
            />
          )}

          {activeApproval && (
            <PermissionGateDock
              key={activeApproval.id}
              item={activeApproval}
              more={approvals.length - 1}
              otherEngagementName={otherApprovalEngagement}
              busy={resolvingApproval}
              errorMessage={approvalError}
              onDismissError={() => setApprovalError(null)}
              onAnswer={handleAnswerApproval}
            />
          )}

          {screen.kind === "welcome" && (
            <WelcomeView
              runtime={runtime}
              checkingRuntime={checkingRuntime}
              onCheckRuntime={() => void checkRuntime(settings.containerSocketOverride)}
              onNewEngagement={() => {
                setSetupError(null);
                setScreen({ kind: "new_engagement" });
              }}
              onOpenPracticeLabs={() => {
                setLabError(null);
                setScreen({ kind: "practice_labs" });
              }}
              onOpenSettings={() => setScreen({ kind: "settings" })}
            />
          )}

          {screen.kind === "new_engagement" && (
            <NewEngagementView
              draft={newDraft}
              onChangeDraft={setNewDraft}
              busy={creatingEngagement}
              errorMessage={setupError}
              onSubmit={handleCreateEngagement}
              onCancel={() => {
                setNewDraft(emptyEngagementDraft(settings.defaultContainerMode));
                if (engagements.length > 0) {
                  setScreen({
                    kind: "engagement_plan",
                    engagementId: engagements[0].id,
                  });
                } else {
                  setScreen({ kind: "welcome" });
                }
              }}
            />
          )}

          {screen.kind === "practice_labs" && (
            <PracticeLabsView
              labs={labs}
              runtime={runtime}
              busy={labBusy}
              progressLine={labProgress}
              errorMessage={labError}
              onLaunchJuiceShop={handleLaunchJuiceShop}
              onResetLab={handleResetLab}
              onOpenLabEngagement={(engId) => {
                setScreen({ kind: "engagement_plan", engagementId: engId });
                openSide("terminal");
              }}
              onOpenBrowser={handleOpenLabBrowser}
              onOpenSettings={() => setScreen({ kind: "settings" })}
            />
          )}

          {screen.kind === "engagement_plan" && activeEngagement && (
            <PlanChecklistView
              key={activeEngagement.id}
              engagement={activeEngagement}
              containerRunning={Boolean(activeContainer?.running)}
              refreshToken={assetsRefreshToken}
              lab={activeLab}
              labBusy={labBusy}
              onQueued={handleQueued}
              onJumpToBlock={handleJumpToBlock}
              onOpenBrowser={handleOpenLabBrowser}
              onResetLab={handleResetLab}
            />
          )}

          {screen.kind === "engagement_chat" && activeEngagement && (
            <ChatView
              key={activeEngagement.id}
              engagement={activeEngagement}
              containerRunning={Boolean(activeContainer?.running)}
              queue={activeQueue}
              startingContainer={provisioningId === activeEngagement.id}
              onStartContainer={() => void handleProvision(activeEngagement.id)}
              onShowOutput={handleJumpToBlock}
              onShowRequests={(id, title) =>
                handleShowRequests(activeEngagement.id, { id, title })
              }
              onOpenRequest={(id) => {
                openRequest(activeEngagement.id, id);
                openSide("http");
              }}
              onOpenActivity={() =>
                setScreen({ kind: "engagement_activity", engagementId: activeEngagement.id })
              }
              onOpenConnections={() => setScreen({ kind: "settings" })}
              onOpenScope={() =>
                setScreen({ kind: "engagement_scope", engagementId: activeEngagement.id })
              }
            />
          )}

          {screen.kind === "engagement_activity" && activeEngagement && (
            <AiActivityView
              key={activeEngagement.id}
              engagement={activeEngagement}
              onOpenChat={(threadId) => {
                if (threadId) openThread(activeEngagement.id, threadId);
                setScreen({ kind: "engagement_chat", engagementId: activeEngagement.id });
              }}
            />
          )}

          {screen.kind === "engagement_assets" && activeEngagement && (
            <FilesLoginsView
              key={activeEngagement.id}
              engagement={activeEngagement}
              containerRunning={Boolean(activeContainer?.running)}
              refreshToken={assetsRefreshToken}
              onShowRequests={(filter) => handleShowRequests(activeEngagement.id, filter)}
            />
          )}

          {screen.kind === "engagement_tools" && (
            <ToolsView
              key={activeEngagement?.id}
              engagement={activeEngagement}
              containerRunning={Boolean(activeContainer?.running)}
              refreshToken={assetsRefreshToken}
              onQueued={handleQueued}
            />
          )}

          {screen.kind === "engagement_scope" && activeEngagement && (
            <ScopeRulesView
              key={activeEngagement.id}
              engagement={activeEngagement}
              containerStatus={activeContainer}
              provisioning={provisioningId === activeEngagement.id}
              progressLine={provisioningId === activeEngagement.id ? progressLine : null}
              onUpdated={(updated) => {
                setEngagements((prev) =>
                  prev.map((item) => (item.id === updated.id ? updated : item)),
                );
                api
                  .getContainerStatus(updated.id)
                  .then((st) => {
                    setContainerStatuses((prev) => ({
                      ...prev,
                      [updated.id]: st,
                    }));
                  })
                  .catch((err) => {
                    console.error("[Dylen Rift] container status refresh error", err);
                  });
              }}
              onDeleted={(deletedId) => {
                const remaining = engagements.filter((item) => item.id !== deletedId);
                setEngagements(remaining);
                void refreshLabs();
                if (remaining.length > 0) {
                  setScreen({
                    kind: "engagement_plan",
                    engagementId: remaining[0].id,
                  });
                } else {
                  setSideOpen(false);
                  setScreen({ kind: "welcome" });
                }
                forgetQueue(deletedId);
                forgetHttp(deletedId);
              }}
              onProvision={handleProvision}
              onRunSelfTest={handleRunSelfTest}
            />
          )}

          {screen.kind === "settings" && (
            <SettingsView
              settings={settings}
              runtime={runtime}
              vaultStatus={vaultStatus}
              checkingRuntime={checkingRuntime}
              onSave={handleSaveSettings}
              onCheckRuntime={checkRuntime}
              onRefreshVault={refreshVault}
            />
          )}
        </main>

        {terminalEngagement && (
          <SidePane
            isOpen={paneOpen}
            view={sideView}
            full={paneOpen && sideFull}
            onView={setSideView}
            onFull={setSideFull}
            onClose={() => setSideOpen(false)}
            terminal={
              <TerminalPane
                key={terminalEngagement.id}
                ref={terminalRef}
                engagementId={terminalEngagement.id}
                containerRunning={Boolean(containerStatuses[terminalEngagement.id]?.running)}
                isOpen={terminalShown}
                themeKey={`${settings.orbitTheme}-${resolvedMode}-${settings.monochrome}`}
                queue={queues[terminalEngagement.id] ?? null}
                onBlockFinished={() => setAssetsRefreshToken((n) => n + 1)}
              />
            }
            http={
              <HttpView
                key={`http ${terminalEngagement.id}`}
                engagementId={terminalEngagement.id}
                queue={queues[terminalEngagement.id] ?? null}
                containerRunning={Boolean(containerStatuses[terminalEngagement.id]?.running)}
                startingContainer={provisioningId === terminalEngagement.id}
                onStartContainer={() => void handleProvision(terminalEngagement.id)}
                onOpenTerminal={() => setSideView("terminal")}
                onAskInChat={({ id, method, path }) => {
                  void prepareMention(terminalEngagement.id, {
                    label: `${method ?? "Connection"} ${path} (#${id})`,
                    mention: { kind: "request", id },
                  });
                  setScreen({ kind: "engagement_chat", engagementId: terminalEngagement.id });
                }}
              />
            }
          />
        )}
      </div>
      <TooltipLayer />
    </div>
  );
}
