import { useCallback, useEffect, useRef, useState } from "react";
import {
  Copy,
  Eye,
  EyeSlash,
  FileArrowUp,
  Globe,
  Key,
  LockSimple,
  Trash,
} from "@phosphor-icons/react";
import { api, toUserError } from "../../lib/api";
import type {
  Asset,
  AssetCounts,
  AssetKind,
  Engagement,
  VaultSecretMeta,
} from "../../lib/types";

interface FilesLoginsViewProps {
  engagement: Engagement;
  containerRunning: boolean;
  refreshToken: number;
}

type ActiveTab = "credentials" | "files" | "hosts";

function formatAssetSummary(rawJson: string): string {
  try {
    const parsed = JSON.parse(rawJson) as Record<string, unknown>;
    const parts: string[] = [];
    if (typeof parsed.status_code === "number") parts.push(`HTTP ${parsed.status_code}`);
    if (typeof parsed.status === "number") parts.push(`HTTP ${parsed.status}`);
    if (typeof parsed.title === "string" && parsed.title) parts.push(parsed.title);
    if (typeof parsed.product === "string" && parsed.product) parts.push(parsed.product);
    if (typeof parsed.service === "string" && parsed.service) parts.push(parsed.service);
    if (typeof parsed.webserver === "string" && parsed.webserver) parts.push(parsed.webserver);
    if (typeof parsed.severity === "string" && parsed.severity) parts.push(`Severity: ${parsed.severity}`);
    if (typeof parsed.summary === "string" && parsed.summary) parts.push(parsed.summary);
    if (typeof parsed.source === "string" && parsed.source) parts.push(`Source: ${parsed.source}`);
    if (parts.length > 0) return parts.join(" · ");
  } catch {
    // ignore malformed metadata
  }
  return "Discovered asset";
}

function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result ?? "");
      const idx = result.indexOf(",");
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.onerror = () => reject(new Error("Could not read that file."));
    reader.readAsDataURL(file);
  });
}

