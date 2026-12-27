import { useState } from "react";
import {
  ArrowsLeftRight,
  Check,
  Globe,
  Key,
  Play,
  Plus,
  ShareNetwork,
  Trash,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { Segmented } from "../../components/Segmented";
import { ShortSecretHint } from "../../components/ShortSecretHint";
import { TargetList } from "../../components/TargetList";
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

    // An account that is filled in but not added yet counts, just like a typed target.
    const logins =
      loginLabel.trim() && loginSecret
        ? [
            ...draft.logins,
            {
              label: loginLabel.trim(),
              username: loginUsername.trim(),
              secret: loginSecret,
              notes: "Added during engagement setup",
            },
          ]
        : draft.logins;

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
        initialLogins: logins,
      },
      startContainer,
    );
  };

  const allowedCount = draft.allowedTargets.length;

  return (
    <>
      <div className="sheet">
        <div className="sheet-inner">
          <div className="sheet-head">
            <div>
              <h1 className="sheet-title">New engagement</h1>
              <p className="sheet-sub">
                Set what you’re allowed to test. Nothing is saved until you start.
              </p>
            </div>
          </div>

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
                <div className="preset-sub">OWASP WSTG checklist</div>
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
                <div className="preset-sub">OpenAPI, BOLA &amp; JWTs</div>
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
                <div className="preset-sub">Subnets &amp; service discovery</div>
              </button>
            </div>
          </div>

          <div className="sec-block">
            <div className="sec-label">Target &amp; scope</div>

            <div className="setting-row">
              <div className="sr-info">
                <div className="sr-name">Engagement name</div>
                <div className="sr-desc">
                  Keeps its files, logins and logs apart from other engagements.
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
                  Domains, wildcards, IP ranges or host:port you have permission to test.
                </div>
              </div>
              <TargetList
                targets={draft.allowedTargets}
                draft={draft.allowedDraft}
                addLabel="Add target"
                placeholder="*.staging.acme.test or 10.10.14.0/24"
                onDraftChange={(next) => patch({ allowedDraft: next })}
                onAdd={addAllowedTarget}
                onRemove={(target) =>
                  patch({
                    allowedTargets: draft.allowedTargets.filter((t) => t !== target),
                  })
                }
              />
            </div>

            <div className="setting-row">
              <div className="sr-info">
                <div className="sr-name">Do not touch</div>
                <div className="sr-desc">
                  Hosts are blocked at the network. Paths, such as /admin/delete/*, are checked before a command runs.
                </div>
              </div>
              <TargetList
                targets={draft.excludedTargets}
                draft={draft.excludedDraft}
                addLabel="Exclude"
                placeholder="payments.acme.test or /admin/delete/*"
                onDraftChange={(next) => patch({ excludedDraft: next })}
                onAdd={addExcludedTarget}
                onRemove={(target) =>
                  patch({
                    excludedTargets: draft.excludedTargets.filter((t) => t !== target),
                  })
                }
              />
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
            <div className="sec-label">Test accounts</div>
            <div className="sr-desc">
              Add two, such as User A and User B, to check whether one can see the other’s data. Encrypted on this computer.
            </div>

            {draft.logins.length > 0 && (
              <div className="data-list">
                {draft.logins.map((item, idx) => (
                  <div className="drow" key={`${item.label}-${idx}`}>
                    <div className="drow-left">
                      <Key size={15} />
                      <div className="drow-main">
                        <div className="drow-name">{item.label}</div>
                        <div className="drow-sub">{item.username || "Token or API key"}</div>
                      </div>
                    </div>
                    <IconButton
                      label={`Remove ${item.label}`}
                      onClick={() =>
                        patch({ logins: draft.logins.filter((_, i) => i !== idx) })
                      }
                    >
                      <Trash size={16} />
                    </IconButton>
                  </div>
                ))}
              </div>
            )}

            <div className="inline-form">
              <input
                type="text"
                className="field-in"
                value={loginLabel}
                onChange={(e) => setLoginLabel(e.target.value)}
                placeholder="Name, such as User A"
                aria-label="Login label"
              />
              <input
                type="text"
                className="field-in"
                value={loginUsername}
                onChange={(e) => setLoginUsername(e.target.value)}
                placeholder="Username (optional)"
                aria-label="Login username"
              />
              <input
                type="password"
                className="field-in"
                value={loginSecret}
                onChange={(e) => setLoginSecret(e.target.value)}
                placeholder="Password or token"
                aria-label="Login password or token"
              />
              <button type="button" className="pbtn" onClick={addLogin}>
                <Plus size={14} />
                Add login
              </button>
              <ShortSecretHint secret={loginSecret} />
            </div>
          </div>

          <div className="sec-block">
            <div className="sec-label">Runtime, privacy &amp; mode</div>

            <div className="setting-row">
              <div className="sr-info">
                <div className="sr-name">Container isolation</div>
                <div className="sr-desc">
                  Shared starts fastest and gives each engagement its own Linux user. Dedicated also separates the network.
                </div>
              </div>
              <div className="sr-ctrl">
                <Segmented
                  label="Container isolation"
                  value={draft.containerMode}
                  options={[
                    { value: "shared", label: "Shared" },
                    { value: "dedicated", label: "Dedicated" },
                  ]}
                  onChange={(containerMode) => patch({ containerMode })}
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
                  aria-checked={draft.localAiOnly}
                  aria-label="Local AI only"
                  onClick={() => patch({ localAiOnly: !draft.localAiOnly })}
                />
              </div>
            </div>

            <div className="setting-row">
              <div className="sr-info">
                <div className="sr-name">Starting mode</div>
                <div className="sr-desc">How much Rift explains, and how much it does by itself.</div>
              </div>
              <div className="sr-ctrl">
                <Segmented<AutonomyMode>
                  label="Starting mode"
                  value={draft.autonomyMode}
                  options={[
                    { value: "learn", label: "Learn" },
                    { value: "co_pilot", label: "Co-Pilot" },
                    { value: "autonomous", label: "Autonomous" },
                  ]}
                  onChange={(autonomyMode) => patch({ autonomyMode })}
                />
              </div>
            </div>
          </div>
        </div>
      </div>

      <div className="action-bar">
        <div className="action-inner">
          <span
            className={validationError || errorMessage || allowedCount === 0 ? "warn" : ""}
            role={validationError || errorMessage ? "alert" : undefined}
          >
            {validationError ??
              errorMessage ??
              (allowedCount === 0
                ? "No allowed targets yet, so nothing can be tested."
                : `${allowedCount} allowed ${allowedCount === 1 ? "target" : "targets"} · ${draft.excludedTargets.length} excluded`)}
          </span>
          <div className="btn-group">
            <button type="button" className="pbtn pbtn-quiet" onClick={onCancel} disabled={busy}>
              <X size={14} />
              Cancel
            </button>
            <button
              type="button"
              className="pbtn"
              disabled={busy}
              onClick={() => void handleSubmit(false)}
            >
              <Check size={14} />
              Save only
            </button>
            <button
              type="button"
              className="pbtn pbtn-primary"
              disabled={busy}
              onClick={() => void handleSubmit(true)}
            >
              <Play size={14} />
              {busy ? "Starting…" : "Save & start container"}
            </button>
          </div>
        </div>
      </div>
    </>
  );
}
