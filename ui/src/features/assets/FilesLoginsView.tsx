import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowClockwise,
  ArrowsLeftRight,
  Check,
  Copy,
  Eye,
  EyeSlash,
  File,
  FileArrowUp,
  Key,
  Plus,
  Trash,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { Segmented } from "../../components/Segmented";
import { ShortSecretHint } from "../../components/ShortSecretHint";
import { useSlidingMark } from "../../lib/useSlidingMark";
import { api, toUserError } from "../../lib/api";
import { filterForAsset } from "../../lib/webFormat";
import type {
  Asset,
  AssetCounts,
  AssetKind,
  Engagement,
  VaultSecretMeta,
} from "../../lib/types";

/** What a saved login is, because each is sent to a target in its own way. */
const LOGIN_KINDS = {
  target_login: { label: "Password", ask: "Password", shown: "Password" },
  api_token: { label: "Token", ask: "Token, without “Bearer”", shown: "Token" },
  session_cookie: { label: "Cookie", ask: "Cookie, such as session=…", shown: "Cookie" },
} as const;

type LoginKind = keyof typeof LOGIN_KINDS;

interface FilesLoginsViewProps {
  engagement: Engagement;
  containerRunning: boolean;
  refreshToken: number;
  /** Opens HTTP with this filter. */
  onShowRequests: (filter: string) => void;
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
    if (typeof parsed.encryption === "string" && parsed.encryption) parts.push(parsed.encryption);
    if (typeof parsed.encryption_problem === "string" && parsed.encryption_problem) {
      parts.push(parsed.encryption_problem);
    }
    if (typeof parsed.severity === "string" && parsed.severity) parts.push(`Severity: ${parsed.severity}`);
    if (typeof parsed.summary === "string" && parsed.summary) parts.push(parsed.summary);
    if (typeof parsed.source === "string" && parsed.source) parts.push(`Source: ${parsed.source}`);
    if (parts.length > 0) return parts.join(" · ");
  } catch {
    // ignore malformed metadata
  }
  return "Discovered asset";
}

