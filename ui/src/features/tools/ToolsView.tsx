import { useCallback, useEffect, useState } from "react";
import { BookOpen, Play, Wrench, X } from "@phosphor-icons/react";
import { api, toUserError } from "../../lib/api";
import type {
  Engagement,
  PrepareToolRunResult,
  ToolInventoryItem,
  VaultSecretMeta,
} from "../../lib/types";

interface ToolsViewProps {
  engagement: Engagement | null;
  containerRunning: boolean;
  onToolRunPrepared: (result: PrepareToolRunResult) => Promise<void>;
}

function tierBadge(tier: ToolInventoryItem["skill"]["defaultRiskTier"]) {
  switch (tier) {
    case "tier0_passive":
      return { label: "Passive", cls: "tag" };
    case "tier1_discovery":
      return { label: "Discovery", cls: "tag tag-allow" };
    case "tier2_active_scan":
      return { label: "Active scan · ask first", cls: "tag tag-warn" };
    case "tier3_high_impact":
      return { label: "High impact · always ask", cls: "tag tag-deny" };
  }
}

export function ToolsView({
  engagement,
  containerRunning,
  onToolRunPrepared,
}: ToolsViewProps) {
  const [items, setItems] = useState<ToolInventoryItem[]>([]);
  const [secrets, setSecrets] = useState<VaultSecretMeta[]>([]);
  const [target, setTarget] = useState("");
  const [selectedSecretId, setSelectedSecretId] = useState<string>("");
  const [busyTool, setBusyTool] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [activePlaybook, setActivePlaybook] = useState<{
    name: string;
    content: string;
  } | null>(null);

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
              Each tool has its own permission tier, playbook, and structured output parser. Runs always stay inside Scope &amp; Rules and appear visibly in Shared Terminal.
            </p>
          </div>
          <button type="button" className="pbtn" onClick={() => void loadTools()}>
            Refresh versions
          </button>
        </div>

        <div className="tool-run-bar">
          <input
            type="text"
            className="field-in field-mono"
            placeholder={
              engagement?.scope.allowedTargets[0] ?? "Target host, domain, CIDR, or URL"
            }
            value={target}
            onChange={(e) => setTarget(e.target.value)}
            aria-label="Target for tool run"
          />

          <select
            className="field-select"
            value={selectedSecretId}
            onChange={(e) => setSelectedSecretId(e.target.value)}
            aria-label="Optional saved login header"
          >
            <option value="">No auth header</option>
            {secrets.map((sec) => (
              <option key={sec.id} value={sec.id}>
                Use {sec.label}
              </option>
            ))}
          </select>
        </div>

        {error && (
          <div className="notice notice-err">
            <div className="notice-body">
              <div className="notice-sub">{error}</div>
            </div>
          </div>
        )}

        <div className="data-list">
          {items.map((item) => {
            const tier = tierBadge(item.skill.defaultRiskTier);
            return (
              <div key={item.skill.id} className="drow">
                <div className="drow-left">
                  <Wrench size={16} />
                  <div>
                    <div className="drow-name">
                      {item.skill.name}{" "}
                      <span className={tier.cls}>{tier.label}</span>{" "}
                      {item.checkedRuntime ? (
                        item.available ? (
                          <span className="tag tag-allow">Ready</span>
                        ) : (
                          <span className="tag tag-deny">Missing</span>
                        )
                      ) : (
                        <span className="tag">Container stopped</span>
                      )}
                    </div>
                    <div className="drow-sub">
                      {item.skill.summary}
                      {item.version ? ` · ${item.version}` : ""}
                    </div>
                  </div>
                </div>

                <div className="btn-group">
                  <button
                    type="button"
                    className="pbtn btn-tight"
                    onClick={() =>
                      setActivePlaybook({
                        name: item.skill.name,
                        content: item.skill.playbookMarkdown,
                      })
                    }
                  >
                    <BookOpen size={13} />
                    Playbook
                  </button>
                  <button
                    type="button"
                    className="pbtn pbtn-primary btn-tight"
                    disabled={!engagement || !containerRunning || busyTool === item.skill.id}
                    onClick={() => void handleRun(item)}
                  >
                    <Play size={13} />
                    {busyTool === item.skill.id ? "Checking…" : "Run"}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {activePlaybook && (
        <div
          className="drawer-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={`${activePlaybook.name} playbook`}
        >
          <div className="drawer-panel">
            <div className="drawer-head">
              <strong>{activePlaybook.name} playbook</strong>
              <button
                type="button"
                className="icon-btn"
                aria-label="Close playbook"
                onClick={() => setActivePlaybook(null)}
              >
                <X size={16} />
              </button>
            </div>
            <div className="drawer-body">{activePlaybook.content}</div>
          </div>
        </div>
      )}
    </section>
  );
}
