import { useState } from "react";
import { ArrowClockwise, CheckCircle, Key, WarningCircle } from "@phosphor-icons/react";
import type {
  AppSettings,
  ContainerIsolationMode,
  OrbitTheme,
  RuntimeDiscoveryStatus,
  ThemeMode,
  VaultBackendStatus,
} from "../../lib/types";

interface SettingsViewProps {
  settings: AppSettings;
  runtime: RuntimeDiscoveryStatus | null;
  vaultStatus: VaultBackendStatus | null;
  checkingRuntime: boolean;
  onSave: (next: AppSettings) => Promise<void>;
  onCheckRuntime: (socketOverride?: string | null) => Promise<void>;
}

const ORBIT_THEMES: { id: OrbitTheme; label: string; swatchClass: string }[] = [
  { id: "classic", label: "Classic", swatchClass: "swatch-classic" },
  { id: "focus", label: "Focus", swatchClass: "swatch-focus" },
  { id: "forest", label: "Forest", swatchClass: "swatch-forest" },
  { id: "ocean", label: "Ocean", swatchClass: "swatch-ocean" },
  { id: "cliff", label: "Cliff", swatchClass: "swatch-cliff" },
  { id: "library", label: "Library", swatchClass: "swatch-library" },
  { id: "aurora", label: "Aurora", swatchClass: "swatch-aurora" },
];

export function SettingsView({
  settings,
  runtime,
  vaultStatus,
  checkingRuntime,
  onSave,
  onCheckRuntime,
}: SettingsViewProps) {
  const [socketDraft, setSocketDraft] = useState(
    settings.containerSocketOverride ?? "",
  );
  const [saving, setSaving] = useState(false);

  const patchSettings = async (patch: Partial<AppSettings>) => {
    setSaving(true);
    try {
      await onSave({ ...settings, ...patch });
    } finally {
      setSaving(false);
    }
  };

  const handleSocketSave = async () => {
    const trimmed = socketDraft.trim();
    const override = trimmed.length > 0 ? trimmed : null;
    await patchSettings({ containerSocketOverride: override });
    await onCheckRuntime(override);
  };

  return (
    <div className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Settings</h1>
            <p className="sheet-sub">
              Customize Dylen Orbit themes, default container isolation, and local runtime detection.
            </p>
          </div>
        </div>

        <div className="sec-block">
          <div className="sec-label">Appearance · Dylen Orbit Themes</div>
          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Color mode</div>
              <div className="sr-desc">Match your computer's appearance, or always use Dark or Light.</div>
            </div>
            <div className="sr-ctrl">
              <div className="seg" role="group" aria-label="Color mode">
                {(["system", "dark", "light"] as ThemeMode[]).map((mode) => (
                  <button
                    key={mode}
                    type="button"
                    className={`seg-b ${settings.themeMode === mode ? "active" : ""}`}
                    aria-pressed={settings.themeMode === mode}
                    disabled={saving}
                    onClick={() => patchSettings({ themeMode: mode })}
                  >
                    {mode === "system" ? "Follow system" : mode === "dark" ? "Dark" : "Light"}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Theme palette</div>
              <div className="sr-desc">Shared solid-color palette family from Dylen Orbit.</div>
            </div>
            <div className="sr-ctrl">
              <div className="theme-grid" role="group" aria-label="Dylen Orbit theme">
                {ORBIT_THEMES.map((theme) => (
                  <button
                    key={theme.id}
                    type="button"
                    className={`theme-btn ${settings.orbitTheme === theme.id ? "active" : ""}`}
                    aria-pressed={settings.orbitTheme === theme.id}
                    disabled={saving}
                    onClick={() => patchSettings({ orbitTheme: theme.id })}
                  >
                    <span className={`swatch ${theme.swatchClass}`} />
                    {theme.label}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>

        <div className="sec-block">
          <div className="sec-label">Execution Runtime</div>
          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Default container isolation</div>
              <div className="sr-desc">
                Shared container starts immediately with per-engagement Linux user isolation on a shared network stack. Dedicated launches one container per engagement for full kernel network isolation.
              </div>
            </div>
            <div className="sr-ctrl">
              <div className="seg" role="group" aria-label="Default container isolation">
                {(["shared", "dedicated"] as ContainerIsolationMode[]).map((mode) => (
                  <button
                    key={mode}
                    type="button"
                    className={`seg-b ${settings.defaultContainerMode === mode ? "active" : ""}`}
                    aria-pressed={settings.defaultContainerMode === mode}
                    disabled={saving}
                    onClick={() => patchSettings({ defaultContainerMode: mode })}
                  >
                    {mode === "shared" ? "Shared (default)" : "Dedicated"}
                  </button>
                ))}
              </div>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Container runtime socket override</div>
              <div className="sr-desc">
                Leave blank for automatic detection across Docker Desktop, OrbStack, WSL2, and Podman. Set a custom socket path only if your runtime lives at a non-standard path.
              </div>
            </div>
            <div className="sr-ctrl">
              <input
                type="text"
                className="field-in field-mono"
                value={socketDraft}
                onChange={(e) => setSocketDraft(e.target.value)}
                placeholder="Auto-detect (e.g. unix:///run/podman/podman.sock)"
                aria-label="Container socket override"
              />
              <button
                type="button"
                className="pbtn"
                disabled={saving || checkingRuntime}
                onClick={handleSocketSave}
              >
                <ArrowClockwise size={14} />
                Save &amp; test
              </button>
            </div>
          </div>

          {runtime && (
            <div className={`notice ${runtime.available ? "notice-ok" : "notice-warn"}`}>
              <div className="notice-body">
                <div className="notice-title">
                  {runtime.available ? (
                    <CheckCircle size={15} weight="fill" />
                  ) : (
                    <WarningCircle size={15} weight="fill" />
                  )}
                  {runtime.runtimeLabel}
                </div>
                <div className="notice-sub">{runtime.message}</div>
                {runtime.socketPath && <div className="mono">{runtime.socketPath}</div>}
              </div>
            </div>
          )}
        </div>

        {vaultStatus && (
          <div className="sec-block">
            <div className="sec-label">Credential Vault Protection</div>
            <div
              className={`notice ${vaultStatus.usingFallback ? "notice-warn" : "notice-ok"}`}
            >
              <div className="notice-body">
                <div className="notice-title">
                  <Key size={15} weight="bold" />
                  {vaultStatus.backendLabel}
                </div>
                <div className="notice-sub">{vaultStatus.notice}</div>
              </div>
            </div>
          </div>
        )}

        <div className="sec-block">
          <div className="sec-label">Platform Graphics Compatibility</div>
          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Software WebView rendering fallback (Linux / ChromeOS)</div>
              <div className="sr-desc">
                Disables hardware DMABUF rendering on Linux and ChromeOS Crostini Wayland sessions if you see blank panes or flicker. Takes effect on next app launch.
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="switch"
                role="switch"
                aria-checked={settings.disableWebkitDmabuf}
                aria-label="Software WebView rendering fallback"
                disabled={saving}
                onClick={() =>
                  patchSettings({
                    disableWebkitDmabuf: !settings.disableWebkitDmabuf,
                  })
                }
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