function fileToBase64(file: globalThis.File): Promise<string> {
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
  onShowRequests,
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
  const [newKind, setNewKind] = useState<LoginKind>("target_login");
  const [newSecret, setNewSecret] = useState("");

  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [addingLogin, setAddingLogin] = useState(false);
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
      setError(toUserError(err, "Could not load Files & logins."));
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
        kind: newKind,
        notes: "",
      });
      setNewLabel("");
      setNewUsername("");
      setNewSecret("");
      setAddingLogin(false);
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
    setConfirmDeleteId(null);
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

  const { groupRef: tabsRef, markRef: tabMarkRef } = useSlidingMark<HTMLDivElement>(tab);
  const discoveredTotal = counts.hosts + counts.endpoints + counts.services;

  return (
    <section className="sheet">
      <div className="sheet-inner">
        <div className="sheet-head">
          <div>
            <h1 className="sheet-title">Files &amp; logins</h1>
            <p className="sheet-sub">
              Only for {engagement.name}, never shared with other engagements.
            </p>
          </div>
          <div className="btn-group">
            <IconButton label="Refresh" onClick={() => void loadAll()}>
              <ArrowClockwise size={16} />
            </IconButton>
            {tab === "credentials" && (
              <button
                type="button"
                className={`pbtn ${addingLogin ? "" : "pbtn-primary"}`}
                aria-expanded={addingLogin}
                onClick={() => setAddingLogin((v) => !v)}
              >
                <Plus size={13} />
                Add login
              </button>
            )}
            {tab === "files" && (
              <button
                type="button"
                className="pbtn pbtn-primary"
                disabled={uploading || !containerRunning}
                onClick={() => fileInputRef.current?.click()}
              >
                <FileArrowUp size={14} />
                {uploading ? "Uploading…" : "Upload file"}
              </button>
            )}
          </div>
        </div>

        <input
          ref={fileInputRef}
          type="file"
          className="hidden-file-input"
          onChange={(e) => void handleFilePicked(e)}
        />

        {statusMessage && (
          <div className="notice" role="status">
            <div className="notice-sub">{statusMessage}</div>
            <IconButton label="Dismiss" onClick={() => setStatusMessage(null)}>
              <X size={15} />
            </IconButton>
          </div>
        )}

        {error && (
          <div className="notice notice-err" role="alert">
            <div className="notice-sub">{error}</div>
          </div>
        )}

        <div
          ref={tabsRef}
          className="tab-strip"
          role="tablist"
          aria-label="Files and logins"
        >
          <span ref={tabMarkRef} className="tab-mark" aria-hidden="true" />
          {(
            [
              ["credentials", `Logins (${counts.savedLogins})`],
              ["files", `Files (${counts.uploadedFiles})`],
              ["hosts", `Discovered (${discoveredTotal})`],
            ] as [ActiveTab, string][]
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={tab === key}
              className={`tab-btn ${tab === key ? "active" : ""}`}
              onClick={() => setTab(key)}
            >
              {label}
            </button>
          ))}
        </div>

        {tab === "credentials" && (
          <div className="sec-block">
            {addingLogin && (
              <form className="inline-form" onSubmit={(e) => void handleAddSecret(e)}>
                <input
                  type="text"
                  className="field-in"
                  placeholder="Name, such as User B"
                  value={newLabel}
                  autoFocus
                  onChange={(e) => setNewLabel(e.target.value)}
                  aria-label="Login name"
                />
                <input
                  type="text"
                  className="field-in"
                  placeholder="Username (optional)"
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                  aria-label="Username"
                />
                <select
                  className="field-select"
                  value={newKind}
                  onChange={(e) => setNewKind(e.target.value as LoginKind)}
                  aria-label="What it is"
                >
                  {(Object.keys(LOGIN_KINDS) as LoginKind[]).map((kind) => (
                    <option key={kind} value={kind}>
                      {LOGIN_KINDS[kind].label}
                    </option>
                  ))}
                </select>
                <input
                  type="password"
                  className="field-in"
                  placeholder={LOGIN_KINDS[newKind].ask}
                  value={newSecret}
                  onChange={(e) => setNewSecret(e.target.value)}
                  aria-label={LOGIN_KINDS[newKind].label}
                />
                <ShortSecretHint secret={newSecret} />
                <p className="hint">
                  {newKind === "target_login"
                    ? "Tools can’t sign in with a password. Save a token or cookie for that."
                    : "Tools and the agent can send it with their requests. The agent asks you first."}
                </p>
                <button
                  type="submit"
                  className="pbtn pbtn-primary"
                  disabled={!newLabel.trim() || !newSecret}
                >
                  <Check size={14} />
                  Save login
                </button>
                <IconButton
                  label="Cancel"
                  onClick={() => {
                    setNewLabel("");
                    setNewUsername("");
                    setNewSecret("");
                    setAddingLogin(false);
                  }}
                >
                  <X size={15} />
                </IconButton>
              </form>
            )}

            <div className="data-list">
              {secrets.map((sec) => {
                const shown = revealed[sec.id] !== undefined;
                return (
                  <div key={sec.id} className="drow">
                    <div className="drow-left">
                      <Key size={16} />
                      <div className="drow-main">
                        <div className="drow-name">{sec.label}</div>
                        <div className="drow-sub">{[sec.kind in LOGIN_KINDS ? LOGIN_KINDS[sec.kind as LoginKind].shown : null, sec.username]
                            .filter(Boolean)
                            .join(" · ")}</div>
                        {shown && <div className="secret-reveal">{revealed[sec.id]}</div>}
                      </div>
                    </div>
                    {confirmDeleteId === sec.id ? (
                      <div className="row-acts confirm">
                        <button
                          type="button"
                          className="pbtn pbtn-danger"
                          onClick={() => void handleDeleteSecret(sec.id)}
                        >
                          <Trash size={14} />
                          Delete login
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
                        <IconButton
                          label={shown ? `Hide ${sec.label}` : `Show ${sec.label}`}
                          onClick={() => void handleReveal(sec.id)}
                        >
                          {shown ? <EyeSlash size={16} /> : <Eye size={16} />}
                        </IconButton>
                        <IconButton
                          label={`Copy ${sec.label}`}
                          onClick={() => void handleCopy(sec.id)}
                        >
                          <Copy size={16} />
                        </IconButton>
                        <IconButton
                          label={`Delete ${sec.label}`}
                          onClick={() => setConfirmDeleteId(sec.id)}
                        >
                          <Trash size={16} />
                        </IconButton>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
            <p className="hint">
              {secrets.length === 0
                ? "No logins yet. Add two test accounts to check whether one can see the other’s data."
                : "Encrypted on this computer, and removed from saved logs."}
            </p>
          </div>
        )}

        {tab === "files" && (
          <div className="sec-block">
            <div className="data-list">
              {uploadedFiles.map((file) => {
                let meta: {
                  relative_path?: string;
                  sha256?: string;
                  openapi_endpoints?: number;
                } = {};
                try {
                  meta = JSON.parse(file.metadataJson);
                } catch {
                  // keep empty
                }
                return (
                  <div key={file.id} className="drow">
                    <div className="drow-left">
                      <File size={16} />
                      <div className="drow-main">
                        <div className="drow-name">{file.name}</div>
                        <div className="drow-sub">
                          {meta.openapi_endpoints
                            ? `${meta.openapi_endpoints} endpoints added · `
                            : ""}
                          <span className="mono">{meta.relative_path ?? "uploads/"}</span>
                        </div>
                      </div>
                    </div>
                    {meta.sha256 && (
                      <span className="mono" data-tip={`SHA-256 ${meta.sha256}`}>
                        {meta.sha256.slice(0, 8)}
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
            <p className="hint">
              {containerRunning
                ? "An OpenAPI 3.0 or 3.1 file adds its endpoints. For ffuf, upload a word list named wordlist.txt."
                : "Start the container in Scope & rules to upload files."}
            </p>
          </div>
        )}

        {tab === "hosts" && (
          <div className="sec-block">
            <div className="btn-group">
              <input
                type="search"
                className="field-in wide"
                placeholder="Filter by name, title or product"
                value={assetSearch}
                onChange={(e) => setAssetSearch(e.target.value)}
                aria-label="Filter discovered items"
              />
              <Segmented<"all" | AssetKind>
                label="Show"
                value={kindFilter}
                options={[
                  { value: "all", label: "All" },
                  { value: "host", label: `Hosts ${counts.hosts}` },
                  { value: "endpoint", label: `Endpoints ${counts.endpoints}` },
                  { value: "service", label: `Services ${counts.services}` },
                ]}
                onChange={setKindFilter}
              />
            </div>

            <div className="data-list">
              {discovered.map((asset) => (
                <div key={asset.id} className="drow">
                  <div className="drow-main">
                    <div className="drow-name mono-name">{asset.name}</div>
                    <div className="drow-sub">{formatAssetSummary(asset.metadataJson)}</div>
                  </div>
                  <div className="row-acts">
                    <span className="tag">
                      {asset.kind === "host"
                        ? "Host"
                        : asset.kind === "endpoint"
                          ? "Endpoint"
                          : "Service"}
                    </span>
                    {asset.kind !== "service" && (
                      <IconButton
                        label={`Show requests to ${asset.name}`}
                        onClick={() => onShowRequests(filterForAsset(asset.name))}
                      >
                        <ArrowsLeftRight size={16} />
                      </IconButton>
                    )}
                  </div>
                </div>
              ))}
            </div>
            {discovered.length === 0 && (
              <p className="hint">
                {discoveredTotal === 0
                  ? "Nothing found yet. Run a discovery step from the plan, or upload an OpenAPI file."
                  : "Nothing matches this filter."}
              </p>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
