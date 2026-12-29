import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { PaperPlaneRight, Trash, X } from "@phosphor-icons/react";
import { IconButton } from "../../components/IconButton";
import type { VaultSecretMeta } from "../../lib/types";
import { formatCount } from "../../lib/webFormat";
import {
  cancelSending,
  changeCopy,
  discardCopy,
  dismissCopyError,
  loadLogins,
  sendCopy,
  type CopyPlace,
} from "./httpStore";
import { correctedLength, isChanged, usableLogins, type RequestCopy } from "./requestCopy";
import { findHidden } from "./VisibleText";

/** A line this long is not wrapped, because wrapping it again on every key takes too long. */
const LONG_LINE = 20_000;

interface EditorProps {
  place: CopyPlace;
  copy: RequestCopy;
  logins: VaultSecretMeta[] | null;
  /** Set when the user just asked to edit, so the cursor goes into the text. */
  wantsFocus: RefObject<boolean>;
  containerRunning: boolean;
  startingContainer: boolean;
  onStartContainer: () => void;
}

/** Changes a copy of a request and sends it. */
export function Editor({
  place,
  copy,
  logins,
  wantsFocus,
  containerRunning,
  startingContainer,
  onStartContainer,
}: EditorProps) {
  const textRef = useRef<HTMLTextAreaElement | null>(null);
  const [confirming, setConfirming] = useState(false);
  const { fields } = copy;
  const sending = copy.sending.length > 0;
  const usable = usableLogins(logins ?? []);
  const loginGone =
    logins !== null && fields.loginId !== null && !usable.some((s) => s.id === fields.loginId);

  useEffect(() => {
    if (!wantsFocus.current) return;
    wantsFocus.current = false;
    textRef.current?.focus();
    textRef.current?.setSelectionRange(0, 0);
  }, [wantsFocus]);

  const hidden = useMemo(() => findHidden(fields.text), [fields.text]);
  const length = useMemo(() => correctedLength(copy), [fields.text, copy.crlf]);
  const wraps = useMemo(
    () => fields.text.split("\n").every((line) => line.length < LONG_LINE),
    [fields.text],
  );

  const refreshLogins = () => void loadLogins(place.engagementId);
  const send = () => {
    if (containerRunning) void sendCopy(place);
  };

  return (
    <div className="http-editor">
      <div className="http-target">
        <span id="http-goes-to">Goes to</span>
        <select
          className="field-select"
          aria-label="Encrypted or not"
          value={fields.encrypted ? "https" : "http"}
          onChange={(e) => {
            const encrypted = e.target.value === "https";
            const usual = fields.encrypted ? "443" : "80";
            changeCopy(place, {
              encrypted,
              ...(fields.port === usual ? { port: encrypted ? "443" : "80" } : {}),
            });
          }}
        >
          <option value="https">https (encrypted)</option>
          <option value="http">http (not encrypted)</option>
        </select>
        <input
          type="text"
          className="field-in field-mono http-host"
          aria-label="Host"
          placeholder="Host"
          spellCheck={false}
          autoCapitalize="off"
          value={fields.host}
          onChange={(e) => changeCopy(place, { host: e.target.value })}
        />
        <input
          type="text"
          inputMode="numeric"
          className="field-in field-mono http-port"
          aria-label="Port"
          placeholder="Port"
          value={fields.port}
          onChange={(e) => changeCopy(place, { port: e.target.value.replace(/\D/g, "").slice(0, 5) })}
        />
        <select
          className="field-select"
          aria-label="Saved login to use"
          data-tip="Added when it is sent. Its value is never shown here."
          value={fields.loginId ?? ""}
          onPointerEnter={refreshLogins}
          onFocus={refreshLogins}
          onChange={(e) => changeCopy(place, { loginId: e.target.value || null })}
        >
          <option value="">Without a login</option>
          {loginGone && <option value={fields.loginId ?? ""}>Login no longer saved</option>}
          {usable.map((login) => (
            <option key={login.id} value={login.id}>
              As {login.label}
            </option>
          ))}
        </select>
      </div>

      {copy.notes.map((note) => (
        <p key={note} className="http-note">
          {note}
        </p>
      ))}

      <textarea
        ref={textRef}
        className="http-text http-edit"
        aria-label="Request to send"
        spellCheck={false}
        autoCapitalize="off"
        autoComplete="off"
        wrap={wraps ? "soft" : "off"}
        value={fields.text}
        onChange={(e) => changeCopy(place, { text: e.target.value })}
        onKeyDown={(e) => {
          if (e.key !== "Enter" || !(e.metaKey || e.ctrlKey) || e.repeat) return;
          e.preventDefault();
          send();
        }}
      />

      {hidden && (
        <p className="http-note warn" role="status">
          {hidden.count === 1
            ? `There is a character you can’t see in line ${hidden.line}.`
            : `There are ${formatCount(hidden.count)} characters you can’t see, the first in line ${hidden.line}.`}
        </p>
      )}
      {length !== null && (
        <p className="http-note">Content-Length becomes {length} when this is sent.</p>
      )}
      {copy.error && (
        <div className="notice notice-err" role="alert">
          <div className="notice-sub">{copy.error}</div>
          <IconButton label="Dismiss" onClick={() => dismissCopyError(place)}>
            <X size={15} />
          </IconButton>
        </div>
      )}
      {!containerRunning && (
        <p className="http-note">The container is off, so nothing can be sent.</p>
      )}

      <div className="http-send">
        {containerRunning ? (
          <button
            type="button"
            className="pbtn pbtn-primary"
            data-tip="Cmd or Ctrl + Enter"
            onClick={send}
          >
            <PaperPlaneRight size={13} />
            Send
          </button>
        ) : (
          <button
            type="button"
            className="pbtn pbtn-primary"
            disabled={startingContainer}
            onClick={onStartContainer}
          >
            {startingContainer ? "Starting…" : "Start container"}
          </button>
        )}
        {sending && (
          <button
            type="button"
            className="pbtn"
            disabled={copy.sending.every((s) => s.cancelled)}
            onClick={() => cancelSending(place)}
          >
            Cancel
          </button>
        )}
        <span className="http-gap" />
        {confirming ? (
          <div className="row-acts confirm">
            <button type="button" className="pbtn pbtn-danger" onClick={() => discardCopy(place)}>
              <Trash size={14} />
              Discard changes
            </button>
            <IconButton label="Keep them" autoFocus onClick={() => setConfirming(false)}>
              <X size={15} />
            </IconButton>
          </div>
        ) : (
          <IconButton
            label="Discard this copy"
            onClick={() => (isChanged(copy) ? setConfirming(true) : discardCopy(place))}
          >
            <Trash size={15} />
          </IconButton>
        )}
      </div>
    </div>
  );
}
