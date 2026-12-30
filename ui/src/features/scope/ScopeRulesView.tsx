import { useEffect, useState } from "react";
import {
  ArrowClockwise,
  Check,
  CheckCircle,
  Cube,
  LockSimple,
  Play,
  ShieldCheck,
  Trash,
  WarningCircle,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { Fold } from "../../components/Fold";
import { Segmented } from "../../components/Segmented";
import { StateIcon } from "../../components/StateIcon";
import { LimitRow, TestingHoursRow } from "./RuleRows";
import { TargetList } from "../../components/TargetList";
import { api, toUserError } from "../../lib/api";
import { requestGrantName } from "../../lib/requestGrant";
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
  secret_accessed: "Login used",
  testing_hours_changed: "Hours changed",
  personal_data_changed: "Privacy changed",
};

const AUDIT_LIMIT = 30;

/** The same list as in the app's core. */
const PUBLIC_LOOKUP_SITES = [
  "crt.sh",
  "api.hackertarget.com",
  "rapiddns.io",
  "web.archive.org",
] as const;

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
  const [auditEntries, setAuditEntries] = useState<AuditEntry[]>([]);
  const [logins, setLogins] = useState<VaultSecretMeta[]>([]);

  const [confirmDelete, setConfirmDelete] = useState(false);

  useEffect(() => {
    setScope(engagement.scope);
    setContainerMode(engagement.containerMode);
    setDirty(false);
    setScopeTestResult(null);
    setConfirmDelete(false);
  }, [engagement]);

  const reloadSecurityState = async () => {
    try {
      const [g, a, l] = await Promise.all([
        api.listGrants(engagement.id),
        api.listAuditEntries(engagement.id, AUDIT_LIMIT),
        api.listVaultSecrets(engagement.id),
      ]);
      setLogins(l);
      setGrants(g);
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
      const { engagement: updated, containerProblem } = await api.updateEngagementScope(
        engagement.id,
        scope,
        containerMode,
      );
      setDirty(false);
      onUpdated(updated);
      await reloadSecurityState();
      if (containerProblem) {
        setError(`Saved, but the running container didn’t take the new rules. Nothing runs in it until it does. ${containerProblem}`);
      }
    } catch (err) {
      setError(toUserError(err, "Could not save Scope & rules."));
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
      setError(toUserError(err, "Could not check that address."));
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
  const firewallFailed = Boolean(
    containerStatus?.selfTest && !containerStatus.selfTest.passed,
  );

  return (
    <div className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Scope &amp; rules</h1>
            <p className="sheet-sub">
              Enforced by the app and the container’s network, so an AI can’t override them.
            </p>
          </div>
          <button
            type="button"
            className={`pbtn ${dirty ? "pbtn-primary" : ""}`}
            disabled={!dirty || saving}
            onClick={() => void handleSave()}
          >
            <Check size={14} />
            {saving ? "Saving…" : dirty ? "Save changes" : "Saved"}
          </button>
        </div>

        {error && (
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{error}</div>
          </div>
        )}

        {/* Container & fail-closed firewall check */}
        <div className="sec-block">
          <div className="sec-label">Container</div>
          <div className="setting-row">
            <div className="drow-left">
              <StateIcon
                label={
                  firewallFailed
                    ? "Firewall check failed"
                    : containerStatus?.running
                      ? "Running"
                      : "Not running"
                }
                tone={firewallFailed ? "red" : containerStatus?.running ? "accent" : "quiet"}
              >
                {firewallFailed ? <WarningCircle size={16} /> : <Cube size={16} />}
              </StateIcon>
              <div className="drow-main">
                <div className="sr-name">
                  {containerStatus?.running
                    ? `${containerStatus.containerName} · ${containerStatus.mode === "shared" ? "Shared" : "Dedicated"}`
                    : "Not started"}
                </div>
                <div className="sr-desc" role="status">
                  {provisioning && progressLine
                    ? progressLine
                    : containerStatus?.message ??
                      "Start it to run tools and turn on the network firewall."}
                </div>
                {containerStatus?.selfTest && (
                  <div className="sr-desc">
                    {containerStatus.selfTest.passed
                      ? "Firewall check passed"
                      : "Firewall check failed. Don’t run tools until it passes"}{" "}
                    ({containerStatus.selfTest.backend}) · {containerStatus.selfTest.diagnostic}
                  </div>
                )}
              </div>
            </div>
            <div className="btn-group">
              {containerStatus?.running && (
                <IconButton
                  label="Check the firewall again"
                  disabled={provisioning}
                  onClick={() => void onRunSelfTest(engagement.id)}
                >
                  <ShieldCheck size={16} />
                </IconButton>
              )}
              <button
                type="button"
                className={`pbtn ${containerStatus?.running ? "" : "pbtn-primary"}`}
                disabled={provisioning}
                onClick={() => void onProvision(engagement.id)}
              >
                {containerStatus?.running ? (
                  <ArrowClockwise size={14} className={provisioning ? "spin" : ""} />
                ) : (
                  <Play size={14} />
                )}
                {containerStatus?.running
                  ? "Restart"
                  : provisioning
                    ? "Starting…"
                    : "Start container"}
              </button>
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
                Only these can receive traffic.
              </div>
            </div>
            <TargetList
              targets={scope.allowedTargets}
              draft={allowedDraft}
              addLabel="Add target"
              placeholder="Domain, wildcard or IP range"
              onDraftChange={setAllowedDraft}
              onAdd={handleAddAllowed}
              onRemove={(target) =>
                mutateScope((prev) => ({
                  ...prev,
                  allowedTargets: prev.allowedTargets.filter((t) => t !== target),
                }))
              }
            />
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Do not touch</div>
              <div className="sr-desc">
                Hosts are blocked at the network. Paths are blocked at the Gateway, which checks every web request.
              </div>
            </div>
            <TargetList
              targets={scope.excludedTargets}
              draft={excludedDraft}
              addLabel="Exclude"
              placeholder="Host or /path/*"
              onDraftChange={setExcludedDraft}
              onAdd={handleAddExcluded}
              onRemove={(target) =>
                mutateScope((prev) => ({
                  ...prev,
                  excludedTargets: prev.excludedTargets.filter((t) => t !== target),
                }))
              }
            />
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Try a target</div>
              {scopeTestResult ? (
                <div className="sr-desc" role="status">
                  <strong>{scopeTestResult.allowed ? "Allowed" : "Blocked"}</strong> ·{" "}
                  {scopeTestResult.reason}
                </div>
              ) : (
                <div className="sr-desc">
                  {dirty
                    ? "Save your changes first."
                    : "See whether an address would be allowed. Nothing is sent."}
                </div>
              )}
            </div>
            <div className="sr-ctrl">
              <input
                type="text"
                className="field-in field-mono"
                value={scopeTestInput}
                disabled={dirty}
                onChange={(e) => {
                  setScopeTestInput(e.target.value);
                  setScopeTestResult(null);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void handleTestScope();
                  }
                }}
                placeholder="https://api.staging.acme.test/admin"
                aria-label="Address to try"
              />
              <button
                type="button"
                className="pbtn"
                disabled={dirty || !scopeTestInput.trim()}
                onClick={() => void handleTestScope()}
              >
                Check
              </button>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Speed limit</div>
              <div className="sr-desc">
                Requests per second for everything in this engagement together: tools, commands and your own requests. What comes too early waits. Everything leaves through Rift’s Gateway, which also keeps commands in scope and off excluded paths. A connection such as SSH counts once, and what is inside it can’t be checked.
              </div>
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

        <div className="sec-block">
          <div className="sec-label">When and how far</div>
          <TestingHoursRow
            hours={scope.testingHours}
            onChange={(testingHours) => mutateScope((prev) => ({ ...prev, testingHours }))}
          />
          <LimitRow
            name="Pause after steps"
            description="The agent stops and waits for you after this many steps for one message."
            value={scope.autoPauseSteps}
            usual={40}
            onChange={(autoPauseSteps) => mutateScope((prev) => ({ ...prev, autoPauseSteps }))}
          />
          <LimitRow
            name="Pause after spending"
            description="In US dollars, for one message. Only counts models whose cost Rift knows."
            unit="$"
            value={scope.autoPauseSpendUsd === null ? null : scope.autoPauseSpendUsd / 100}
            usual={5}
            onChange={(dollars) =>
              mutateScope((prev) => ({
                ...prev,
                autoPauseSpendUsd: dollars === null ? null : Math.round(dollars * 100),
              }))
            }
          />
        </div>

        {/* Permissions & Safety */}
        <div className="sec-block">
          <div className="sec-label">Permissions &amp; safety</div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Discovery tools</div>
              <div className="sr-desc">Subdomain lookup, service fingerprinting, and requests of the agent that only look around.</div>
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
              <div className="sr-desc">ffuf, Nuclei and other active checks, and requests of the agent that test something. A request that changes something always asks.</div>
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
                Password spraying, destructive payloads and persistence.
              </div>
            </div>
            <div className="sr-ctrl">
              <span className="tag">
                <LockSimple size={13} />
                Ask every time
              </span>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Approvals ({activeGrants.length})</div>
              <div className="sr-desc">
                {activeGrants.length === 0
                  ? "None. Tools and the agent’s requests follow the rules above."
                  : "These go ahead without asking. Revoking applies from the next one on."}
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="pbtn pbtn-danger"
                disabled={activeGrants.length === 0}
                onClick={() => void handleRevokeAll()}
              >
                <X size={14} />
                Revoke all
              </button>
            </div>
          </div>

          {activeGrants.length > 0 && (
            <div className="data-list">
              {activeGrants.map((grant) => (
                <div className="drow" key={grant.id}>
                  <div className="drow-left">
                    <CheckCircle size={16} />
                    <div className="drow-main">
                      <div className="drow-name">
                        {requestGrantName(
                          grant.toolId,
                          grant.tier,
                          (id) => logins.find((login) => login.id === id)?.label ?? null,
                        ) ?? grant.toolId}
                      </div>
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
                    onClick={() => void handleRevokeGrant(grant.id)}
                  >
                    <X size={14} />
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
                  ? "Practice labs always get their own container and network."
                  : "Shared starts fastest and gives each engagement its own Linux user. Dedicated also separates the network."}
              </div>
            </div>
            <div className="sr-ctrl">
              <Segmented<ContainerIsolationMode>
                label="Container isolation"
                value={containerMode}
                options={[
                  {
                    value: "shared",
                    label: "Shared",
                    disabled: engagement.preset === "practice_lab",
                  },
                  { value: "dedicated", label: "Dedicated" },
                ]}
                onChange={(next) => {
                  setContainerMode(next);
                  setDirty(true);
                }}
              />
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Public lookup sites</div>
              <div className="sr-desc">
                Lets Subfinder ask {PUBLIC_LOOKUP_SITES.join(", ")} which subdomains they know. They learn which domain you are looking at. They never become a target.
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="switch"
                role="switch"
                aria-checked={scope.passiveReconAllowlist.length > 0}
                aria-label="Public lookup sites"
                onClick={() =>
                  mutateScope((prev) => ({
                    ...prev,
                    passiveReconAllowlist:
                      prev.passiveReconAllowlist.length > 0 ? [] : [...PUBLIC_LOOKUP_SITES],
                  }))
                }
              />
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Local AI only</div>
              <div className="sr-desc">
                Never send anything from this engagement to a cloud AI provider.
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

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Hide personal data from AI</div>
              <div className="sr-desc">
                Replaces names, addresses, phone numbers, and ID, card and health data from targets with stand-ins such as [EMAIL_1]. You still see the real values. It isn’t complete: a name in running text gets through. For real customer or patient data, use Local AI only.
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="switch"
                role="switch"
                aria-checked={scope.hidePersonalData}
                aria-label="Hide personal data from AI"
                onClick={() =>
                  mutateScope((prev) => ({
                    ...prev,
                    hidePersonalData: !prev.hidePersonalData,
                  }))
                }
              />
            </div>
          </div>
        </div>

        {/* Security audit log */}
        <Fold
          title="Security log"
          meta={
            auditEntries.length === AUDIT_LIMIT ? `Latest ${AUDIT_LIMIT}` : auditEntries.length
          }
        >
          {auditEntries.length === 0 ? (
            <p className="hint">Blocked targets, approvals and firewall checks show up here.</p>
          ) : (
            <div className="data-list">
              {auditEntries.map((entry) => (
                <div className="drow" key={entry.id}>
                  <div className="drow-main">
                    <div className="drow-name">{entry.detail}</div>
                    <div className="drow-sub">
                      {entry.target ? `${entry.target} · ` : ""}
                      {new Date(entry.createdAt).toLocaleString()}
                    </div>
                  </div>
                  <span
                    className={`tag ${entry.outcome === "firewall_self_test_failed" ? "tag-red" : ""}`}
                  >
                    {AUDIT_LABELS[entry.outcome]}
                  </span>
                </div>
              ))}
            </div>
          )}
        </Fold>

        <div className="setting-row">
          <div className="sr-info">
            <div className="sr-name">Delete engagement</div>
            <div className="sr-desc">
              Removes its files, logins, approvals and logs. This can’t be undone.
            </div>
          </div>
          <div className="sr-ctrl">
            {confirmDelete ? (
              <>
                <button
                  type="button"
                  className="pbtn pbtn-quiet"
                  onClick={() => setConfirmDelete(false)}
                >
                  <X size={14} />
                  Cancel
                </button>
                <button
                  type="button"
                  className="pbtn pbtn-danger"
                  onClick={() => void handleDeleteEngagement()}
                >
                  <Trash size={14} />
                  Delete permanently
                </button>
              </>
            ) : (
              <button
                type="button"
                className="pbtn pbtn-danger"
                onClick={() => setConfirmDelete(true)}
              >
                <Trash size={14} />
                Delete…
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
