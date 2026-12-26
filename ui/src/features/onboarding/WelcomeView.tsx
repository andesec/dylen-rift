import {
  ArrowClockwise,
  CheckCircle,
  Cube,
  Flask,
  GearSix,
  Plus,
  ShieldCheck,
  WarningCircle,
} from "@phosphor-icons/react";
import type { RuntimeDiscoveryStatus } from "../../lib/types";

interface WelcomeViewProps {
  runtime: RuntimeDiscoveryStatus | null;
  checkingRuntime: boolean;
  onCheckRuntime: () => void;
  onNewEngagement: () => void;
  onOpenPracticeLabs: () => void;
  onOpenSettings: () => void;
}

export function WelcomeView({
  runtime,
  checkingRuntime,
  onCheckRuntime,
  onNewEngagement,
  onOpenPracticeLabs,
  onOpenSettings,
}: WelcomeViewProps) {
  return (
    <div className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Welcome to Dylen Rift</h1>
            <p className="sheet-sub">
              Define an authorized scope, isolate your local container runtime, and keep every boundary enforced in compiled code.
            </p>
          </div>
          <div className="btn-group">
            <button
              type="button"
              className="pbtn"
              onClick={onCheckRuntime}
              disabled={checkingRuntime}
            >
              <ArrowClockwise size={15} />
              {checkingRuntime ? "Checking runtime…" : "Re-check container engine"}
            </button>
            <button
              type="button"
              className="pbtn"
              onClick={onOpenPracticeLabs}
            >
              <Flask size={15} />
              Practice labs
            </button>
            <button
              type="button"
              className="pbtn pbtn-primary"
              onClick={onNewEngagement}
            >
              <Plus size={15} weight="bold" />
              New engagement
            </button>
          </div>
        </div>

        {runtime && (
          <div className={`notice ${runtime.available ? "notice-ok" : "notice-warn"}`}>
            <div className="notice-body">
              <div className="notice-title">
                {runtime.available ? (
                  <CheckCircle size={16} weight="fill" />
                ) : (
                  <WarningCircle size={16} weight="fill" />
                )}
                {runtime.available
                  ? `${runtime.runtimeLabel} detected and reachable`
                  : "Container runtime not detected"}
              </div>
              <div className="notice-sub">{runtime.message}</div>
              {runtime.socketPath && (
                <div className="mono">{runtime.socketPath}</div>
              )}
            </div>
            {!runtime.available && (
              <button type="button" className="pbtn" onClick={onOpenSettings}>
                <GearSix size={14} />
                Configure socket
              </button>
            )}
          </div>
        )}

        <div className="card-grid">
          <div className="info-card">
            <div className="info-card-title">
              <ShieldCheck size={17} />
              Hard scope wall
            </div>
            <div className="info-card-desc">
              Every target is checked fail-closed before commands run and at the container DNS and egress boundary. Out-of-scope hosts and private metadata addresses are blocked automatically.
            </div>
          </div>

          <div className="info-card">
            <div className="info-card-title">
              <Cube size={17} />
              Isolated local container
            </div>
            <div className="info-card-desc">
              Run in one fast Shared Persistent Container (with per-engagement Linux user isolation) or launch a Dedicated Container per engagement for full kernel network separation.
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
