import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import {
  ArrowClockwise,
  ArrowSquareOut,
  ArrowsClockwise,
  Check,
  CheckCircle,
  Circle,
  CircleNotch,
  Flag,
  Flask,
  LockSimple,
  MinusCircle,
  NotePencil,
  Play,
  Plus,
  Prohibit,
  TerminalWindow,
  Trash,
  X,
} from "@phosphor-icons/react";
import { Fold } from "../../components/Fold";
import { IconButton } from "../../components/IconButton";
import { MenuButton } from "../../components/MenuButton";
import { StateIcon, type StateTone } from "../../components/StateIcon";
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

const STATUS: Record<
  PlanCheckStatus,
  { label: string; tone: StateTone; icon: ReactNode }
> = {
  queued: { label: "Queued", tone: "quiet", icon: <Circle size={16} /> },
  running: {
    label: "Running",
    tone: "accent",
    icon: <CircleNotch size={16} className="spin" />,
  },
  needs_approval: { label: "Needs approval", tone: "warn", icon: <LockSimple size={16} /> },
  done: { label: "Done", tone: "quiet", icon: <CheckCircle size={16} /> },
  skipped: { label: "Skipped", tone: "quiet", icon: <MinusCircle size={16} /> },
  dead_end: { label: "Dead end", tone: "quiet", icon: <Prohibit size={16} /> },
  confirmed_finding: { label: "Confirmed", tone: "red", icon: <Flag size={16} /> },
};

const LAB_STATE: Record<PracticeLabRecord["status"], string> = {
  running: "Running",
  provisioning: "Starting",
  stopped: "Not running",
  error: "Didn’t start",
};

const isComplete = (c: PlanCheck) =>
  c.status === "done" || c.status === "confirmed_finding";
const isSettled = (c: PlanCheck) =>
  c.status === "done" || c.status === "skipped" || c.status === "dead_end";

