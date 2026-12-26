import { useEffect, useState } from "react";
import {
  ArrowClockwise,
  CheckCircle,
  Cube,
  Eye,
  EyeSlash,
  Key,
  LockSimple,
  Play,
  Plus,
  ShieldCheck,
  ShieldWarning,
  Trash,
  WarningCircle,
} from "@phosphor-icons/react";
import { api, toUserError } from "../../lib/api";
import type {
  AuditEntry,
  AuditOutcome,
  ContainerIsolationMode,
  ContainerProvisionStatus,
  Engagement,
  PermissionGrant,
  ScopeCheckResult,
  ScopePolicy,
  TierPolicyDefault,
  VaultSecretMeta,
} from "../../lib/types";

const AUDIT_LABELS: Record<AuditOutcome, string> = {
  allowed: "Allowed",
  blocked_by_scope: "Blocked by scope",
  denied_by_user: "Denied",
  grant_created: "Approval added",
  grant_revoked: "Approval revoked",
  firewall_self_test_passed: "Firewall passed",
  firewall_self_test_failed: "Firewall failed",
  secret_accessed: "Login viewed",
};

interface ScopeRulesViewProps {
  engagement: Engagement;
  containerStatus: ContainerProvisionStatus | null;
  provisioning: boolean;
  progressLine: string | null;
  onUpdated: (next: Engagement) => void;
  onDeleted: (engagementId: string) => void;
  onProvision: (engagementId: string) => Promise<void>;
  onRunSelfTest: (engagementId: string) => Promise<void>;
}

