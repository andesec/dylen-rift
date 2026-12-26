import { useState } from "react";
import {
  ArrowsLeftRight,
  Globe,
  Key,
  Play,
  Plus,
  ShareNetwork,
  Trash,
  WarningCircle,
} from "@phosphor-icons/react";
import type {
  AutonomyMode,
  CreateEngagementInput,
  NewEngagementDraft,
} from "../../lib/types";

interface NewEngagementViewProps {
  draft: NewEngagementDraft;
  onChangeDraft: (next: NewEngagementDraft) => void;
  busy: boolean;
  errorMessage: string | null;
  onSubmit: (input: CreateEngagementInput, startContainer: boolean) => Promise<void>;
  onCancel: () => void;
}

export function NewEngagementView({
  draft,
  onChangeDraft,
  busy,
  errorMessage,
  onSubmit,
  onCancel,
}: NewEngagementViewProps) {
  const [loginLabel, setLoginLabel] = useState("");
  const [loginUsername, setLoginUsername] = useState("");
  const [loginSecret, setLoginSecret] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);

  const patch = (partial: Partial<NewEngagementDraft>) => {
    onChangeDraft({ ...draft, ...partial });
  };

  const addAllowedTarget = () => {
    const trimmed = draft.allowedDraft.trim();
    if (!trimmed) return;
    const nextTargets = draft.allowedTargets.includes(trimmed)
      ? draft.allowedTargets
      : [...draft.allowedTargets, trimmed];
    patch({ allowedTargets: nextTargets, allowedDraft: "" });
    setValidationError(null);
  };

  const addExcludedTarget = () => {
    const trimmed = draft.excludedDraft.trim();
    if (!trimmed) return;
    const nextTargets = draft.excludedTargets.includes(trimmed)
      ? draft.excludedTargets
      : [...draft.excludedTargets, trimmed];
    patch({ excludedTargets: nextTargets, excludedDraft: "" });
  };

  const addLogin = () => {
    const label = loginLabel.trim();
    const username = loginUsername.trim();
    const secret = loginSecret;
    if (!label || !secret) {
      setValidationError("Each test login needs a label and a password or token.");
      return;
    }
    patch({
      logins: [
        ...draft.logins,
        { label, username, secret, notes: "Added during engagement setup" },
      ],
    });
    setLoginLabel("");
    setLoginUsername("");
    setLoginSecret("");
    setValidationError(null);
  };

  const handleSubmit = async (startContainer: boolean) => {
    const trimmedName = draft.name.trim();
    const pendingAllowed = draft.allowedDraft.trim();
    const finalAllowed =
      pendingAllowed && !draft.allowedTargets.includes(pendingAllowed)
        ? [...draft.allowedTargets, pendingAllowed]
        : draft.allowedTargets;
    const pendingExcluded = draft.excludedDraft.trim();
    const finalExcluded =
      pendingExcluded && !draft.excludedTargets.includes(pendingExcluded)
        ? [...draft.excludedTargets, pendingExcluded]
        : draft.excludedTargets;

    if (!trimmedName) {
      setValidationError("Give this engagement a clear name before starting.");
      return;
    }
    if (finalAllowed.length === 0) {
      setValidationError(
        "Add at least one authorized domain, IP, or CIDR range so scope can be enforced fail-closed.",
      );
      return;
    }

    setValidationError(null);
    await onSubmit(
      {
        name: trimmedName,
        preset: draft.preset,
        focusGoals: draft.focusGoals.trim(),
        containerMode: draft.containerMode,
        autonomyMode: draft.autonomyMode,
        scope: {
          allowedTargets: finalAllowed,
          excludedTargets: finalExcluded,
          passiveReconAllowlist: [],
          maxRequestsPerSec: 15,
          testingHours: { enabled: false, startHourUtc: 0, endHourUtc: 23 },
          discoveryPolicy: "auto_approved",
          activeScanPolicy: "ask_first",
          localAiOnly: draft.localAiOnly,
          autoPauseSpendUsd: 500,
          autoPauseSteps: 40,
        },
        initialLogins: draft.logins,
      },
      startContainer,
    );
  };

  return (
    <div className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">New Engagement</h1>
            <p className="sheet-sub">
              Define your authorized targets, exclusions, test logins, and isolation mode. Nothing is saved until you start.
            </p>
          </div>
          <div className="btn-group">
            <button type="button" className="pbtn pbtn-ghost" onClick={onCancel} disabled={busy}>
              Cancel
            </button>
            <button
              type="button"
              className="pbtn"
              disabled={busy}
              onClick={() => handleSubmit(false)}
            >
              Save only
            </button>
            <button
              type="button"
              className="pbtn pbtn-primary"
              disabled={busy}
              onClick={() => handleSubmit(true)}
            >
              <Play size={14} weight="fill" />
              {busy ? "Creating & starting…" : "Save & start container"}
            </button>
          </div>
        </div>

        {(validationError || errorMessage) && (
          <div className="notice notice-err" role="alert">
            <div className="notice-body">
              <div className="notice-title">
                <WarningCircle size={15} weight="fill" />
                Could not create engagement
              </div>
              <div className="notice-sub">{validationError ?? errorMessage}</div>
            </div>
          </div>
        )}

        <div className="sec-block">
          <div className="sec-label">Engagement type</div>
          <div className="preset-row" role="group" aria-label="Engagement type">
            <button
              type="button"
              className={`preset ${draft.preset === "web_app_api" ? "active" : ""}`}
              aria-pressed={draft.preset === "web_app_api"}
              onClick={() => patch({ preset: "web_app_api" })}
            >
              <div className="preset-name">
                <Globe size={15} />
                Web App &amp; API
              </div>
              <div className="preset-sub">OWASP WSTG web and API testing</div>
            </button>
            <button
              type="button"
              className={`preset ${draft.preset === "api_only" ? "active" : ""}`}
              aria-pressed={draft.preset === "api_only"}
              onClick={() => patch({ preset: "api_only" })}
            >
              <div className="preset-name">
                <ArrowsLeftRight size={15} />
                API Only
              </div>
              <div className="preset-sub">REST/GraphQL, BOLA &amp; JWTs</div>
            </button>
            <button
              type="button"
              className={`preset ${draft.preset === "internal_ad" ? "active" : ""}`}
              aria-pressed={draft.preset === "internal_ad"}
              onClick={() => patch({ preset: "internal_ad" })}
            >
              <div className="preset-name">
                <ShareNetwork size={15} />
                Internal / AD
              </div>
              <div className="preset-sub">Internal subnets &amp; service discovery</div>
            </button>
          </div>
        </div>

        <div className="sec-block">
          <div className="sec-label">1 · Target &amp; Scope</div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Engagement name</div>
              <div className="sr-desc">
                Used to isolate workspace files, saved credentials, and audit logs.
              </div>
            </div>
            <div className="sr-ctrl">
              <input
                type="text"
                className="field-in"
                value={draft.name}
                onChange={(e) => patch({ name: e.target.value })}
                placeholder="e.g. Acme Staging Q4"
                aria-label="Engagement name"
              />
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Allowed targets</div>
              <div className="sr-desc">
                Domains, wildcards (e.g. *.staging.acme.test), CIDRs (10.10.14.0/24), or exact host:port targets you have permission to test.
              </div>
            </div>
            <div className="chip-editor">
              <div className="tag-list">
                {draft.allowedTargets.map((target) => (
                  <span key={target} className="tag tag-allow">
                    {target}
                    <button
                      type="button"
                      className="tag-x"
                      aria-label={`Remove ${target}`}
                      onClick={() =>
                        patch({
                          allowedTargets: draft.allowedTargets.filter((t) => t !== target),
                        })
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
                  value={draft.allowedDraft}
                  onChange={(e) => patch({ allowedDraft: e.target.value })}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addAllowedTarget();
                    }
                  }}
                  placeholder="*.staging.acme.test or 10.10.14.0/24"
                  aria-label="Add allowed target"
                />
                <button type="button" className="pbtn" onClick={addAllowedTarget}>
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
                Excluded hosts are blocked at the container DNS and firewall layer; excluded URL paths (e.g. /admin/delete/*) are checked before commands run.
              </div>
            </div>
            <div className="chip-editor">
              <div className="tag-list">
                {draft.excludedTargets.map((target) => (
                  <span key={target} className="tag tag-deny">
                    {target}
                    <button
                      type="button"
                      className="tag-x"
                      aria-label={`Remove exclusion ${target}`}
                      onClick={() =>
                        patch({
                          excludedTargets: draft.excludedTargets.filter((t) => t !== target),
                        })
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
                  value={draft.excludedDraft}
                  onChange={(e) => patch({ excludedDraft: e.target.value })}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addExcludedTarget();
                    }
                  }}
                  placeholder="payments.acme.test or /admin/delete/*"
                  aria-label="Add exclusion"
                />
                <button type="button" className="pbtn" onClick={addExcludedTarget}>
                  <Plus size={14} />
                  Exclude
                </button>
              </div>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Focus &amp; goals</div>
              <div className="sr-desc">Plain-English priorities for this assessment.</div>
            </div>
            <div className="sr-ctrl">
              <input
                type="text"
                className="field-in"
                value={draft.focusGoals}
                onChange={(e) => patch({ focusGoals: e.target.value })}
                placeholder="e.g. Multi-tenant isolation, checkout, and JWT auth"
                aria-label="Focus and goals"
              />
            </div>
          </div>
        </div>

        <div className="sec-block">
          <div className="sec-label">2 · Test Accounts (OS Keychain Encrypted Vault)</div>
          <div className="sr-desc">
            Add two accounts (User A &amp; User B) to test access control cleanly. Secrets are sealed with your OS Keychain master key and never stored in plaintext.
          </div>

          {draft.logins.length > 0 && (
            <div className="data-list">
              {draft.logins.map((item, idx) => (
                <div className="drow" key={`${item.label}-${idx}`}>
                  <div className="drow-left">
                    <Key size={15} />
                    <div>
                      <div className="drow-name">{item.label}</div>
                      <div className="drow-sub">
                        {item.username || "Token / key"} · Sealed in encrypted vault on save
                      </div>
                    </div>
                  </div>
                  <button
                    type="button"
                    className="pbtn pbtn-ghost"
                    aria-label={`Remove ${item.label}`}
                    onClick={() =>
                      patch({ logins: draft.logins.filter((_, i) => i !== idx) })
                    }
                  >
                    <Trash size={14} />
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="login-form">
            <input
              type="text"
              className="field-in"
              value={loginLabel}
              onChange={(e) => setLoginLabel(e.target.value)}
              placeholder="Label (e.g. User A)"
              aria-label="Login label"
            />
            <input
              type="text"
              className="field-in"
              value={loginUsername}
              onChange={(e) => setLoginUsername(e.target.value)}
              placeholder="Username / email (optional)"
              aria-label="Login username"
            />
            <input
              type="password"
              className="field-in"
              value={loginSecret}
              onChange={(e) => setLoginSecret(e.target.value)}
              placeholder="Password, JWT, or API key"
              aria-label="Login password or token"
            />
            <button type="button" className="pbtn" onClick={addLogin}>
              <Plus size={14} />
              Add login
            </button>
          </div>
        </div>

        <div className="sec-block">
          <div className="sec-label">3 · Runtime, Privacy &amp; Mode</div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Container isolation</div>
              <div className="sr-desc">
                Shared runs immediately with separate per-engagement Linux users on a shared container network stack. Dedicated launches a separate container with full kernel network isolation.
              </div>
            </div>
            <div className="sr-ctrl">
              <div className="seg" role="group" aria-label="Container isolation">
                <button
                  type="button"
                  className={`seg-b ${draft.containerMode === "shared" ? "active" : ""}`}
                  aria-pressed={draft.containerMode === "shared"}
                  onClick={() => patch({ containerMode: "shared" })}
                >
                  Shared
                </button>
                <button
                  type="button"
                  className={`seg-b ${draft.containerMode === "dedicated" ? "active" : ""}`}
                  aria-pressed={draft.containerMode === "dedicated"}
                  onClick={() => patch({ containerMode: "dedicated" })}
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
                Keep 100% of engagement context off cloud AI providers from turn one.
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="switch"
                role="switch"
                aria-checked={draft.localAiOnly}
                aria-label="Local AI only"
                onClick={() => patch({ localAiOnly: !draft.localAiOnly })}
              />
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Starting autonomy mode</div>
              <div className="sr-desc">Choose how actively Rift guides or runs checks.</div>
            </div>
            <div className="sr-ctrl">
              <div className="seg" role="group" aria-label="Starting autonomy mode">
                {(
                  [
                    ["learn", "Learn"],
                    ["co_pilot", "Co-Pilot"],
                    ["autonomous", "Autonomous"],
                  ] as [AutonomyMode, string][]
                ).map(([mode, label]) => (
                  <button
                    key={mode}
                    type="button"
                    className={`seg-b ${draft.autonomyMode === mode ? "active" : ""}`}
                    aria-pressed={draft.autonomyMode === mode}
                    onClick={() => patch({ autonomyMode: mode })}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