export function FilesLoginsView({
  engagement,
  containerRunning,
  refreshToken,
}: FilesLoginsViewProps) {
  const [tab, setTab] = useState<ActiveTab>("credentials");
  const [counts, setCounts] = useState<AssetCounts>({
    hosts: 0,
    endpoints: 0,
    services: 0,
    uploadedFiles: 0,
    savedLogins: 0,
  });
  const [secrets, setSecrets] = useState<VaultSecretMeta[]>([]);
  const [revealed, setRevealed] = useState<Record<string, string>>({});
  const [assets, setAssets] = useState<Asset[]>([]);
  const [kindFilter, setKindFilter] = useState<"all" | AssetKind>("all");
  const [assetSearch, setAssetSearch] = useState("");

  const [newLabel, setNewLabel] = useState("");
  const [newUsername, setNewUsername] = useState("");
  const [newSecret, setNewSecret] = useState("");

  const [uploading, setUploading] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const loadAll = useCallback(async () => {
    try {
      const [c, sec, list] = await Promise.all([
        api.getAssetCounts(engagement.id),
        api.listVaultSecrets(engagement.id),
        api.listAssets(engagement.id, null),
      ]);
      setCounts(c);
      setSecrets(sec);
      setAssets(list);
    } catch (err) {
      setError(toUserError(err, "Could not load Files & Logins."));
    }
  }, [engagement.id]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, refreshToken]);

  const handleAddSecret = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newLabel.trim() || !newSecret) return;
    setError(null);
    try {
      await api.addVaultSecret({
        engagementId: engagement.id,
        label: newLabel.trim(),
        username: newUsername.trim(),
        secret: newSecret,
        kind: "target_login",
        notes: "",
      });
      setNewLabel("");
      setNewUsername("");
      setNewSecret("");
      await loadAll();
    } catch (err) {
      setError(toUserError(err, "Could not save login in encrypted vault."));
    }
  };

  const handleReveal = async (secretId: string) => {
    if (revealed[secretId] !== undefined) {
      setRevealed((prev) => {
        const next = { ...prev };
        delete next[secretId];
        return next;
      });
      return;
    }
    try {
      const val = await api.revealVaultSecret(engagement.id, secretId);
      setRevealed((prev) => ({ ...prev, [secretId]: val }));
    } catch (err) {
      setError(toUserError(err, "Could not unlock credential."));
    }
  };

  const handleCopy = async (secretId: string) => {
    try {
      const val =
        revealed[secretId] ?? (await api.revealVaultSecret(engagement.id, secretId));
      await navigator.clipboard.writeText(val);
      setStatusMessage("Copied secret to clipboard.");
    } catch (err) {
      setError(toUserError(err, "Could not copy credential."));
    }
  };

  const handleDeleteSecret = async (secretId: string) => {
    try {
      await api.deleteVaultSecret(engagement.id, secretId);
      setRevealed((prev) => {
        const next = { ...prev };
        delete next[secretId];
        return next;
      });
      await loadAll();
    } catch (err) {
      setError(toUserError(err, "Could not remove saved login."));
    }
  };

  const handleFilePicked = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setUploading(true);
    setError(null);
    setStatusMessage(null);
    try {
      const contentB64 = await fileToBase64(file);
      const res = await api.uploadWorkspaceFile({
        engagementId: engagement.id,
        filename: file.name,
        contentB64,
      });
      setStatusMessage(
        res.openapiMessage ??
          `Uploaded ${res.relativePath} (SHA-256 ${res.sha256.slice(0, 12)}…).`,
      );
      await loadAll();
    } catch (err) {
      setError(toUserError(err, "Could not upload file into isolated workspace."));
    } finally {
      setUploading(false);
    }
  };

  const uploadedFiles = assets.filter((a) => a.kind === "uploaded_file");
  const query = assetSearch.trim().toLowerCase();
  const discovered = assets.filter((a) => {
    if (a.kind === "uploaded_file") return false;
    if (kindFilter !== "all" && a.kind !== kindFilter) return false;
    if (!query) return true;
    return (
      a.name.toLowerCase().includes(query) ||
      formatAssetSummary(a.metadataJson).toLowerCase().includes(query)
    );
  });

  return (
    <section className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Files &amp; logins</h1>
            <p className="sheet-sub">
              Visible locally · redacted in logs &amp; exports. Uploads land strictly inside this Engagement's isolated workspace (0600).
            </p>
          </div>
          <button type="button" className="pbtn" onClick={() => void loadAll()}>
            Refresh
          </button>
        </div>

        <div className="stat-strip">
          <div className="stat-tile">
            <span className="stat-val">{counts.hosts}</span>
            <span className="stat-lbl">Hosts</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{counts.endpoints}</span>
            <span className="stat-lbl">Endpoints</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{counts.services}</span>
            <span className="stat-lbl">Services</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{counts.savedLogins}</span>
            <span className="stat-lbl">Saved logins</span>
          </div>
          <div className="stat-tile">
            <span className="stat-val">{counts.uploadedFiles}</span>
            <span className="stat-lbl">Files</span>
          </div>
        </div>

        {statusMessage && (
          <div className="notice notice-ok">
            <div className="notice-body">
              <div className="notice-sub">{statusMessage}</div>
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

        <div className="tab-strip" role="tablist" aria-label="Files and logins tabs">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "credentials"}
            className={`tab-btn ${tab === "credentials" ? "active" : ""}`}
            onClick={() => setTab("credentials")}
          >
            <Key size={14} />
            Credentials ({counts.savedLogins})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "files"}
            className={`tab-btn ${tab === "files" ? "active" : ""}`}
            onClick={() => setTab("files")}
          >
            <FileArrowUp size={14} />
            Files ({counts.uploadedFiles})
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "hosts"}
            className={`tab-btn ${tab === "hosts" ? "active" : ""}`}
            onClick={() => setTab("hosts")}
          >
            <Globe size={14} />
            Discovered hosts ({counts.hosts + counts.endpoints + counts.services})
          </button>
        </div>

        {tab === "credentials" && (
          <div className="sec-block">
            <div className="tag tag-blue">
              <LockSimple size={12} weight="bold" />
              Visible locally · redacted in logs &amp; exports
            </div>

            <div className="data-list">
              {secrets.length === 0 ? (
                <div className="drow">
                  <span className="drow-sub">No saved logins yet for this engagement.</span>
                </div>
              ) : (
                secrets.map((sec) => (
                  <div key={sec.id} className="drow">
                    <div className="drow-left">
                      <Key size={15} />
                      <div>
                        <div className="drow-name">
                          {sec.label}{" "}
                          <span className="tag mono">{sec.handle}</span>
                        </div>
                        <div className="drow-sub">
                          {sec.username || "Token / API secret"}
                        </div>
                        {revealed[sec.id] !== undefined && (
                          <div className="secret-reveal">{revealed[sec.id]}</div>
                        )}
                      </div>
                    </div>
                    <div className="btn-group">
                      <button
                        type="button"
                        className="pbtn btn-tight"
                        onClick={() => void handleReveal(sec.id)}
                      >
                        {revealed[sec.id] !== undefined ? (
                          <EyeSlash size={13} />
                        ) : (
                          <Eye size={13} />
                        )}
                        {revealed[sec.id] !== undefined ? "Hide" : "Show"}
                      </button>
                      <button
                        type="button"
                        className="pbtn btn-tight"
                        onClick={() => void handleCopy(sec.id)}
                      >
                        <Copy size={13} />
                        Copy
                      </button>
                      <button
                        type="button"
                        className="pbtn pbtn-danger btn-tight"
                        aria-label={`Delete ${sec.label}`}
                        onClick={() => void handleDeleteSecret(sec.id)}
                      >
                        <Trash size={13} />
                      </button>
                    </div>
                  </div>
                ))
              )}
            </div>

            <form className="info-card" onSubmit={(e) => void handleAddSecret(e)}>
              <div className="sec-label">Add saved login or token</div>
              <div className="login-form">
                <input
                  type="text"
                  className="field-in"
                  placeholder="Label (e.g. User B token)"
                  value={newLabel}
                  onChange={(e) => setNewLabel(e.target.value)}
                />
                <input
                  type="text"
                  className="field-in"
                  placeholder="Username (optional)"
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                />
                <input
                  type="password"
                  className="field-in"
                  placeholder="Password or bearer token"
                  value={newSecret}
                  onChange={(e) => setNewSecret(e.target.value)}
                />
                <button type="submit" className="pbtn pbtn-primary">
                  Save login
                </button>
              </div>
            </form>
          </div>
        )}

        {tab === "files" && (
          <div className="sec-block">
            <div className="btn-group">
              <input
                ref={fileInputRef}
                type="file"
                className="hidden-file-input"
                onChange={(e) => void handleFilePicked(e)}
              />
              <button
                type="button"
                className="pbtn pbtn-primary"
                disabled={uploading || !containerRunning}
                onClick={() => fileInputRef.current?.click()}
              >
                <FileArrowUp size={15} />
                {uploading ? "Uploading…" : "Upload file or OpenAPI spec"}
              </button>
              {!containerRunning && (
                <span className="drow-sub">
                  Start the engagement container first to upload into its isolated workspace.
                </span>
              )}
            </div>

            <div className="data-list">
              {uploadedFiles.length === 0 ? (
                <div className="drow">
                  <span className="drow-sub">
                    Upload an OpenAPI 3.0 / 3.1 JSON or YAML spec to populate routes automatically, or upload a wordlist for ffuf (`uploads/wordlist.txt`).
                  </span>
                </div>
              ) : (
                uploadedFiles.map((file) => {
                  let meta: { relative_path?: string; sha256?: string; openapi_endpoints?: number } = {};
                  try {
                    meta = JSON.parse(file.metadataJson);
                  } catch {
                    // keep empty
                  }
                  return (
                    <div key={file.id} className="drow">
                      <div>
                        <div className="drow-name">{file.name}</div>
                        <div className="drow-sub mono">
                          {meta.relative_path ?? "uploads/"}{" "}
                          {meta.sha256 ? `· SHA-256 ${meta.sha256.slice(0, 12)}…` : ""}
                        </div>
                      </div>
                      {meta.openapi_endpoints ? (
                        <span className="tag tag-allow">
                          {meta.openapi_endpoints} OpenAPI routes
                        </span>
                      ) : (
                        <span className="tag">0600 workspace</span>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          </div>
        )}

        {tab === "hosts" && (
          <div className="sec-block">
            <div className="tool-run-bar">
              <input
                type="search"
                className="field-in"
                placeholder="Filter discovered hosts, services, or endpoints…"
                value={assetSearch}
                onChange={(e) => setAssetSearch(e.target.value)}
                aria-label="Filter discovered assets"
              />
            </div>

            <div className="filter-row">
              {(["all", "host", "endpoint", "service"] as const).map((k) => (
                <button
                  key={k}
                  type="button"
                  className={`chip-btn ${kindFilter === k ? "active" : ""}`}
                  onClick={() => setKindFilter(k)}
                >
                  {k === "all"
                    ? "All"
                    : k === "host"
                      ? `Hosts (${counts.hosts})`
                      : k === "endpoint"
                        ? `Endpoints (${counts.endpoints})`
                        : `Services (${counts.services})`}
                </button>
              ))}
            </div>

            <div className="data-list">
              {discovered.length === 0 ? (
                <div className="drow">
                  <span className="drow-sub">
                    Run a discovery tool in Plan &amp; checklist or upload an OpenAPI spec to populate hosts, services, and endpoints.
                  </span>
                </div>
              ) : (
                discovered.map((asset) => (
                  <div key={asset.id} className="drow">
                    <div>
                      <div className="drow-name mono">{asset.name}</div>
                      <div className="drow-sub">{formatAssetSummary(asset.metadataJson)}</div>
                    </div>
                    <span className="tag">
                      {asset.kind === "host"
                        ? "Host"
                        : asset.kind === "endpoint"
                          ? "Endpoint"
                          : asset.kind === "service"
                            ? "Service"
                            : "File"}
                    </span>
                  </div>
                ))
              )}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
