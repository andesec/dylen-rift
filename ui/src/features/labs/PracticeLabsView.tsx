import {
  ArrowSquareOut,
  ArrowsClockwise,
  CircleNotch,
  Flask,
  Play,
} from "@phosphor-icons/react";
import { StateIcon } from "../../components/StateIcon";
import type { PracticeLabRecord, RuntimeDiscoveryStatus } from "../../lib/types";

interface PracticeLabsViewProps {
  labs: PracticeLabRecord[];
  runtime: RuntimeDiscoveryStatus | null;
  busy: boolean;
  progressLine: string | null;
  errorMessage: string | null;
  onLaunchJuiceShop: () => Promise<void>;
  onResetLab: (engagementId: string) => Promise<void>;
  onOpenLabEngagement: (engagementId: string) => void;
  onOpenBrowser: (url: string) => Promise<void>;
  onOpenSettings: () => void;
}

export function PracticeLabsView({
  labs,
  runtime,
  busy,
  progressLine,
  errorMessage,
  onLaunchJuiceShop,
  onResetLab,
  onOpenLabEngagement,
  onOpenBrowser,
  onOpenSettings,
}: PracticeLabsViewProps) {
  const juiceLab = labs.find((l) => l.kind === "juice_shop") ?? null;
  const running = juiceLab?.status === "running" ? juiceLab : null;

  return (
    <section className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Practice labs</h1>
            <p className="sheet-sub">
              Safe apps to attack on this computer. Each runs in its own container and network.
            </p>
          </div>
        </div>

        {!runtime?.available && (
          <div className="notice notice-warn">
            <div className="notice-body">
              <div className="notice-title">Container runtime is offline</div>
              <div className="notice-sub">
                Start Docker Desktop, OrbStack or Podman, then launch the lab.
              </div>
            </div>
            <button type="button" className="pbtn" onClick={onOpenSettings}>
              Open Settings
            </button>
          </div>
        )}

        {errorMessage && (
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{errorMessage}</div>
          </div>
        )}

        <div className="data-list">
          <div className="drow">
            <div className="drow-left">
              {busy ? (
                <StateIcon label="Working" tone="accent">
                  <CircleNotch size={16} className="spin" />
                </StateIcon>
              ) : (
                <StateIcon
                  label={running ? "Running" : "Not running"}
                  tone={running ? "accent" : "quiet"}
                >
                  <Flask size={16} />
                </StateIcon>
              )}
              <div className="drow-main">
                <div className="drow-name">OWASP Juice Shop</div>
                <div className="drow-sub">
                  {busy && progressLine
                    ? progressLine
                    : running
                      ? `${running.internalTarget}${running.previewUrl ? ` · ${running.previewUrl}` : ""}`
                      : "Online shop with broken access control, injection, XSS and more"}
                </div>
              </div>
            </div>

            <div className="btn-group">
              {running ? (
                <>
                  <button
                    type="button"
                    className="pbtn pbtn-quiet"
                    disabled={busy}
                    onClick={() => void onResetLab(running.engagementId)}
                  >
                    <ArrowsClockwise size={14} />
                    {busy ? "Resetting…" : "Reset lab"}
                  </button>
                  {running.previewUrl && (
                    <button
                      type="button"
                      className="pbtn pbtn-quiet"
                      onClick={() => void onOpenBrowser(running.previewUrl!)}
                    >
                      <ArrowSquareOut size={14} />
                      Open in browser
                    </button>
                  )}
                  <button
                    type="button"
                    className="pbtn pbtn-primary"
                    onClick={() => onOpenLabEngagement(running.engagementId)}
                  >
                    Open lab plan
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  className="pbtn pbtn-primary"
                  disabled={busy || !runtime?.available}
                  onClick={() => void onLaunchJuiceShop()}
                >
                  <Play size={14} />
                  {busy ? "Launching lab…" : "Launch lab"}
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
