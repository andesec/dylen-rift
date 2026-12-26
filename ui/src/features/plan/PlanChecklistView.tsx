import { useCallback, useEffect, useState } from "react";
import {
  ArrowSquareOut,
  ArrowsClockwise,
  Check,
  Play,
  Plus,
  TerminalWindow,
} from "@phosphor-icons/react";
import { api, toUserError } from "../../lib/api";
import type {
  Engagement,
  PlanCheck,
  PlanCheckStatus,
  PracticeLabRecord,
  PrepareToolRunResult,
} from "../../lib/types";

interface PlanChecklistViewProps {
  engagement: Engagement;
  containerRunning: boolean;
  refreshToken: number;
  lab: PracticeLabRecord | null;
  labBusy: boolean;
  onToolRunPrepared: (result: PrepareToolRunResult) => Promise<void>;
  onJumpToBlock: (blockId: string) => void;
  onOpenBrowser: (url: string) => Promise<void>;
  onResetLab: (engagementId: string) => Promise<void>;
}

const STATUS_LABELS: Record<PlanCheckStatus, string> = {
  queued: "Queued",
  running: "Running",
  needs_approval: "Needs approval",
  done: "Done",
  skipped: "Skipped",
  dead_end: "Dead end",
  confirmed_finding: "Confirmed",
};

function statusTagClass(status: PlanCheckStatus): string {
  switch (status) {
    case "done":
    case "confirmed_finding":
      return "tag tag-allow";
    case "running":
    case "needs_approval":
      return "tag tag-warn";
    case "dead_end":
      return "tag tag-deny";
    default:
      return "tag";
  }
}

