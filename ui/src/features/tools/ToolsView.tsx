import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowClockwise,
  BookOpen,
  CircleNotch,
  Lightning,
  LockSimple,
  Play,
  Question,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { StateIcon } from "../../components/StateIcon";
import { api, toUserError } from "../../lib/api";
import type {
  Engagement,
  PermissionGrant,
  PrepareToolRunResult,
  ToolInventoryItem,
  VaultSecretMeta,
} from "../../lib/types";

interface ToolsViewProps {
  engagement: Engagement | null;
  containerRunning: boolean;
  /** Changes when approvals do, so each tool shows what will really happen. */
  refreshToken: number;
  onToolRunPrepared: (result: PrepareToolRunResult) => Promise<void>;
}

/** What happens when the tool is run: Scope & rules, plus anything the user already allowed. */
function approvalFor(
  skill: ToolInventoryItem["skill"],
  engagement: Engagement | null,
  grants: PermissionGrant[],
) {
  const tier = skill.defaultRiskTier;
  if (tier === "tier3_high_impact") {
    return { label: "Asks every time", icon: <LockSimple size={16} /> };
  }
  const allowedByScope =
    tier === "tier0_passive" ||
    (tier === "tier1_discovery" && engagement?.scope.discoveryPolicy === "auto_approved") ||
    (tier === "tier2_active_scan" && engagement?.scope.activeScanPolicy === "auto_approved");
  const granted = grants.some(
    (g) => !g.revokedAt && g.toolId.toLowerCase() === skill.id.toLowerCase() && g.tier >= tier,
  );
  return allowedByScope || granted
    ? { label: "Runs automatically", icon: <Lightning size={16} /> }
    : { label: "Asks first", icon: <Question size={16} /> };
}

