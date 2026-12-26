import { useCallback, useEffect, useRef, useState } from "react";
import {
  Cube,
  Flask,
  FolderOpen,
  GearSix,
  ListChecks,
  Plus,
  ShieldCheck,
  SidebarSimple,
  SlidersHorizontal,
  TerminalWindow,
  Wrench,
} from "@phosphor-icons/react";
import { BrandMark } from "./components/BrandMark";
import { PermissionGateDock } from "./components/PermissionGateDock";
import { FilesLoginsView } from "./features/assets/FilesLoginsView";
import { PracticeLabsView } from "./features/labs/PracticeLabsView";
import { WelcomeView } from "./features/onboarding/WelcomeView";
import { PlanChecklistView } from "./features/plan/PlanChecklistView";
import { ScopeRulesView } from "./features/scope/ScopeRulesView";
import { SettingsView } from "./features/settings/SettingsView";
import { NewEngagementView } from "./features/setup/NewEngagementView";
import { TerminalPane, type TerminalPaneHandle } from "./features/terminal/TerminalPane";
import { ToolsView } from "./features/tools/ToolsView";
import { api, toUserError } from "./lib/api";
import type {
  AppSettings,
  ContainerIsolationMode,
  ContainerProvisionStatus,
  CreateEngagementInput,
  Engagement,
  NewEngagementDraft,
  PendingApproval,
  PermissionDecision,
  PracticeLabRecord,
  PrepareToolRunResult,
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
    autonomyMode: "co_pilot",
    logins: [],
  };
}

type ActiveScreen =
  | { kind: "welcome" }
  | { kind: "new_engagement" }
  | { kind: "practice_labs" }
  | { kind: "engagement_plan"; engagementId: string }
  | { kind: "engagement_assets"; engagementId: string }
  | { kind: "engagement_scope"; engagementId: string }
  | { kind: "engagement_tools"; engagementId: string }
  | { kind: "settings" };

const DEFAULT_SETTINGS: AppSettings = {
  orbitTheme: "classic",
  themeMode: "dark",
  defaultContainerMode: "shared",
  containerSocketOverride: null,
  disableWebkitDmabuf: false,
};

function screenEngagementId(screen: ActiveScreen): string | null {
  switch (screen.kind) {
    case "engagement_plan":
    case "engagement_assets":
    case "engagement_scope":
    case "engagement_tools":
      return screen.engagementId;
    default:
      return null;
  }
}