export function PlanChecklistView({
  engagement,
  containerRunning,
  refreshToken,
  lab,
  labBusy,
  onToolRunPrepared,
  onJumpToBlock,
  onOpenBrowser,
  onResetLab,
}: PlanChecklistViewProps) {
  const [checks, setChecks] = useState<PlanCheck[]>([]);
  const [filter, setFilter] = useState<PlanCheckStatus | "all">("all");
  const [targetOverride, setTargetOverride] = useState("");
  const [newPhase, setNewPhase] = useState("Discovery");
  const [newTitle, setNewTitle] = useState("");
  const [newSubtitle, setNewSubtitle] = useState("");
  const [newToolId, setNewToolId] = useState("");
  const [editingNotesId, setEditingNotesId] = useState<string | null>(null);
  const [notesDraft, setNotesDraft] = useState("");
  const [error, setError] = useState<string | null>(null);

  const loadChecks = useCallback(async () => {
    try {
      const list = await api.listPlanChecks(engagement.id);
      setChecks(list);
    } catch (err) {
      setError(toUserError(err, "Could not load Plan & Checklist."));
    }
  }, [engagement.id]);

  useEffect(() => {
    const first = engagement.scope.allowedTargets[0] ?? "";
    setTargetOverride(first.startsWith("*.") ? "" : first);
  }, [engagement.id]);

  useEffect(() => {
    void loadChecks();
  }, [loadChecks, refreshToken]);

  const completedCount = checks.filter(
    (c) => c.status === "done" || c.status === "confirmed_finding",
  ).length;
  const totalCount = checks.length;
  const percent = totalCount > 0 ? Math.round((completedCount / totalCount) * 100) : 0;

  const filtered =
    filter === "all" ? checks : checks.filter((c) => c.status === filter);

  const handleStatusChange = async (checkId: string, next: PlanCheckStatus) => {
    try {
      const updated = await api.updatePlanCheckStatus(engagement.id, checkId, next);
      setChecks((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
    } catch (err) {
      setError(toUserError(err, "Could not update checklist status."));
    }
  };

  const handleSaveNotes = async (checkId: string) => {
    try {
      const updated = await api.updatePlanCheckNotes(
        engagement.id,
        checkId,
        notesDraft,
      );
      setChecks((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
      setEditingNotesId(null);
    } catch (err) {
      setError(toUserError(err, "Could not save note."));
    }
  };

  const handleAddStep = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTitle.trim()) return;
    setError(null);
    try {
      const created = await api.addPlanCheck({
        engagementId: engagement.id,
        phaseName: newPhase,
        title: newTitle,
        subtitle: newSubtitle,
        toolId: newToolId || null,
      });
      setChecks((prev) => [...prev, created]);
      setNewTitle("");
      setNewSubtitle("");
      setNewToolId("");
    } catch (err) {
      setError(toUserError(err, "Could not add checklist step."));
    }
  };

  const handleRun = async (check: PlanCheck) => {
    setError(null);
    try {
      const result = await api.runPlanCheck({
        engagementId: engagement.id,
        checkId: check.id,
        targetOverride: targetOverride.trim() || null,
      });
      await onToolRunPrepared(result);
      void loadChecks();
    } catch (err) {
      setError(toUserError(err, "Could not start that step."));
    }
  };

  return (
    <section className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Plan &amp; checklist</h1>
            <p className="sheet-sub">
              {completedCount} of {totalCount} steps complete ({percent}%). Counts update directly from real checklist states.
            </p>
          </div>
          <button type="button" className="pbtn" onClick={() => void loadChecks()}>
            Refresh
          </button>
        </div>

        <progress
          className="prog-native"
          value={completedCount}
          max={Math.max(1, totalCount)}
          aria-label="Engagement checklist progress"
        />

        <div className="tool-run-bar">
          <input
            type="text"
            className="field-in field-mono"
            placeholder={
              engagement.scope.allowedTargets[0]?.startsWith("*.")
                ? "Enter a concrete host inside scope (e.g. api.example.test)"
                : engagement.scope.allowedTargets[0] ?? "Target host, domain, or URL"
            }
            value={targetOverride}
            onChange={(e) => setTargetOverride(e.target.value)}
            aria-label="Target for checklist tool runs"
          />
        </div>

        {lab && (
          <div className="notice notice-ok">
            <div className="notice-body">
              <div className="notice-title">
                OWASP Juice Shop lab active ({lab.internalTarget})
              </div>
              <div className="notice-sub">
                Dedicated isolated container · Local preview {lab.previewUrl ?? "starting"}
              </div>
            </div>
            <div className="btn-group">
              {lab.previewUrl && (
                <button
                  type="button"
                  className="pbtn btn-tight"
                  onClick={() => void onOpenBrowser(lab.previewUrl!)}
                >
                  <ArrowSquareOut size={13} />
                  Open lab in browser
                </button>
              )}
              <button
                type="button"
                className="pbtn btn-tight"
                disabled={labBusy}
                onClick={() => void onResetLab(engagement.id)}
              >
                <ArrowsClockwise size={13} />
                {labBusy ? "Resetting…" : "Reset lab"}
              </button>
            </div>
          </div>
        )}

        {error && (
          <div className="notice notice-err">
            <div className="notice-body">
              <div className="notice-sub">{error}</div>
            </div>
          </div>
        )}

        <div className="filter-row" role="tablist" aria-label="Filter checklist status">
          {(
            [
              "all",
              "queued",
              "running",
              "needs_approval",
              "done",
              "confirmed_finding",
              "skipped",
              "dead_end",
            ] as const
          ).map((key) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={filter === key}
              className={`chip-btn ${filter === key ? "active" : ""}`}
              onClick={() => setFilter(key)}
            >
              {key === "all" ? `All (${checks.length})` : STATUS_LABELS[key]}
            </button>
          ))}
        </div>

        <div className="data-list">
          {filtered.length === 0 ? (
            <div className="drow">
              <span className="drow-sub">No checklist steps match this filter.</span>
            </div>
          ) : (
            filtered.map((check) => (
              <div key={check.id} className="plan-row">
                <div className="plan-row-top">
                  <div>
                    <div className="drow-name">
                      {check.title}{" "}
                      <span className={statusTagClass(check.status)}>
                        {STATUS_LABELS[check.status]}
                      </span>{" "}
                      <span className="tag">{check.phaseName}</span>
                    </div>
                    {check.subtitle && (
                      <div className="drow-sub">{check.subtitle}</div>
                    )}
                  </div>

                  <div className="btn-group">
                    {check.toolId && (
                      <button
                        type="button"
                        className="pbtn pbtn-primary btn-tight"
                        disabled={!containerRunning}
                        onClick={() => void handleRun(check)}
                      >
                        <Play size={12} />
                        Run {check.toolId}
                      </button>
                    )}
                    {check.lastBlockId && (
                      <button
                        type="button"
                        className="pbtn btn-tight"
                        onClick={() => onJumpToBlock(check.lastBlockId!)}
                      >
                        <TerminalWindow size={12} />
                        View output
                      </button>
                    )}
                    <button
                      type="button"
                      className="pbtn btn-tight"
                      onClick={() => void handleStatusChange(check.id, "done")}
                    >
                      <Check size={12} />
                      Done
                    </button>
                    <button
                      type="button"
                      className="pbtn btn-tight"
                      onClick={() => void handleStatusChange(check.id, "skipped")}
                    >
                      Skip
                    </button>
                    <button
                      type="button"
                      className="pbtn btn-tight"
                      onClick={() => void handleStatusChange(check.id, "dead_end")}
                    >
                      Dead end
                    </button>
                  </div>
                </div>

                {editingNotesId === check.id ? (
                  <div className="sec-block">
                    <textarea
                      className="plan-notes"
                      value={notesDraft}
                      onChange={(e) => setNotesDraft(e.target.value)}
                      aria-label="Checklist notes"
                    />
                    <div className="btn-group">
                      <button
                        type="button"
                        className="pbtn pbtn-primary btn-tight"
                        onClick={() => void handleSaveNotes(check.id)}
                      >
                        Save note
                      </button>
                      <button
                        type="button"
                        className="pbtn btn-tight"
                        onClick={() => setEditingNotesId(null)}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="btn-group">
                    {check.notes && <span className="drow-sub">{check.notes}</span>}
                    <button
                      type="button"
                      className="pbtn pbtn-ghost btn-tight"
                      onClick={() => {
                        setNotesDraft(check.notes);
                        setEditingNotesId(check.id);
                      }}
                    >
                      {check.notes ? "Edit note" : "+ Note"}
                    </button>
                  </div>
                )}
              </div>
            ))
          )}
        </div>

        <form className="info-card" onSubmit={(e) => void handleAddStep(e)}>
          <div className="sec-label">Add custom step</div>
          <div className="add-step-form">
            <input
              type="text"
              className="field-in"
              placeholder="Phase"
              value={newPhase}
              onChange={(e) => setNewPhase(e.target.value)}
            />
            <input
              type="text"
              className="field-in"
              placeholder="Step title"
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
            />
            <input
              type="text"
              className="field-in"
              placeholder="Short description"
              value={newSubtitle}
              onChange={(e) => setNewSubtitle(e.target.value)}
            />
            <select
              className="field-select"
              value={newToolId}
              onChange={(e) => setNewToolId(e.target.value)}
              aria-label="Optional linked tool"
            >
              <option value="">Manual step</option>
              <option value="subfinder">subfinder</option>
              <option value="dnsx">dnsx</option>
              <option value="httpx">httpx</option>
              <option value="nmap">nmap</option>
              <option value="ffuf">ffuf</option>
              <option value="nuclei">nuclei</option>
            </select>
            <button type="submit" className="pbtn pbtn-primary">
              <Plus size={14} />
              Add step
            </button>
          </div>
        </form>
      </div>
    </section>
  );
}