export function ToolsView({
  engagement,
  containerRunning,
  refreshToken,
  onToolRunPrepared,
}: ToolsViewProps) {
  const [items, setItems] = useState<ToolInventoryItem[]>([]);
  const [secrets, setSecrets] = useState<VaultSecretMeta[]>([]);
  const [grants, setGrants] = useState<PermissionGrant[]>([]);
  const [target, setTarget] = useState("");
  const [selectedSecretId, setSelectedSecretId] = useState<string>("");
  const [busyTool, setBusyTool] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [activePlaybook, setActivePlaybook] = useState<{
    name: string;
    content: string;
  } | null>(null);
  const [playbookClosing, setPlaybookClosing] = useState(false);
  const playbookOpener = useRef<HTMLElement | null>(null);

  // Slides out first; the panel is removed when that animation ends.
  const closePlaybook = useCallback(() => {
    setPlaybookClosing(true);
    playbookOpener.current?.focus();
  }, []);

  useEffect(() => {
    if (!activePlaybook) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") closePlaybook();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [activePlaybook, closePlaybook]);

  const loadTools = useCallback(async () => {
    try {
      const list = await api.listTools(engagement?.id ?? null);
      setItems(list);
    } catch (err) {
      setError(toUserError(err, "Could not load tool inventory."));
    }
  }, [engagement?.id]);

  useEffect(() => {
    void loadTools();
  }, [loadTools, containerRunning]);

  useEffect(() => {
    if (!engagement) {
      setSecrets([]);
      setTarget("");
      setSelectedSecretId("");
      return;
    }
    setTarget(engagement.scope.allowedTargets[0] ?? "");
    setSelectedSecretId("");
    api
      .listVaultSecrets(engagement.id)
      .then(setSecrets)
      .catch(() => setSecrets([]));
  }, [engagement?.id]);

  useEffect(() => {
    if (!engagement) {
      setGrants([]);
      return;
    }
    api
      .listGrants(engagement.id)
      .then(setGrants)
      .catch(() => setGrants([]));
  }, [engagement?.id, refreshToken]);

  const handleRun = async (item: ToolInventoryItem) => {
    if (!engagement) {
      setError("Select or create an Engagement before running a tool.");
      return;
    }
    const rawTarget = target.trim();
    if (!rawTarget) {
      setError("Enter a scoped target host, domain, CIDR, or URL.");
      return;
    }
    let normalized = rawTarget;
    if (item.skill.targetKind === "url_with_fuzz_marker" && !rawTarget.includes("FUZZ")) {
      normalized = rawTarget.startsWith("http://") || rawTarget.startsWith("https://")
        ? `${rawTarget.replace(/\/+$/, "")}/FUZZ`
        : `http://${rawTarget.replace(/\/+$/, "")}/FUZZ`;
    } else if (
      item.skill.targetKind === "host_or_url" &&
      !rawTarget.startsWith("http://") &&
      !rawTarget.startsWith("https://")
    ) {
      normalized = `http://${rawTarget}`;
    } else if (item.skill.targetKind === "domain") {
      normalized = rawTarget
        .replace(/^https?:\/\//i, "")
        .split("/")[0]
        .split(":")[0];
    } else if (item.skill.targetKind === "host_or_cidr") {
      normalized = rawTarget.replace(/^https?:\/\//i, "").split("/")[0];
    }

    setBusyTool(item.skill.id);
    setError(null);
    try {
      const res = await api.prepareToolRun({
        engagementId: engagement.id,
        toolId: item.skill.id,
        target: normalized,
        secretId: item.skill.supportsAuthEnv && selectedSecretId ? selectedSecretId : null,
      });
      await onToolRunPrepared(res);
    } catch (err) {
      setError(toUserError(err, `Could not launch ${item.skill.name}.`));
    } finally {
      setBusyTool(null);
    }
  };

  return (
    <section className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Tools</h1>
            <p className="sheet-sub">
              {containerRunning
                ? "Every run stays inside Scope & rules and shows in Shared Terminal."
                : "Start the container in Scope & rules to run tools."}
            </p>
          </div>
          <IconButton label="Check versions again" onClick={() => void loadTools()}>
            <ArrowClockwise size={16} />
          </IconButton>
        </div>

        <div className="run-target">
          <label htmlFor="tool-target">Run against</label>
          <input
            id="tool-target"
            type="text"
            className="field-in wide field-mono"
            placeholder={
              engagement?.scope.allowedTargets[0] ?? "Host, domain, CIDR or URL"
            }
            value={target}
            onChange={(e) => setTarget(e.target.value)}
          />
          <select
            className="field-select"
            value={selectedSecretId}
            onChange={(e) => setSelectedSecretId(e.target.value)}
            aria-label="Saved login to use"
          >
            <option value="">Without a login</option>
            {secrets.map((sec) => (
              <option key={sec.id} value={sec.id}>
                As {sec.label}
              </option>
            ))}
          </select>
        </div>

        {error && (
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{error}</div>
          </div>
        )}

        <div className="legend">
          <span>
            <Lightning size={13} />
            Runs automatically
          </span>
          <span>
            <Question size={13} />
            Asks first
          </span>
          <span>
            <LockSimple size={13} />
            Asks every time
          </span>
        </div>

        <div className="data-list">
          {items.map((item) => {
            const approval = approvalFor(item.skill, engagement, grants);
            const busy = busyTool === item.skill.id;
            return (
              <div key={item.skill.id} className="drow">
                <div className="drow-left">
                  <StateIcon label={approval.label}>{approval.icon}</StateIcon>
                  <div className="drow-main">
                    <div className="drow-name">{item.skill.name}</div>
                    <div className="drow-sub">
                      {item.skill.summary}
                      {item.version ? ` · ${item.version}` : ""}
                    </div>
                  </div>
                </div>
                <div className="row-acts">
                  {item.checkedRuntime && !item.available && (
                    <span className="tag tag-red">Not installed</span>
                  )}
                  <IconButton
                    label={`${item.skill.name} playbook`}
                    onClick={(e) => {
                      playbookOpener.current = e.currentTarget;
                      setActivePlaybook({
                        name: item.skill.name,
                        content: item.skill.playbookMarkdown,
                      });
                    }}
                  >
                    <BookOpen size={16} />
                  </IconButton>
                  <IconButton
                    label={
                      engagement
                        ? `Run ${item.skill.name} in ${engagement.name}`
                        : `Run ${item.skill.name}`
                    }
                    disabled={!engagement || !containerRunning || busy}
                    onClick={() => void handleRun(item)}
                  >
                    {busy ? <CircleNotch size={16} className="spin" /> : <Play size={16} />}
                  </IconButton>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {activePlaybook && (
        <div
          className="drawer-backdrop"
          onClick={(e) => {
            if (e.target === e.currentTarget) closePlaybook();
          }}
        >
          <div
            className={`drawer-panel ${playbookClosing ? "closing" : ""}`}
            onAnimationEnd={(e) => {
              if (e.target !== e.currentTarget || !playbookClosing) return;
              setActivePlaybook(null);
              setPlaybookClosing(false);
            }}
            role="dialog"
            aria-modal="true"
            aria-label={`${activePlaybook.name} playbook`}
          >
            <div className="drawer-head">
              <strong>{activePlaybook.name} playbook</strong>
              <IconButton label="Close playbook" autoFocus onClick={closePlaybook}>
                <X size={16} />
              </IconButton>
            </div>
            <div className="drawer-body">{activePlaybook.content}</div>
          </div>
        </div>
      )}
    </section>
  );
}