/** Steps grouped under their phase, in the order the plan lists them. */
function groupByPhase(checks: PlanCheck[]): [string, PlanCheck[]][] {
  const phases = new Map<string, PlanCheck[]>();
  for (const check of checks) {
    const list = phases.get(check.phaseName);
    if (list) list.push(check);
    else phases.set(check.phaseName, [check]);
  }
  return [...phases];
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
  const [addForm, setAddForm] = useState<"closed" | "open" | "closing">("closed");
  const addFormRef = useRef<HTMLFormElement | null>(null);
  const addButtonRef = useRef<HTMLButtonElement | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [startingId, setStartingId] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadChecks = useCallback(async () => {
    try {
      const list = await api.listPlanChecks(engagement.id);
      setChecks(list);
    } catch (err) {
      setError(toUserError(err, "Could not load Plan & Checklist."));
    } finally {
      setLoaded(true);
    }
  }, [engagement.id]);

  useEffect(() => {
    const first = engagement.scope.allowedTargets[0] ?? "";
    setTargetOverride(first.startsWith("*.") ? "" : first);
  }, [engagement.id]);

  useEffect(() => {
    void loadChecks();
  }, [loadChecks, refreshToken]);

  const completedCount = checks.filter(isComplete).length;
  const totalCount = checks.length;
  const phases = groupByPhase(checks);
  const visible = (c: PlanCheck) => filter === "all" || c.status === filter;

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
      setAddForm("closing");
    } catch (err) {
      setError(toUserError(err, "Could not add checklist step."));
    }
  };

  const handleDelete = async (checkId: string) => {
    setConfirmDeleteId(null);
    setError(null);
    try {
      await api.deletePlanCheck(engagement.id, checkId);
      setChecks((prev) => prev.filter((c) => c.id !== checkId));
    } catch (err) {
      setError(toUserError(err, "Could not delete that step."));
    }
  };

  const cancelAdd = () => {
    setNewTitle("");
    setNewSubtitle("");
    setNewToolId("");
    setAddForm("closing");
    addButtonRef.current?.focus();
  };

  // Clicking elsewhere closes the form while nothing has been typed; typed text is kept.
  const addFormEmpty = !newTitle.trim() && !newSubtitle.trim();
  useEffect(() => {
    if (addForm !== "open" || !addFormEmpty) return;
    const onPointer = (e: PointerEvent) => {
      const at = e.target as Node;
      if (addFormRef.current?.contains(at) || addButtonRef.current?.contains(at)) return;
      setAddForm("closing");
    };
    document.addEventListener("pointerdown", onPointer);
    return () => document.removeEventListener("pointerdown", onPointer);
  }, [addForm, addFormEmpty]);

  const handleRun = async (check: PlanCheck) => {
    setStartingId(check.id);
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
    } finally {
      setStartingId(null);
    }
  };

  const renderStep = (check: PlanCheck) => {
    const status = STATUS[check.status];
    return (
      <div key={check.id} className={`plan-step ${isSettled(check) ? "settled" : ""}`}>
        <div className="drow">
          <div className="drow-left">
            <StateIcon label={status.label} tone={status.tone}>
              {status.icon}
            </StateIcon>
            <div className="drow-main">
              <div className="drow-name">{check.title}</div>
              {check.subtitle && <div className="drow-sub">{check.subtitle}</div>}
            </div>
          </div>
          {confirmDeleteId === check.id ? (
            <div className="row-acts confirm">
              <button
                type="button"
                className="pbtn pbtn-danger"
                onClick={() => void handleDelete(check.id)}
              >
                <Trash size={14} />
                Delete step
              </button>
              <IconButton
                label="Keep it"
                autoFocus
                onClick={() => setConfirmDeleteId(null)}
              >
                <X size={15} />
              </IconButton>
            </div>
          ) : (
            <div className="row-acts">
              {check.lastBlockId && (
                <IconButton
                  label="Show output in Terminal"
                  onClick={() => onJumpToBlock(check.lastBlockId!)}
                >
                  <TerminalWindow size={16} />
                </IconButton>
              )}
              {check.toolId && (
                <IconButton
                  label={`Run ${check.toolId}`}
                  disabled={!containerRunning || startingId !== null}
                  onClick={() => void handleRun(check)}
                >
                  <Play size={16} />
                </IconButton>
              )}
              <MenuButton
                label={`More for ${check.title}`}
                items={[
                  {
                    label: "Mark as done",
                    icon: <CheckCircle size={15} />,
                    onSelect: () => void handleStatusChange(check.id, "done"),
                  },
                  {
                    label: "Skip",
                    icon: <MinusCircle size={15} />,
                    onSelect: () => void handleStatusChange(check.id, "skipped"),
                  },
                  {
                    label: "Dead end",
                    icon: <Prohibit size={15} />,
                    onSelect: () => void handleStatusChange(check.id, "dead_end"),
                  },
                  {
                    label: check.notes ? "Edit note" : "Add note",
                    icon: <NotePencil size={15} />,
                    onSelect: () => {
                      setNotesDraft(check.notes);
                      setEditingNotesId(check.id);
                    },
                  },
                  {
                    label: "Delete step",
                    icon: <Trash size={15} />,
                    danger: true,
                    onSelect: () => setConfirmDeleteId(check.id),
                  },
                ]}
              />
            </div>
          )}
        </div>

        {editingNotesId === check.id ? (
          <div className="plan-note editing">
            <textarea
              className="field-area"
              value={notesDraft}
              autoFocus
              onChange={(e) => setNotesDraft(e.target.value)}
              aria-label={`Note for ${check.title}`}
            />
            <div className="btn-group">
              <button
                type="button"
                className="pbtn pbtn-primary"
                onClick={() => void handleSaveNotes(check.id)}
              >
                <Check size={14} />
                Save note
              </button>
              <IconButton label="Cancel" onClick={() => setEditingNotesId(null)}>
                <X size={15} />
              </IconButton>
            </div>
          </div>
        ) : (
          check.notes && (
            <div className="plan-note">
              <div className="plan-note-text">{check.notes}</div>
            </div>
          )
        )}
      </div>
    );
  };

  return (
    <section className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Plan &amp; checklist</h1>
            <p className="sheet-sub">
              {containerRunning
                ? "Run a step, or mark it yourself."
                : "Start the container in Scope & rules to run steps."}
            </p>
          </div>
          <div className="btn-group">
            <select
              className="field-select"
              value={filter}
              onChange={(e) => setFilter(e.target.value as PlanCheckStatus | "all")}
              aria-label="Show steps"
            >
              <option value="all">All steps</option>
              {(Object.keys(STATUS) as PlanCheckStatus[]).map((key) => (
                <option key={key} value={key}>
                  {STATUS[key].label}
                </option>
              ))}
            </select>
            <IconButton label="Refresh" onClick={() => void loadChecks()}>
              <ArrowClockwise size={16} />
            </IconButton>
            <button
              ref={addButtonRef}
              type="button"
              className="pbtn"
              aria-expanded={addForm === "open"}
              onClick={() => setAddForm(addForm === "open" ? "closing" : "open")}
            >
              <Plus size={13} />
              Add step
            </button>
          </div>
        </div>

        <div className="progress-row">
          <progress
            className="prog-native"
            value={completedCount}
            max={Math.max(1, totalCount)}
            aria-label="Engagement checklist progress"
          />
          <span className="prog-meta">
            <StateIcon label="Steps complete">
              <CheckCircle size={15} />
            </StateIcon>
            {completedCount}/{totalCount}
          </span>
        </div>

        {lab && (
          <div className="drow">
            <div className="drow-left">
              <Flask size={16} />
              <div className="drow-main">
                <div className="drow-name">OWASP Juice Shop lab</div>
                <div className="drow-sub">
                  {lab.internalTarget} · {labBusy ? "Restarting…" : LAB_STATE[lab.status]}
                  {lab.status === "running" && lab.previewUrl ? ` · ${lab.previewUrl}` : ""}
                </div>
              </div>
            </div>
            <div className="btn-group">
              {lab.status === "running" && lab.previewUrl && (
                <button
                  type="button"
                  className="pbtn pbtn-quiet"
                  onClick={() => void onOpenBrowser(lab.previewUrl!)}
                >
                  <ArrowSquareOut size={14} />
                  Open in browser
                </button>
              )}
              <button
                type="button"
                className="pbtn pbtn-quiet"
                disabled={labBusy}
                onClick={() => void onResetLab(engagement.id)}
              >
                <ArrowsClockwise size={14} />
                {labBusy ? "Resetting…" : "Reset lab"}
              </button>
            </div>
          </div>
        )}

        {error && (
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{error}</div>
          </div>
        )}

        {addForm !== "closed" && (
          <form
            ref={addFormRef}
            className={`inline-form ${addForm === "closing" ? "closing" : ""}`}
            onSubmit={(e) => void handleAddStep(e)}
            onKeyDown={(e) => {
              if (e.key === "Escape") cancelAdd();
            }}
            onAnimationEnd={(e) => {
              if (e.target === e.currentTarget && addForm === "closing") setAddForm("closed");
            }}
          >
            <input
              type="text"
              className="field-in"
              placeholder="Step title"
              value={newTitle}
              autoFocus
              onChange={(e) => setNewTitle(e.target.value)}
              aria-label="Step title"
            />
            <input
              type="text"
              className="field-in"
              placeholder="Short description"
              value={newSubtitle}
              onChange={(e) => setNewSubtitle(e.target.value)}
              aria-label="Short description"
            />
            <input
              type="text"
              className="field-in"
              placeholder="Phase"
              value={newPhase}
              onChange={(e) => setNewPhase(e.target.value)}
              aria-label="Phase"
            />
            <select
              className="field-select"
              value={newToolId}
              onChange={(e) => setNewToolId(e.target.value)}
              aria-label="Tool to run"
            >
              <option value="">Manual step</option>
              <option value="subfinder">subfinder</option>
              <option value="dnsx">dnsx</option>
              <option value="httpx">httpx</option>
              <option value="nmap">nmap</option>
              <option value="ffuf">ffuf</option>
              <option value="nuclei">nuclei</option>
            </select>
            <button type="submit" className="pbtn pbtn-primary" disabled={!newTitle.trim()}>
              <Plus size={14} />
              Add
            </button>
            <IconButton label="Cancel" onClick={cancelAdd}>
              <X size={15} />
            </IconButton>
          </form>
        )}

        <label className="run-target">
          Run steps against
          <input
            type="text"
            className="field-in wide field-mono"
            placeholder={
              engagement.scope.allowedTargets[0]?.startsWith("*.")
                ? "A host inside your scope, such as api.example.test"
                : engagement.scope.allowedTargets[0] ?? "Host, domain or URL"
            }
            value={targetOverride}
            onChange={(e) => setTargetOverride(e.target.value)}
          />
        </label>

        {!loaded ? (
          <p className="hint">Loading…</p>
        ) : checks.length === 0 ? (
          <p className="hint">No steps yet. Use Add step to write the first one.</p>
        ) : !checks.some(visible) ? (
          <p className="hint">No steps are marked “{STATUS[filter as PlanCheckStatus].label}”.</p>
        ) : (
          phases.map(([phase, steps]) =>
            steps.some(visible) ? (
              <Fold
                key={phase}
                title={phase}
                meta={`${steps.filter(isComplete).length} / ${steps.length}`}
                defaultOpen
              >
                {steps.filter(visible).map(renderStep)}
              </Fold>
            ) : null,
          )
        )}
      </div>
    </section>
  );
}
