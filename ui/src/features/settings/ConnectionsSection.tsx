import { useEffect, useState } from "react";
import {
  ArrowClockwise,
  CheckCircle,
  ListChecks,
  PencilSimple,
  Plus,
  Trash,
  WarningCircle,
  X,
} from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import { StateIcon } from "../../components/StateIcon";
import { formatTokens, formatUsd, modelName } from "../../lib/aiFormat";
import { api, toUserError } from "../../lib/api";
import type {
  AiConnection,
  AiModel,
  ConnectionKind,
  OwnModelFacts,
  RequestFormat,
  RunsOn,
  Thinking,
} from "../../lib/types";

const KINDS: { id: ConnectionKind; label: string; address: string; keyHint: string }[] = [
  {
    id: "orbit",
    label: "Orbit",
    address: "http://127.0.0.1:8768",
    keyHint: "Paste the key from Orbit",
  },
  {
    id: "open_router",
    label: "OpenRouter",
    address: "https://openrouter.ai/api/v1",
    keyHint: "Paste your key",
  },
  {
    id: "cloud_provider",
    label: "Other cloud provider",
    address: "",
    keyHint: "Paste your key",
  },
  {
    id: "own_server",
    label: "Own server",
    address: "http://127.0.0.1:11434",
    keyHint: "Only if your server needs one",
  },
];

const FORMATS: { id: RequestFormat | "auto"; label: string }[] = [
  { id: "auto", label: "Auto, for each model" },
  { id: "chat_completions", label: "OpenAI Chat Completions" },
  { id: "responses", label: "OpenAI Responses" },
  { id: "messages", label: "Anthropic Messages" },
];

function kindInfo(kind: ConnectionKind) {
  return KINDS.find((k) => k.id === kind) ?? KINDS[0];
}

function whereText(connection: AiConnection): string {
  if (connection.kind === "orbit") return "Passes requests to cloud providers";
  return connection.runsOn === "own_device" ? "Runs on your own device" : "Cloud";
}

/** True when anyone on the network between here and the server could read what is sent. */
function isReadableOnNetwork(address: string): boolean {
  const match = /^http:\/\/(\[[^\]]*\]|[^/:]*)/i.exec(address.trim());
  if (!match) return false;
  const host = match[1].toLowerCase();
  return !(
    host === "" ||
    host === "localhost" ||
    host.endsWith(".localhost") ||
    host === "[::1]" ||
    host.startsWith("127.")
  );
}

interface ConnectionsSectionProps {
  /** The first saved key changes how keys are protected, which Settings also shows. */
  onKeySaved: () => void;
}