export function App() {
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [terminalOpen, setTerminalOpen] = useState(false);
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

  const [pendingApprovals, setPendingApprovals] = useState<PendingApproval[]>([]);
  const [resolvingApproval, setResolvingApproval] = useState(false);
  const [approvalError, setApprovalError] = useState<string | null>(null);

  const [creatingEngagement, setCreatingEngagement] = useState(false);
  const [setupError, setSetupError] = useState<string | null>(null);
  const [assetsRefreshToken, setAssetsRefreshToken] = useState(0);
  const [pendingDispatch, setPendingDispatch] = useState<{
    engagementId: string;
    toolId?: string | null;
    command: string;
    secretId?: string | null;
    planCheckId?: string | null;
  } | null>(null);

  const terminalRef = useRef<TerminalPaneHandle | null>(null);

  useEffect(() => {
    document.body.classList.toggle("theme-dark", settings.themeMode === "dark");
    document.body.setAttribute("data-orbit", settings.orbitTheme);
  }, [settings.orbitTheme, settings.themeMode]);

  const refreshApprovals = useCallback(async () => {
    try {
      const list = await api.listPendingApprovals(null);
      setPendingApprovals(list);
    } catch (err) {
      console.error("[Dylen Rift] failed to refresh approvals", err);
    }
  }, []);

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
          refreshApprovals(),
        ]);
      } catch (err) {
        console.error("[Dylen Rift] bootstrap error", err);
      }
    };
    void bootstrap();
  }, [checkRuntime, refreshApprovals]);

  const activeEngagementId = screenEngagementId(screen);
  const activeEngagement = activeEngagementId
    ? engagements.find((e) => e.id === activeEngagementId) ?? null
    : null;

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
    const saved = await api.saveSettings(next);
    setSettings(saved);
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
      await refreshLabs();
      const st = await api.getContainerStatus(res.engagement.id);
      setContainerStatuses((prev) => ({ ...prev, [res.engagement.id]: st }));
      setScreen({ kind: "engagement_plan", engagementId: res.engagement.id });
      setTerminalOpen(true);
    } catch (err) {
      setLabError(toUserError(err, "Could not launch OWASP Juice Shop lab."));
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

  const dispatchToTerminal = useCallback(
    async (params: {
      toolId?: string | null;
      command: string;
      secretId?: string | null;
      planCheckId?: string | null;
    }) => {
      setTerminalOpen(true);
      await terminalRef.current?.dispatchCommand(params);
    },
    [],
  );

  useEffect(() => {
    if (!pendingDispatch) return;
    if (activeEngagement?.id !== pendingDispatch.engagementId) return;
    if (!terminalRef.current) return;
    const item = pendingDispatch;
    setPendingDispatch(null);
    void dispatchToTerminal({
      toolId: item.toolId,
      command: item.command,
      secretId: item.secretId,
      planCheckId: item.planCheckId,
    });
  }, [activeEngagement?.id, dispatchToTerminal, pendingDispatch]);

  const handleToolRunPrepared = useCallback(
    async (result: PrepareToolRunResult) => {
      if (result.outcome === "needs_approval") {
        await refreshApprovals();
        setAssetsRefreshToken((n) => n + 1);
        return;
      }
      await dispatchToTerminal({
        toolId: result.toolId,
        command: result.command,
        secretId: result.secretId,
        planCheckId: result.planCheckId,
      });
    },
    [dispatchToTerminal, refreshApprovals],
  );

  const handleResolveApproval = async (
    approvalId: string,
    decision: PermissionDecision,
    editedCommand?: string | null,
  ) => {
    setResolvingApproval(true);
    setApprovalError(null);
    try {
      const approved = await api.resolveApproval({
        approvalId,
        decision,
        editedCommand,
      });
      await refreshApprovals();
      setAssetsRefreshToken((n) => n + 1);
      if (approved) {
        if (activeEngagementId === approved.engagementId && terminalRef.current) {
          await dispatchToTerminal({
            toolId: approved.toolId,
            command: approved.command,
            secretId: approved.secretId,
            planCheckId: approved.planCheckId,
          });
        } else {
          setPendingDispatch({
            engagementId: approved.engagementId,
            toolId: approved.toolId,
            command: approved.command,
            secretId: approved.secretId,
            planCheckId: approved.planCheckId,
          });
          setScreen({
            kind: "engagement_plan",
            engagementId: approved.engagementId,
          });
          setTerminalOpen(true);
        }
      }
    } catch (err) {
      setApprovalError(
        toUserError(err, "Could not apply that approval decision."),
      );
    } finally {
      setResolvingApproval(false);
    }
  };

  const handleJumpToBlock = (blockId: string) => {
    setTerminalOpen(true);
    requestAnimationFrame(() => {
      terminalRef.current?.showHistoryBlock(blockId);
    });
  };

  const activeApproval =
    (activeEngagement
      ? pendingApprovals.find((a) => a.engagementId === activeEngagement.id)
      : undefined) ?? pendingApprovals[0] ?? null;

  const pageTitle =
    screen.kind === "welcome"
      ? "Welcome"
      : screen.kind === "new_engagement"
        ? "New engagement"
        : screen.kind === "practice_labs"
          ? "Practice labs"
          : screen.kind === "settings"
            ? "Settings"
            : screen.kind === "engagement_plan"
              ? "Plan & checklist"
              : screen.kind === "engagement_assets"
                ? "Files & logins"
                : screen.kind === "engagement_tools"
                  ? "Tools"
                  : "Scope & rules";

  const activeContainer = activeEngagement
    ? containerStatuses[activeEngagement.id] ?? null
    : null;
  const activeLab = activeEngagement
    ? labs.find((l) => l.engagementId === activeEngagement.id) ?? null
    : null;

  return (
    <div className="app-frame">
      <header className="titlebar">
        <div className="tb-left">
          <button
            type="button"
            className={`icon-btn ${sidebarOpen ? "active" : ""}`}
            aria-label={sidebarOpen ? "Close left sidebar" : "Open left sidebar"}
            aria-pressed={sidebarOpen}
            title={sidebarOpen ? "Close left sidebar" : "Open left sidebar"}
            onClick={() => setSidebarOpen((v) => !v)}
          >
            <SidebarSimple size={17} />
          </button>

          <div className="brand-lockup">
            <BrandMark />
            <span className="brand-name">Dylen</span>
            <span className="brand-sub">Rift</span>
          </div>

          <div className="crumb">
            {activeEngagement && (
              <>
                <strong>{activeEngagement.name}</strong>
                <span className="crumb-sep">/</span>
              </>
            )}
            <span>{pageTitle}</span>
          </div>
        </div>

        <div className="tb-right">
          {activeEngagement && activeEngagement.scope.allowedTargets[0] && (
            <button
              type="button"
              className="scope-pill-btn"
              title="View Scope & Rules"
              onClick={() =>
                setScreen({
                  kind: "engagement_scope",
                  engagementId: activeEngagement.id,
                })
              }
            >
              <ShieldCheck size={14} weight="bold" />
              {activeEngagement.scope.allowedTargets[0]}
              {activeEngagement.scope.allowedTargets.length > 1
                ? ` +${activeEngagement.scope.allowedTargets.length - 1}`
                : ""}
            </button>
          )}

          {activeEngagement && (
            <button
              type="button"
              className={`pbtn btn-tight ${terminalOpen ? "term-btn-active" : ""}`}
              aria-pressed={terminalOpen}
              title={terminalOpen ? "Hide Shared Terminal" : "Open Shared Terminal"}
              onClick={() => setTerminalOpen((v) => !v)}
            >
              <TerminalWindow size={14} />
              Terminal
              {activeContainer?.running && <span className="live-dot" />}
            </button>
          )}

          <button
            type="button"
            className={`runtime-pill ${
              runtime?.available
                ? activeContainer?.running
                  ? "ok"
                  : ""
                : "warn"
            }`}
            title="Check container runtime settings"
            onClick={() => setScreen({ kind: "settings" })}
          >
            <Cube size={14} />
            {runtime?.available
              ? activeContainer?.running
                ? "Container running"
                : runtime.runtimeLabel
              : "Runtime offline"}
          </button>
        </div>
      </header>

      <div className="body-row">
        <aside className={`sidebar ${sidebarOpen ? "" : "closed"}`}>
          <div className="sb-top">
            <button
              type="button"
              className={`sb-row ${screen.kind === "new_engagement" ? "active" : ""}`}
              onClick={() => {
                setSetupError(null);
                setScreen({ kind: "new_engagement" });
              }}
            >
              <span className="sb-left">
                <Plus size={15} />
                New engagement
              </span>
            </button>

            <button
              type="button"
              className={`sb-row ${screen.kind === "practice_labs" ? "active" : ""}`}
              onClick={() => {
                setLabError(null);
                setScreen({ kind: "practice_labs" });
              }}
            >
              <span className="sb-left">
                <Flask size={15} />
                Practice labs
              </span>
            </button>

            <div className="sb-head">Engagements</div>

            {engagements.length === 0 ? (
              <div className="sb-empty">No engagements yet.</div>
            ) : (
              engagements.map((eng) => {
                const isSelected = activeEngagementId === eng.id;
                const pendingCount = pendingApprovals.filter(
                  (a) => a.engagementId === eng.id,
                ).length;
                const st = containerStatuses[eng.id];

                return (
                  <div key={eng.id}>
                    <button
                      type="button"
                      className={`sb-row ${isSelected ? "active" : ""}`}
                      onClick={() =>
                        setScreen({
                          kind: "engagement_plan",
                          engagementId: eng.id,
                        })
                      }
                    >
                      <span className="sb-left">
                        <span
                          className={`sdot ${
                            st?.running
                              ? ""
                              : st?.selfTest && !st.selfTest.passed
                                ? "sdot-err"
                                : "sdot-idle"
                          }`}
                        />
                        {eng.name}
                      </span>
                      {pendingCount > 0 && (
                        <span
                          className="sb-count sb-count-warn"
                          title={`${pendingCount} action waiting for approval`}
                        >
                          {pendingCount}
                        </span>
                      )}
                    </button>

                    {isSelected && (
                      <>
                        <button
                          type="button"
                          className={`sb-sub ${screen.kind === "engagement_plan" ? "active" : ""}`}
                          onClick={() =>
                            setScreen({
                              kind: "engagement_plan",
                              engagementId: eng.id,
                            })
                          }
                        >
                          <span className="sb-left">
                            <ListChecks size={14} />
                            Plan &amp; checklist
                          </span>
                        </button>
                        <button
                          type="button"
                          className={`sb-sub ${screen.kind === "engagement_assets" ? "active" : ""}`}
                          onClick={() =>
                            setScreen({
                              kind: "engagement_assets",
                              engagementId: eng.id,
                            })
                          }
                        >
                          <span className="sb-left">
                            <FolderOpen size={14} />
                            Files &amp; logins
                          </span>
                        </button>
                        <button
                          type="button"
                          className={`sb-sub ${screen.kind === "engagement_scope" ? "active" : ""}`}
                          onClick={() =>
                            setScreen({
                              kind: "engagement_scope",
                              engagementId: eng.id,
                            })
                          }
                        >
                          <span className="sb-left">
                            <SlidersHorizontal size={14} />
                            Scope &amp; rules
                          </span>
                        </button>
                        <button
                          type="button"
                          className={`sb-sub ${screen.kind === "engagement_tools" ? "active" : ""}`}
                          onClick={() =>
                            setScreen({
                              kind: "engagement_tools",
                              engagementId: eng.id,
                            })
                          }
                        >
                          <span className="sb-left">
                            <Wrench size={14} />
                            Tools
                          </span>
                        </button>
                      </>
                    )}
                  </div>
                );
              })
            )}
          </div>

          <div className="sb-foot">
            <button
              type="button"
              className={`sb-row ${screen.kind === "settings" ? "active" : "muted"}`}
              onClick={() => setScreen({ kind: "settings" })}
            >
              <span className="sb-left">
                <GearSix size={15} />
                Settings
              </span>
            </button>
          </div>
        </aside>

        <main className="center">
          {activeApproval && (
            <PermissionGateDock
              approval={activeApproval}
              busy={resolvingApproval}
              errorMessage={approvalError}
              onDismissError={() => setApprovalError(null)}
              onResolve={handleResolveApproval}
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
                setTerminalOpen(true);
              }}
              onOpenBrowser={handleOpenLabBrowser}
              onOpenSettings={() => setScreen({ kind: "settings" })}
            />
          )}

          {screen.kind === "engagement_plan" && activeEngagement && (
            <PlanChecklistView
              engagement={activeEngagement}
              containerRunning={Boolean(activeContainer?.running)}
              refreshToken={assetsRefreshToken}
              lab={activeLab}
              labBusy={labBusy}
              onToolRunPrepared={handleToolRunPrepared}
              onJumpToBlock={handleJumpToBlock}
              onOpenBrowser={handleOpenLabBrowser}
              onResetLab={handleResetLab}
            />
          )}

          {screen.kind === "engagement_assets" && activeEngagement && (
            <FilesLoginsView
              engagement={activeEngagement}
              containerRunning={Boolean(activeContainer?.running)}
              refreshToken={assetsRefreshToken}
            />
          )}

          {screen.kind === "engagement_tools" && (
            <ToolsView
              engagement={activeEngagement}
              containerRunning={Boolean(activeContainer?.running)}
              onToolRunPrepared={handleToolRunPrepared}
            />
          )}

          {screen.kind === "engagement_scope" && activeEngagement && (
            <ScopeRulesView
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
                  setTerminalOpen(false);
                  setScreen({ kind: "welcome" });
                }
                void refreshApprovals();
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
            />
          )}
        </main>

        {activeEngagement && (
          <TerminalPane
            ref={terminalRef}
            engagementId={activeEngagement.id}
            engagementName={activeEngagement.name}
            containerRunning={Boolean(activeContainer?.running)}
            isOpen={terminalOpen}
            themeMode={settings.themeMode}
            onBlockFinished={() => setAssetsRefreshToken((n) => n + 1)}
            onClose={() => setTerminalOpen(false)}
          />
        )}
      </div>
    </div>
  );
}
