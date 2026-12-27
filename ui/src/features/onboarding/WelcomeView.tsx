import {
  ArrowClockwise,
  CheckCircle,
  Cube,
  Flask,
  Plus,
  ShieldCheck,
  WarningCircle,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { StateIcon } from "../../components/StateIcon";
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
              Set what you’re allowed to test, or practice on a safe app first.
            </p>
          </div>
          <div className="btn-group">
            <button type="button" className="pbtn" onClick={onOpenPracticeLabs}>
              <Flask size={14} />
              Practice labs
            </button>
            <button type="button" className="pbtn pbtn-primary" onClick={onNewEngagement}>
              <Plus size={14} />
              New engagement
            </button>
          </div>
        </div>

        <div className="data-list">
          <div className="drow">
            <div className="drow-left">
              {runtime ? (
                <StateIcon
                  label={runtime.available ? "Connected" : "Not connected"}
                  tone={runtime.available ? "quiet" : "warn"}
                >
                  {runtime.available ? <CheckCircle size={16} /> : <WarningCircle size={16} />}
                </StateIcon>
              ) : (
                <Cube size={16} />
              )}
              <div className="drow-main">
                <div className="drow-name">
                  {!runtime
                    ? "Looking for a container engine…"
                    : runtime.available
                      ? runtime.runtimeLabel
                      : "No container engine found"}
                </div>
                {runtime && <div className="drow-sub">{runtime.message}</div>}
              </div>
            </div>
            <div className="btn-group">
              {runtime && !runtime.available && (
                <button type="button" className="pbtn" onClick={onOpenSettings}>
                  Open Settings
                </button>
              )}
              <IconButton
                label={checkingRuntime ? "Checking…" : "Check again"}
                disabled={checkingRuntime}
                onClick={onCheckRuntime}
              >
                <ArrowClockwise size={16} className={checkingRuntime ? "spin" : ""} />
              </IconButton>
            </div>
          </div>

          <div className="drow">
            <div className="drow-left">
              <ShieldCheck size={16} />
              <div className="drow-main">
                <div className="drow-name">Only your targets can be reached</div>
                <div className="drow-sub">
                  Checked before a command runs, and again at the container’s network.
                </div>
              </div>
            </div>
          </div>

          <div className="drow">
            <div className="drow-left">
              <Cube size={16} />
              <div className="drow-main">
                <div className="drow-name">Tools run in a container, not on your computer</div>
                <div className="drow-sub">
                  Share one container between engagements, or give each its own.
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