export function ScopeRulesView({
  engagement,
  containerStatus,
  provisioning,
  progressLine,
  onUpdated,
  onDeleted,
  onProvision,
  onRunSelfTest,
}: ScopeRulesViewProps) {
  const [scope, setScope] = useState<ScopePolicy>(engagement.scope);
  const [containerMode, setContainerMode] = useState<ContainerIsolationMode>(
    engagement.containerMode,
  );
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [allowedDraft, setAllowedDraft] = useState("");
  const [excludedDraft, setExcludedDraft] = useState("");
  const [scopeTestInput, setScopeTestInput] = useState("");
  const [scopeTestResult, setScopeTestResult] = useState<ScopeCheckResult | null>(null);

  const [grants, setGrants] = useState<PermissionGrant[]>([]);
  const [secrets, setSecrets] = useState<VaultSecretMeta[]>([]);
  const [revealed, setRevealed] = useState<Record<string, string>>({});
  const [auditEntries, setAuditEntries] = useState<AuditEntry[]>([]);

  const [newLabel, setNewLabel] = useState("");
  const [newUsername, setNewUsername] = useState("");
  const [newSecret, setNewSecret] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    setScope(engagement.scope);
    setContainerMode(engagement.containerMode);
    setDirty(false);
    setError(null);
    setScopeTestResult(null);
    setRevealed({});
    setConfirmDelete(false);
  }, [engagement]);

  const reloadSecurityState = async () => {
    try {
      const [g, s, a] = await Promise.all([
        api.listGrants(engagement.id),
        api.listVaultSecrets(engagement.id),
        api.listAuditEntries(engagement.id, 30),
      ]);
      setGrants(g);
      setSecrets(s);
      setAuditEntries(a);
    } catch (err) {
      setError(toUserError(err, "Could not load security records for this engagement."));
    }
  };

  useEffect(() => {
    void reloadSecurityState();
  }, [engagement.id, containerStatus?.running, containerStatus?.selfTest?.passed]);

  const mutateScope = (updater: (prev: ScopePolicy) => ScopePolicy) => {
    setScope((prev) => updater(prev));
    setDirty(true);
  };

  const handleSave = async () => {
    if (scope.allowedTargets.length === 0) {
      setError("Keep at least one allowed target so scope enforcement remains active.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const updated = await api.updateEngagementScope(
        engagement.id,
        scope,
        containerMode,
      );
      setDirty(false);
      onUpdated(updated);
      await reloadSecurityState();
    } catch (err) {
      setError(toUserError(err, "Could not save Scope & Rules."));
    } finally {
      setSaving(false);
    }
  };

  const handleAddAllowed = () => {
    const val = allowedDraft.trim();
    if (!val) return;
    if (!scope.allowedTargets.includes(val)) {
      mutateScope((prev) => ({
        ...prev,
        allowedTargets: [...prev.allowedTargets, val],
      }));
    }
    setAllowedDraft("");
  };

  const handleAddExcluded = () => {
    const val = excludedDraft.trim();
    if (!val) return;
    if (!scope.excludedTargets.includes(val)) {
      mutateScope((prev) => ({
        ...prev,
        excludedTargets: [...prev.excludedTargets, val],
      }));
    }
    setExcludedDraft("");
  };

  const handleTestScope = async () => {
    const target = scopeTestInput.trim();
    if (!target) return;
    setError(null);
    try {
      const res = await api.checkTargetScope(engagement.id, target);
      setScopeTestResult(res);
      await reloadSecurityState();
    } catch (err) {
      setError(toUserError(err, "Could not evaluate target against Scope Policy."));
    }
  };

  const handleRevokeGrant = async (grantId: string) => {
    setError(null);
    try {
      await api.revokeGrant(engagement.id, grantId);
      await reloadSecurityState();
    } catch (err) {
      setError(toUserError(err, "Could not revoke that approval."));
    }
  };

  const handleRevokeAll = async () => {
    setError(null);
    try {
      await api.revokeAllEngagementGrants(engagement.id);
      await reloadSecurityState();
    } catch (err) {
      setError(toUserError(err, "Could not revoke active approvals."));
    }
  };

  const handleAddSecret = async () => {
    if (!newLabel.trim() || !newSecret) {
      setError("Provide a label and password or token to save in the encrypted vault.");
      return;
    }
    setError(null);
    try {
      await api.addVaultSecret({
        engagementId: engagement.id,
        label: newLabel.trim(),
        username: newUsername.trim(),
        secret: newSecret,
        kind: "target_login",
        notes: "",
      });
      setNewLabel("");
      setNewUsername("");
      setNewSecret("");
      await reloadSecurityState();
    } catch (err) {
      setError(toUserError(err, "Could not save login to the OS Keychain vault."));
    }
  };

  const handleToggleReveal = async (secretId: string) => {
    if (revealed[secretId] !== undefined) {
      const copy = { ...revealed };
      delete copy[secretId];
      setRevealed(copy);
      return;
    }
    try {
      const value = await api.revealVaultSecret(engagement.id, secretId);
      setRevealed((prev) => ({ ...prev, [secretId]: value }));
      await reloadSecurityState();
    } catch (err) {
      setError(toUserError(err, "Could not unlock this credential from the vault."));
    }
  };

  const handleDeleteSecret = async (secretId: string) => {
    try {
      await api.deleteVaultSecret(engagement.id, secretId);
      const copy = { ...revealed };
      delete copy[secretId];
      setRevealed(copy);
      await reloadSecurityState();
    } catch (err) {
      setError(toUserError(err, "Could not remove this credential."));
    }
  };

  const handleDeleteEngagement = async () => {
    setError(null);
    try {
      await api.deleteEngagement(engagement.id);
      onDeleted(engagement.id);
    } catch (err) {
      setError(toUserError(err, "Could not delete this engagement."));
    }
  };

  const activeGrants = grants.filter((g) => !g.revokedAt);

  return (
    <div className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Scope &amp; Rules</h1>
            <p className="sheet-sub">
              Hard boundaries enforced in compiled code and inside your container runtime — never left to prompts.
            </p>
          </div>
          <div className="btn-group">
            <button
              type="button"
              className={`pbtn ${dirty ? "pbtn-primary" : ""}`}
              disabled={!dirty || saving}
              onClick={handleSave}
            >
              {saving ? "Saving…" : dirty ? "Save changes" : "Saved"}
            </button>
          </div>
        </div>

        {error && (
          <div className="notice notice-err" role="alert">
            <div className="notice-body">
              <div className="notice-title">
                <WarningCircle size={15} weight="fill" />
                Action could not complete
              </div>
              <div className="notice-sub">{error}</div>
            </div>
          </div>
        )}

        {/* Container & Fail-Closed Egress Self-Test Status */}
        <div className="sec-block">
          <div className="sec-label">Execution Runtime &amp; Egress Self-Test</div>
          <div
            className={`notice ${
              containerStatus?.running && containerStatus.selfTest?.passed
                ? "notice-ok"
                : containerStatus?.selfTest && !containerStatus.selfTest.passed
                  ? "notice-err"
                  : "notice-warn"
            }`}
          >
            <div className="notice-body">
              <div className="notice-title">
                <Cube size={16} weight="bold" />
                {containerStatus?.running
                  ? `${containerStatus.containerName} (${containerStatus.mode === "shared" ? "Shared" : "Dedicated"})`
                  : "Container not started yet"}
              </div>
              <div className="notice-sub">
                {provisioning && progressLine
                  ? progressLine
                  : containerStatus?.message ??
                    "Start the local container to isolate engagement files and activate container-level DNS and egress enforcement."}
              </div>
              {containerStatus?.selfTest && (
                <div className="notice-sub">
                  Firewall self-test ({containerStatus.selfTest.backend}):{" "}
                  <strong>{containerStatus.selfTest.passed ? "Passed" : "Blocked (fail-closed)"}</strong>{" "}
                  — {containerStatus.selfTest.diagnostic}
                </div>
              )}
              {provisioning && (
                <div className="prog-bar" aria-label="Container provisioning progress">
                  <div className="prog-fill prog-fill-50" />
                </div>
              )}
            </div>
            <div className="btn-group">
              <button
                type="button"
                className="pbtn pbtn-primary"
                disabled={provisioning}
                onClick={() => onProvision(engagement.id)}
              >
                {containerStatus?.running ? (
                  <>
                    <ArrowClockwise size={14} />
                    Sync / restart
                  </>
                ) : (
                  <>
                    <Play size={14} weight="fill" />
                    {provisioning ? "Provisioning…" : "Start container"}
                  </>
                )}
              </button>
              {containerStatus?.running && (
                <button
                  type="button"
                  className="pbtn"
                  disabled={provisioning}
                  onClick={() => onRunSelfTest(engagement.id)}
                >
                  <ShieldCheck size={14} />
                  Run firewall self-test
                </button>
              )}
            </div>
          </div>
        </div>

        {/* Scope Policy */}
        <div className="sec-block">
          <div className="sec-label">Scope</div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Allowed targets</div>
              <div className="sr-desc">
                Only these domains, CIDRs, and explicit host:port targets can receive traffic.
              </div>
            </div>
            <div className="chip-editor">
              <div className="tag-list">
                {scope.allowedTargets.map((target) => (
                  <span key={target} className="tag tag-allow">
                    {target}
                    <button
                      type="button"
                      className="tag-x"
                      aria-label={`Remove ${target}`}
                      onClick={() =>
                        mutateScope((prev) => ({
                          ...prev,
                          allowedTargets: prev.allowedTargets.filter((t) => t !== target),
                        }))
                      }
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
              <div className="chip-add-row">
                <input
                  type="text"
                  className="field-in field-mono"
                  value={allowedDraft}
                  onChange={(e) => setAllowedDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      handleAddAllowed();
                    }
                  }}
                  placeholder="Add domain, wildcard, or CIDR"
                  aria-label="Add allowed target"
                />
                <button type="button" className="pbtn" onClick={handleAddAllowed}>
                  <Plus size={14} />
                  Add
                </button>
              </div>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Do not touch</div>
              <div className="sr-desc">
                Excluded hosts block at container DNS/egress; excluded URL paths block pre-flight before execution.
              </div>
            </div>
            <div className="chip-editor">
              <div className="tag-list">
                {scope.excludedTargets.map((target) => (
                  <span key={target} className="tag tag-deny">
                    {target}
                    <button
                      type="button"
                      className="tag-x"
                      aria-label={`Remove exclusion ${target}`}
                      onClick={() =>
                        mutateScope((prev) => ({
                          ...prev,
                          excludedTargets: prev.excludedTargets.filter((t) => t !== target),
                        }))
                      }
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
              <div className="chip-add-row">
                <input
                  type="text"
                  className="field-in field-mono"
                  value={excludedDraft}
                  onChange={(e) => setExcludedDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      handleAddExcluded();
                    }
                  }}
                  placeholder="Add excluded host or /path/*"
                  aria-label="Add excluded target"
                />
                <button type="button" className="pbtn" onClick={handleAddExcluded}>
                  <Plus size={14} />
                  Exclude
                </button>
              </div>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Test a target against Scope Policy</div>
              <div className="sr-desc">
                {dirty
                  ? "Save your edits first so checks reflect the updated Scope & Rules."
                  : "Verify immediately whether a URL, domain, IP, or path is allowed or blocked."}
              </div>
            </div>
            <div className="chip-editor">
              <div className="chip-add-row">
                <input
                  type="text"
                  className="field-in field-mono"
                  value={scopeTestInput}
                  disabled={dirty}
                  onChange={(e) => setScopeTestInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      void handleTestScope();
                    }
                  }}
                  placeholder="https://api.staging.acme.test/admin/delete/1"
                  aria-label="Target URL or IP to test"
                />
                <button
                  type="button"
                  className="pbtn"
                  disabled={dirty}
                  onClick={handleTestScope}
                >
                  Check
                </button>
              </div>
              {scopeTestResult && (
                <span className={`tag ${scopeTestResult.allowed ? "tag-allow" : "tag-deny"}`}>
                  {scopeTestResult.allowed ? (
                    <CheckCircle size={13} weight="fill" />
                  ) : (
                    <ShieldWarning size={13} weight="fill" />
                  )}
                  {scopeTestResult.allowed ? "Allowed" : "Blocked"} · {scopeTestResult.reason}
                </span>
              )}
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Speed limit (requests / sec)</div>
              <div className="sr-desc">Maximum request rate applied to active tools.</div>
            </div>
            <div className="sr-ctrl">
              <input
                type="number"
                min={1}
                max={1000}
                className="field-sm"
                value={scope.maxRequestsPerSec}
                onChange={(e) => {
                  const n = Math.max(1, Number(e.target.value) || 1);
                  mutateScope((prev) => ({ ...prev, maxRequestsPerSec: n }));
                }}
                aria-label="Maximum requests per second"
              />
            </div>
          </div>
        </div>

        {/* Permissions & Safety */}
        <div className="sec-block">
          <div className="sec-label">Permissions &amp; Safety</div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Discovery tools</div>
              <div className="sr-desc">Safe in-scope subdomain lookup and service fingerprinting.</div>
            </div>
            <div className="sr-ctrl">
              <select
                className="field-select"
                value={scope.discoveryPolicy}
                aria-label="Discovery tools permission"
                onChange={(e) =>
                  mutateScope((prev) => ({
                    ...prev,
                    discoveryPolicy: e.target.value as TierPolicyDefault,
                  }))
                }
              >
                <option value="auto_approved">Auto-approved here</option>
                <option value="ask_first">Ask first</option>
              </select>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Active fuzzing &amp; scanning</div>
              <div className="sr-desc">ffuf, active Nuclei templates, and intrusive probes.</div>
            </div>
            <div className="sr-ctrl">
              <select
                className="field-select"
                value={scope.activeScanPolicy}
                aria-label="Active scanning permission"
                onChange={(e) =>
                  mutateScope((prev) => ({
                    ...prev,
                    activeScanPolicy: e.target.value as TierPolicyDefault,
                  }))
                }
              >
                <option value="ask_first">Ask first</option>
                <option value="auto_approved">Auto-approved here</option>
              </select>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Destructive or lockout actions</div>
              <div className="sr-desc">
                Password spraying, destructive payloads, and persistence cannot be pre-approved.
              </div>
            </div>
            <div className="sr-ctrl">
              <span className="tag tag-warn">
                <LockSimple size={12} weight="bold" />
                Always ask once
              </span>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Approved tools ({activeGrants.length})</div>
              <div className="sr-desc">
                {activeGrants.length === 0
                  ? "No tools currently auto-approved for this engagement."
                  : "Revoking takes effect immediately on the next queued command."}
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="pbtn pbtn-danger"
                disabled={activeGrants.length === 0}
                onClick={handleRevokeAll}
              >
                Revoke all
              </button>
            </div>
          </div>

          {activeGrants.length > 0 && (
            <div className="data-list">
              {activeGrants.map((grant) => (
                <div className="drow" key={grant.id}>
                  <div className="drow-left">
                    <ShieldCheck size={15} />
                    <div>
                      <div className="drow-name">{grant.toolId}</div>
                      <div className="drow-sub">
                        {grant.scope === "global_in_scope"
                          ? "Allowed always (in scope)"
                          : "Allowed in this engagement"}
                      </div>
                    </div>
                  </div>
                  <button
                    type="button"
                    className="pbtn pbtn-danger"
                    onClick={() => handleRevokeGrant(grant.id)}
                  >
                    Revoke
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Container isolation</div>
              <div className="sr-desc">
                {engagement.preset === "practice_lab"
                  ? "Practice Labs always run in a Dedicated Container on an isolated network."
                  : "Shared uses one container with per-engagement Linux user locks. Dedicated uses its own container and kernel network namespace."}
              </div>
            </div>
            <div className="sr-ctrl">
              <div className="seg" role="group" aria-label="Container isolation">
                <button
                  type="button"
                  className={`seg-b ${containerMode === "shared" ? "active" : ""}`}
                  aria-pressed={containerMode === "shared"}
                  disabled={engagement.preset === "practice_lab"}
                  title={
                    engagement.preset === "practice_lab"
                      ? "Practice Labs cannot share a container with client engagements"
                      : undefined
                  }
                  onClick={() => {
                    setContainerMode("shared");
                    setDirty(true);
                  }}
                >
                  Shared
                </button>
                <button
                  type="button"
                  className={`seg-b ${containerMode === "dedicated" ? "active" : ""}`}
                  aria-pressed={containerMode === "dedicated"}
                  onClick={() => {
                    setContainerMode("dedicated");
                    setDirty(true);
                  }}
                >
                  Dedicated
                </button>
              </div>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Local AI only</div>
              <div className="sr-desc">
                Deterministically blocks all cloud AI requests for this engagement.
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="switch"
                role="switch"
                aria-checked={scope.localAiOnly}
                aria-label="Local AI only"
                onClick={() =>
                  mutateScope((prev) => ({
                    ...prev,
                    localAiOnly: !prev.localAiOnly,
                  }))
                }
              />
            </div>
          </div>
        </div>

        {/* Encrypted Vault Logins */}
        <div className="sec-block">
          <div className="sec-label">Saved Logins · OS Keychain Encrypted Vault ({secrets.length})</div>
          <div className="sr-desc">
            Visible locally on demand; scrubbed automatically from saved logs, transcripts, and exports.
          </div>

          {secrets.length > 0 && (
            <div className="data-list">
              {secrets.map((sec) => (
                <div className="drow" key={sec.id}>
                  <div className="drow-left">
                    <Key size={15} />
                    <div>
                      <div className="drow-name">{sec.label}</div>
                      <div className="drow-sub">
                        {sec.username || "Secret"} · <span className="mono">{sec.handle}</span>
                      </div>
                      {revealed[sec.id] !== undefined && (
                        <div className="secret-reveal">{revealed[sec.id]}</div>
                      )}
                    </div>
                  </div>
                  <div className="btn-group">
                    <button
                      type="button"
                      className="pbtn"
                      onClick={() => handleToggleReveal(sec.id)}
                    >
                      {revealed[sec.id] !== undefined ? (
                        <>
                          <EyeSlash size={14} />
                          Hide
                        </>
                      ) : (
                        <>
                          <Eye size={14} />
                          Show
                        </>
                      )}
                    </button>
                    <button
                      type="button"
                      className="pbtn pbtn-danger"
                      aria-label={`Delete ${sec.label}`}
                      onClick={() => handleDeleteSecret(sec.id)}
                    >
                      <Trash size={14} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="login-form">
            <input
              type="text"
              className="field-in"
              value={newLabel}
              onChange={(e) => setNewLabel(e.target.value)}
              placeholder="Label (e.g. User B)"
              aria-label="New login label"
            />
            <input
              type="text"
              className="field-in"
              value={newUsername}
              onChange={(e) => setNewUsername(e.target.value)}
              placeholder="Username / email"
              aria-label="New login username"
            />
            <input
              type="password"
              className="field-in"
              value={newSecret}
              onChange={(e) => setNewSecret(e.target.value)}
              placeholder="Password, JWT, or API key"
              aria-label="New login secret"
            />
            <button type="button" className="pbtn" onClick={handleAddSecret}>
              <Plus size={14} />
              Save to vault
            </button>
          </div>
        </div>

        {/* Security Audit Log */}
        <div className="sec-block">
          <div className="sec-label">Security &amp; Scope Audit Ledger ({auditEntries.length})</div>
          {auditEntries.length === 0 ? (
            <div className="sr-desc">
              Scope blocks, permission decisions, and container firewall self-tests will appear here.
            </div>
          ) : (
            <div className="data-list">
              {auditEntries.map((entry) => (
                <div className="drow" key={entry.id}>
                  <div className="drow-left">
                    <div>
                      <div className="drow-name">{entry.detail}</div>
                      <div className="drow-sub">
                        {entry.target ? `${entry.target} · ` : ""}
                        {new Date(entry.createdAt).toLocaleString()}
                      </div>
                    </div>
                  </div>
                  <span
                    className={`tag ${
                      entry.outcome === "blocked_by_scope" ||
                      entry.outcome === "denied_by_user" ||
                      entry.outcome === "firewall_self_test_failed"
                        ? "tag-deny"
                        : entry.outcome === "grant_revoked"
                          ? "tag-warn"
                          : "tag-allow"
                    }`}
                  >
                    {AUDIT_LABELS[entry.outcome]}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Delete Engagement */}
        <div className="sec-block">
          <div className="sec-label">Danger Zone</div>
          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Delete engagement</div>
              <div className="sr-desc">
                Atomically removes this engagement, its vault credentials, grants, audit records, and isolated container workspace.
              </div>
            </div>
            <div className="sr-ctrl">
              {confirmDelete ? (
                <>
                  <button
                    type="button"
                    className="pbtn pbtn-ghost"
                    onClick={() => setConfirmDelete(false)}
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    className="pbtn pbtn-danger"
                    onClick={handleDeleteEngagement}
                  >
                    Confirm permanent delete
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="pbtn pbtn-danger"
                  onClick={() => setConfirmDelete(true)}
                >
                  <Trash size={14} />
                  Delete engagement
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
