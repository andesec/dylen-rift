import {
  ArrowSquareOut,
  ArrowsClockwise,
  Flask,
  Play,
  ShieldCheck,
} from "@phosphor-icons/react";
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

  return (
    <section className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Practice Labs</h1>
            <p className="sheet-sub">
              Safe, isolated local environments for hands-on testing. Each lab runs in its own Dedicated Container and isolated Docker network.
            </p>
          </div>
        </div>

        {!runtime?.available && (
          <div className="notice notice-warn">
            <div className="notice-body">
              <div className="notice-title">Container runtime is offline</div>
              <div className="notice-sub">
                Start Docker Desktop, OrbStack, or Podman before launching a Practice Lab.
              </div>
            </div>
            <button type="button" className="pbtn" onClick={onOpenSettings}>
              Open Settings
            </button>
          </div>
        )}

        {errorMessage && (
          <div className="notice notice-err">
            <div className="notice-body">
              <div className="notice-title">Could not start Practice Lab</div>
              <div className="notice-sub">{errorMessage}</div>
            </div>
          </div>
        )}

        {busy && progressLine && (
          <div className="notice">
            <div className="notice-body">
              <div className="notice-title">Preparing isolated lab environment…</div>
              <div className="notice-sub mono">{progressLine}</div>
            </div>
          </div>
        )}

        <div className="info-card">
          <div className="info-card-title">
            <Flask size={18} weight="duotone" />
            OWASP Juice Shop
            {juiceLab?.status === "running" && (
              <span className="tag tag-allow">Running</span>
            )}
          </div>
          <p className="info-card-desc">
            Intentionally vulnerable modern web application (multi-arch Apple Silicon, Intel, Linux, and Windows). Bound strictly to a localhost-only preview port and isolated from every other Engagement.
          </p>

          <div className="filter-row">
            <span className="tag tag-blue">
              <ShieldCheck size={12} weight="bold" />
              Dedicated container
            </span>
            <span className="tag">Internal scope: juice-shop:3000</span>
            {juiceLab?.previewUrl && (
              <span className="tag mono">{juiceLab.previewUrl}</span>
            )}
          </div>

          <div className="btn-group">
            {juiceLab?.status === "running" ? (
              <>
                <button
                  type="button"
                  className="pbtn pbtn-primary"
                  onClick={() => onOpenLabEngagement(juiceLab.engagementId)}
                >
                  Open lab plan
                </button>
                {juiceLab.previewUrl && (
                  <button
                    type="button"
                    className="pbtn"
                    onClick={() => void onOpenBrowser(juiceLab.previewUrl!)}
                  >
                    <ArrowSquareOut size={14} />
                    Open lab in browser
                  </button>
                )}
                <button
                  type="button"
                  className="pbtn"
                  disabled={busy}
                  onClick={() => void onResetLab(juiceLab.engagementId)}
                >
                  <ArrowsClockwise size={14} />
                  {busy ? "Resetting…" : "Reset lab"}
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
    </section>
  );
}
