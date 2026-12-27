import { useState } from "react";
import { CheckCircle, WarningCircle } from "@phosphor-icons/react";
import { Segmented } from "../../components/Segmented";
import { StateIcon } from "../../components/StateIcon";
import { toUserError } from "../../lib/api";
import { ConnectionsSection } from "./ConnectionsSection";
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
  onRefreshVault: () => void;
}

const ORBIT_THEMES: { id: OrbitTheme; label: string }[] = [
  { id: "classic", label: "Classic" },
  { id: "focus", label: "Focus" },
  { id: "forest", label: "Forest" },
  { id: "ocean", label: "Ocean" },
  { id: "cliff", label: "Cliff" },
  { id: "library", label: "Library" },
  { id: "aurora", label: "Aurora" },
];

export function SettingsView({
  settings,
  runtime,
  vaultStatus,
  checkingRuntime,
  onSave,
  onCheckRuntime,
  onRefreshVault,
}: SettingsViewProps) {
  const [socketDraft, setSocketDraft] = useState(
    settings.containerSocketOverride ?? "",
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const patchSettings = async (patch: Partial<AppSettings>) => {
    setSaving(true);
    setError(null);
    try {
      await onSave({ ...settings, ...patch });
      return true;
    } catch (err) {
      setError(toUserError(err, "Could not save that setting."));
      return false;
    } finally {
      setSaving(false);
    }
  };

  const handleSocketSave = async () => {
    const trimmed = socketDraft.trim();
    const override = trimmed.length > 0 ? trimmed : null;
    if (await patchSettings({ containerSocketOverride: override })) {
      await onCheckRuntime(override);
    }
  };

  return (
    <div className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Settings</h1>
            <p className="sheet-sub">Defaults for every engagement on this computer.</p>
          </div>
        </div>

        {error && (
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{error}</div>
          </div>
        )}

        <div className="sec-block">
          <div className="sec-label">Appearance</div>
          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Theme</div>
              <div className="sr-desc">Colors used across the workbench, including the terminal.</div>
            </div>
            <div className="sr-ctrl">
              <select
                className="field-select"
                value={settings.orbitTheme}
                aria-label="Theme"
                onChange={(e) =>
                  void patchSettings({ orbitTheme: e.target.value as OrbitTheme })
                }
              >
                {ORBIT_THEMES.map((theme) => (
                  <option key={theme.id} value={theme.id}>
                    {theme.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Monochrome</div>
              <div className="sr-desc">
                Removes accent colors from any theme. Red and amber stay for danger and approvals.
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="switch"
                role="switch"
                aria-checked={settings.monochrome}
                aria-label="Monochrome"
                onClick={() => void patchSettings({ monochrome: !settings.monochrome })}
              />
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Light or dark</div>
              <div className="sr-desc">Follow system matches your computer.</div>
            </div>
            <div className="sr-ctrl">
              <Segmented<ThemeMode>
                label="Light or dark"
                value={settings.themeMode}
                options={[
                  { value: "system", label: "Follow system" },
                  { value: "dark", label: "Dark" },
                  { value: "light", label: "Light" },
                ]}
                onChange={(themeMode) => void patchSettings({ themeMode })}
              />
            </div>
          </div>
        </div>

        <ConnectionsSection onKeySaved={onRefreshVault} />

        <div className="sec-block">
          <div className="sec-label">Runtime &amp; security</div>
          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Default container</div>
              <div className="sr-desc">
                Shared starts fastest and gives each engagement its own Linux user. Dedicated also separates the network.
              </div>
            </div>
            <div className="sr-ctrl">
              <Segmented<ContainerIsolationMode>
                label="Default container"
                value={settings.defaultContainerMode}
                options={[
                  { value: "shared", label: "Shared" },
                  { value: "dedicated", label: "Dedicated" },
                ]}
                onChange={(defaultContainerMode) =>
                  void patchSettings({ defaultContainerMode })
                }
              />
            </div>
          </div>

          {runtime && (
            <div className="setting-row">
              <div className="sr-info">
                <div className="sr-name">{runtime.runtimeLabel}</div>
                <div className={`sr-desc ${runtime.available ? "" : "warn"}`}>
                  {runtime.message}
                </div>
                {runtime.socketPath && <div className="mono">{runtime.socketPath}</div>}
              </div>
              <StateIcon
                label={runtime.available ? "Connected" : "Not connected"}
                tone={runtime.available ? "quiet" : "warn"}
              >
                {runtime.available ? <CheckCircle size={16} /> : <WarningCircle size={16} />}
              </StateIcon>
            </div>
          )}

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Container socket</div>
              <div className="sr-desc">Leave empty to detect Docker, OrbStack or Podman.</div>
            </div>
            <div className="sr-ctrl">
              <input
                type="text"
                className="field-in field-mono"
                value={socketDraft}
                onChange={(e) => setSocketDraft(e.target.value)}
                placeholder="Detected automatically"
                aria-label="Container socket"
              />
              <button
                type="button"
                className="pbtn"
                disabled={saving || checkingRuntime}
                onClick={() => void handleSocketSave()}
              >
                {checkingRuntime ? "Testing…" : "Save & test"}
              </button>
            </div>
          </div>

          {vaultStatus && (
            <div className="setting-row">
              <div className="sr-info">
                <div className="sr-name">Login and key protection</div>
                <div className={`sr-desc ${vaultStatus.usingFallback ? "warn" : ""}`}>
                  {vaultStatus.notice}
                </div>
              </div>
              <StateIcon
                label={vaultStatus.backendLabel}
                tone={vaultStatus.usingFallback ? "warn" : "quiet"}
              >
                {vaultStatus.usingFallback ? (
                  <WarningCircle size={16} />
                ) : (
                  <CheckCircle size={16} />
                )}
              </StateIcon>
            </div>
          )}

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Desktop alerts</div>
              <div className="sr-desc">
                Your computer tells you when an approval is needed or the agent is done and Rift isn’t in front. Alerts name the engagement, never a target.
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="switch"
                role="switch"
                aria-checked={settings.desktopAlerts}
                aria-label="Desktop alerts"
                onClick={() => void patchSettings({ desktopAlerts: !settings.desktopAlerts })}
              />
            </div>
          </div>

          <div className="setting-row">
            <div className="sr-info">
              <div className="sr-name">Linux graphics fallback</div>
              <div className="sr-desc">
                Turn on if the window flickers or stays blank on Linux or ChromeOS. Applies the next time you open the app.
              </div>
            </div>
            <div className="sr-ctrl">
              <button
                type="button"
                className="switch"
                role="switch"
                aria-checked={settings.disableWebkitDmabuf}
                aria-label="Linux graphics fallback"
                onClick={() =>
                  void patchSettings({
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