/** Settings: the servers Rift can use models from, and which of their models to offer. */
export function ConnectionsSection({ onKeySaved }: ConnectionsSectionProps) {
  const [connections, setConnections] = useState<AiConnection[] | null>(null);
  /** A connection's ID, "new", or nothing. */
  const [editing, setEditing] = useState<string | null>(null);
  const [picking, setPicking] = useState<string | null>(null);
  const [confirmingDelete, setConfirmingDelete] = useState<string | null>(null);
  const [reloading, setReloading] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .listAiConnections()
      .then(setConnections)
      .catch((err) => setError(toUserError(err, "Could not load your AI connections.")));
  }, []);

  const change = async (action: () => Promise<AiConnection[]>, fallback: string) => {
    setError(null);
    try {
      setConnections(await action());
    } catch (err) {
      setError(toUserError(err, fallback));
    }
  };

  const handleReload = async (connection: AiConnection) => {
    setReloading(connection.id);
    await change(
      () => api.reloadAiModels(connection.id),
      `Could not load the models of ${connection.name}.`,
    );
    setReloading(null);
  };

  const handleDelete = async (connection: AiConnection) => {
    setConfirmingDelete(null);
    await change(
      () => api.deleteAiConnection(connection.id),
      `Could not remove ${connection.name}.`,
    );
  };

  const handleSaved = (next: AiConnection[], keySaved: boolean) => {
    const known = new Set(connections?.map((c) => c.id));
    const added = next.find((c) => !known.has(c.id));
    setConnections(next);
    setEditing(null);
    setError(null);
    // A new connection offers nothing until some of its models are ticked.
    if (added) setPicking(added.id);
    if (keySaved) onKeySaved();
  };

  const offered = (connections ?? []).flatMap((connection) =>
    connection.models
      .filter((m) => m.chosen && ((m.available && m.usable) || m.isDefault))
      .map((model) => ({ connection, model })),
  );
  const defaultIndex = offered.findIndex(({ model }) => model.isDefault);

  return (
    <div className="sec-block">
      <div className="sec-label sec-split">
        <span>AI connections</span>
        <button
          type="button"
          className="pbtn"
          aria-expanded={editing === "new"}
          onClick={() => setEditing(editing === "new" ? null : "new")}
        >
          <Plus size={13} />
          Add connection
        </button>
      </div>

      {error && (
        <div className="notice notice-err" role="alert">
          <div className="notice-sub">{error}</div>
          <IconButton label="Dismiss" onClick={() => setError(null)}>
            <X size={15} />
          </IconButton>
        </div>
      )}

      {editing === "new" && (
        <ConnectionForm onSaved={handleSaved} onCancel={() => setEditing(null)} />
      )}

      {connections?.length === 0 && editing !== "new" && (
        <p className="hint">
          Connect a model to use AI in Rift, such as Orbit on your Mac, OpenRouter, or Ollama on this computer.
        </p>
      )}

      {offered.length > 0 && (
        <div className="setting-row">
          <div className="sr-info">
            <div className="sr-name">New chats start with</div>
            <div className="sr-desc">You can switch models inside a chat.</div>
          </div>
          <div className="sr-ctrl">
            <select
              className="field-select"
              aria-label="New chats start with"
              value={defaultIndex}
              onChange={(e) => {
                const pick = offered[Number(e.target.value)];
                if (!pick) return;
                void change(
                  () => api.setDefaultAiModel(pick.connection.id, pick.model.reported.id),
                  "Could not change the model for new chats.",
                );
              }}
            >
              {defaultIndex < 0 && (
                <option value={-1} disabled>
                  Choose a model
                </option>
              )}
              {offered.map(({ connection, model }, index) => (
                <option key={`${connection.id} ${model.reported.id}`} value={index}>
                  {modelName(model)} · {connection.name}
                  {model.available && model.usable ? "" : " (no longer offered)"}
                </option>
              ))}
            </select>
          </div>
        </div>
      )}

      <div className="data-list">
        {connections?.map((connection) => {
          const chosen = connection.models.filter((m) => m.chosen);
          const missing = chosen.filter((m) => !m.available || !m.usable).length;
          const loading = reloading === connection.id;
          return (
            <div key={connection.id}>
              <div className="drow">
                <div className="drow-left">
                  {missing > 0 ? (
                    <StateIcon label="Some chosen models are no longer offered" tone="warn">
                      <WarningCircle size={16} />
                    </StateIcon>
                  ) : (
                    <StateIcon label="Models loaded">
                      <CheckCircle size={16} />
                    </StateIcon>
                  )}
                  <div className="drow-main">
                    <div className="drow-name">{connection.name}</div>
                    <div className="drow-sub">
                      {loading
                        ? "Loading models…"
                        : `${chosen.length} of ${connection.models.length} models chosen · ${whereText(connection)}`}
                    </div>
                  </div>
                </div>
                {confirmingDelete === connection.id ? (
                  <div className="row-acts confirm">
                    <button
                      type="button"
                      className="pbtn pbtn-danger"
                      onClick={() => void handleDelete(connection)}
                    >
                      <Trash size={14} />
                      Remove connection and key
                    </button>
                    <IconButton
                      label="Keep it"
                      autoFocus
                      onClick={() => setConfirmingDelete(null)}
                    >
                      <X size={15} />
                    </IconButton>
                  </div>
                ) : (
                  <div className="row-acts">
                    <IconButton
                      label={`Choose models from ${connection.name}`}
                      active={picking === connection.id}
                      aria-expanded={picking === connection.id}
                      onClick={() =>
                        setPicking(picking === connection.id ? null : connection.id)
                      }
                    >
                      <ListChecks size={16} />
                    </IconButton>
                    <IconButton
                      label={`Load models again from ${connection.name}`}
                      disabled={reloading !== null}
                      onClick={() => void handleReload(connection)}
                    >
                      <ArrowClockwise size={16} className={loading ? "spin" : undefined} />
                    </IconButton>
                    <IconButton
                      label={`Edit ${connection.name}`}
                      active={editing === connection.id}
                      aria-expanded={editing === connection.id}
                      onClick={() =>
                        setEditing(editing === connection.id ? null : connection.id)
                      }
                    >
                      <PencilSimple size={16} />
                    </IconButton>
                    <IconButton
                      label={`Remove ${connection.name}`}
                      onClick={() => setConfirmingDelete(connection.id)}
                    >
                      <Trash size={16} />
                    </IconButton>
                  </div>
                )}
              </div>
              {editing === connection.id && (
                <ConnectionForm
                  existing={connection}
                  onSaved={handleSaved}
                  onCancel={() => setEditing(null)}
                />
              )}
              {picking === connection.id && (
                <ModelPicker
                  connection={connection}
                  onChoose={(model, isChosen) =>
                    void change(
                      () => api.setAiModelChosen(connection.id, model.reported.id, isChosen),
                      "Could not change that model.",
                    )
                  }
                  onOwnFacts={(model, own) =>
                    void change(
                      () => api.setOwnModelFacts(connection.id, model.reported.id, own),
                      "Could not save that.",
                    )
                  }
                />
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

interface ConnectionFormProps {
  existing?: AiConnection;
  onSaved: (next: AiConnection[], keySaved: boolean) => void;
  onCancel: () => void;
}

function ConnectionForm({ existing, onSaved, onCancel }: ConnectionFormProps) {
  const [kind, setKind] = useState<ConnectionKind>(existing?.kind ?? "orbit");
  const [address, setAddress] = useState(existing?.baseUrl ?? kindInfo("orbit").address);
  const [key, setKey] = useState("");
  const [format, setFormat] = useState<RequestFormat | "auto">(existing?.format ?? "auto");
  const [runsOn, setRunsOn] = useState<RunsOn>(existing?.runsOn ?? "cloud");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleKind = (next: ConnectionKind) => {
    // Keep an address the user typed; replace one that was only filled in.
    if (address.trim() === "" || address === kindInfo(kind).address) {
      setAddress(kindInfo(next).address);
    }
    setKind(next);
    setError(null);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (saving) return;
    setSaving(true);
    setError(null);
    const typedKey = key.trim();
    try {
      const next = await api.saveAiConnection({
        id: existing?.id ?? null,
        kind,
        baseUrl: address,
        format: format === "auto" ? null : format,
        runsOn,
        key: typedKey || null,
      });
      onSaved(next, typedKey !== "");
    } catch (err) {
      setError(toUserError(err, "Could not connect to that server."));
      setSaving(false);
    }
  };

  const movesSavedKey =
    existing !== undefined &&
    existing.hasKey &&
    key.trim() === "" &&
    address.trim() !== existing.baseUrl;
  const changesServer =
    existing === undefined ||
    kind !== existing.kind ||
    address.trim() !== existing.baseUrl ||
    key.trim() !== "";

  return (
    <form className="conn-form" onSubmit={(e) => void handleSubmit(e)}>
      <label>
        Type
        <select
          className="field-select conn-in"
          value={kind}
          autoFocus
          onChange={(e) => handleKind(e.target.value as ConnectionKind)}
        >
          {KINDS.map((k) => (
            <option key={k.id} value={k.id}>
              {k.label}
            </option>
          ))}
        </select>
      </label>
      <label>
        Address
        <input
          type="text"
          className="field-in"
          value={address}
          placeholder="https://api.example.com/v1"
          spellCheck={false}
          onChange={(e) => setAddress(e.target.value)}
        />
      </label>
      {isReadableOnNetwork(address) && (
        <p className="hint conn-hint">
          This address isn't encrypted, so others on the network could read your key and chats.
        </p>
      )}
      <label>
        Key
        <input
          type="password"
          className="field-in"
          value={key}
          autoComplete="off"
          placeholder={
            existing?.hasKey ? "Saved. Paste a new one to replace it" : kindInfo(kind).keyHint
          }
          onChange={(e) => setKey(e.target.value)}
        />
      </label>
      {movesSavedKey && (
        <p className="hint conn-hint">Your saved key will be sent to the new address.</p>
      )}
      {kind !== "orbit" && (
        <label>
          Format
          <select
            className="field-select conn-in"
            value={format}
            onChange={(e) => setFormat(e.target.value as RequestFormat | "auto")}
          >
            {FORMATS.map((f) => (
              <option key={f.id} value={f.id}>
                {f.label}
              </option>
            ))}
          </select>
        </label>
      )}
      {kind === "own_server" && (
        <>
          <label>
            Models run
            <select
              className="field-select conn-in"
              value={runsOn}
              onChange={(e) => setRunsOn(e.target.value as RunsOn)}
            >
              <option value="cloud">In the cloud</option>
              <option value="own_device">On my own device</option>
            </select>
          </label>
          <p className="hint conn-hint">
            Local AI only allows models on your own device. A server on this computer can still pass
            requests to the cloud, so Rift can't tell by itself.
          </p>
        </>
      )}
      {error && (
        <div className="notice notice-err" role="alert">
          <div className="notice-sub">{error}</div>
        </div>
      )}
      <div className="btn-group conn-acts">
        <button
          type="submit"
          className="pbtn pbtn-primary"
          disabled={saving || address.trim() === ""}
        >
          {saving ? "Connecting…" : changesServer ? "Load models" : "Save"}
        </button>
        <button type="button" className="pbtn" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function modelFacts(model: AiModel, connection: AiConnection): string {
  const { reported } = model;
  if (!model.available) return `No longer offered by ${connection.name}`;
  if (!model.usable) return "Needs a newer version of Rift";
  const facts: string[] = [];
  if (connection.kind === "own_server") {
    facts.push(model.runsOn === "own_device" ? "On your own device" : "Cloud");
  }
  const context = reported.context ?? model.own.context;
  facts.push(context === null ? "Size unknown" : `Reads ${formatTokens(context)} tokens`);
  if (model.runsOn === "cloud") {
    const { input, output } = reported.prices;
    facts.push(
      input === null || output === null
        ? "Price unknown"
        : input === 0 && output === 0
          ? "Free"
          : `${formatUsd(input)} in, ${formatUsd(output)} out per million tokens`,
    );
  }
  if ((reported.tools ?? model.own.tools) === false) facts.push("Chat only");
  return facts.join(" · ");
}

interface ModelPickerProps {
  connection: AiConnection;
  onChoose: (model: AiModel, chosen: boolean) => void;
  onOwnFacts: (model: AiModel, own: OwnModelFacts) => void;
}

function ModelPicker({ connection, onChoose, onOwnFacts }: ModelPickerProps) {
  const [query, setQuery] = useState("");
  // Chosen ones come first, as they were on opening: a row must not jump away when it is ticked.
  const [first] = useState(
    () => new Set(connection.models.filter((m) => m.chosen).map((m) => m.reported.id)),
  );

  if (connection.models.length === 0) {
    return (
      <p className="hint model-list">
        {connection.name} has no models yet. Add one there, then load the models again.
      </p>
    );
  }

  const wanted = query.trim().toLowerCase();
  const shown = connection.models.filter(
    (m) =>
      modelName(m).toLowerCase().includes(wanted) ||
      m.reported.id.toLowerCase().includes(wanted),
  );
  const ordered = [
    ...shown.filter((m) => first.has(m.reported.id)),
    ...shown.filter((m) => !first.has(m.reported.id)),
  ];

  return (
    <div className="model-list">
      {connection.models.length > 8 && (
        <input
          type="search"
          className="field-in"
          placeholder="Find a model"
          aria-label={`Find a model from ${connection.name}`}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      )}
      <div className="model-rows" role="group" aria-label={`Models from ${connection.name}`}>
        {ordered.map((model) => (
          <div key={model.reported.id}>
            <label className="model-row">
              <input
                type="checkbox"
                checked={model.chosen}
                disabled={!model.chosen && !model.usable}
                onChange={(e) => onChoose(model, e.target.checked)}
              />
              <span className="drow-main">
                <span className="drow-name">{modelName(model)}</span>
                <span className="drow-sub">{modelFacts(model, connection)}</span>
              </span>
            </label>
            {model.chosen && model.available && (
              <OwnFacts model={model} onSave={(own) => onOwnFacts(model, own)} />
            )}
          </div>
        ))}
        {ordered.length === 0 && <p className="hint">No model matches “{query.trim()}”.</p>}
      </div>
    </div>
  );
}

/** What can be set by hand for a model whose server says nothing about thinking. */
const OWN_THINKING: { key: string; label: string; value: Thinking | null }[] = [
  { key: "unknown", label: "Set by the model", value: null },
  { key: "on_off", label: "On or off", value: "on_off" },
  { key: "low_high", label: "Low to high", value: { levels: ["low", "medium", "high"] } },
  {
    key: "off_xhigh",
    label: "Off to extra high",
    value: { levels: ["off", "low", "medium", "high", "xhigh"] },
  },
];

function ownThinkingKey(thinking: Thinking | null): string {
  const text = JSON.stringify(thinking);
  return OWN_THINKING.find((t) => JSON.stringify(t.value) === text)?.key ?? "unknown";
}

/** Lets the user fill in what a model's server doesn't say. */
function OwnFacts({
  model,
  onSave,
}: {
  model: AiModel;
  onSave: (own: OwnModelFacts) => void;
}) {
  const [size, setSize] = useState(model.own.context?.toString() ?? "");
  const { context, tools, thinking } = model.reported;
  if (context !== null && tools !== null && thinking !== null) return null;

  const saveSize = () => {
    const context = Number(size) > 0 ? Number(size) : null;
    if (context !== model.own.context) onSave({ ...model.own, context });
  };
  return (
    <div className="own-facts">
      {model.reported.context === null && (
        <label>
          Size in tokens
          <input
            type="text"
            inputMode="numeric"
            className="field-in field-sm"
            placeholder="Unknown"
            value={size}
            onChange={(e) => setSize(e.target.value.replace(/\D/g, ""))}
            onBlur={saveSize}
            onKeyDown={(e) => e.key === "Enter" && saveSize()}
          />
        </label>
      )}
      {model.reported.tools === null && (
        <label data-tip="Turn off if this model answers with an error about tools">
          <input
            type="checkbox"
            checked={model.own.tools ?? true}
            onChange={(e) => onSave({ ...model.own, tools: e.target.checked ? null : false })}
          />
          Can look things up in the engagement
        </label>
      )}
      {model.reported.thinking === null && (
        <label data-tip="Choose what this model really has. A setting it doesn't know can make it refuse">
          Thinking
          <select
            className="field-select"
            value={ownThinkingKey(model.own.thinking)}
            onChange={(e) =>
              onSave({
                ...model.own,
                thinking: OWN_THINKING.find((t) => t.key === e.target.value)?.value ?? null,
                level: null,
              })
            }
          >
            {OWN_THINKING.map((t) => (
              <option key={t.key} value={t.key}>
                {t.label}
              </option>
            ))}
          </select>
        </label>
      )}
    </div>
  );
}
