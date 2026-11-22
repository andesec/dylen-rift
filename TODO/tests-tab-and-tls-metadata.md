# Tests tab and HTTPS certificate metadata — 2026-11-18

## Requested behavior

- One read-only **Tests** tab in the terminal dock. It streams managed HTTP and
  browser actions for the current engagement session: method and URL, status,
  duration, size, a short certificate line, a small header set, and a body
  preview. It is a view of managed actions, not shell execution.
- Managed HTTPS results carry the upstream TLS certificate metadata: leaf
  SHA-256 fingerprint, subject, issuer, SANs, validity window, negotiated TLS
  version and cipher, and chain length. The metadata is stored with the action
  evidence and shown in Activity with the response.
- The terminal dock stays the shell for shell jobs. The Tests tab is read-only,
  cannot be closed while its session is open, and does not offer Take/Return,
  Interrupt, Stop, or terminal input.

## Decisions

| Decision | Choice | Why |
| --- | --- | --- |
| Tests source | Managed HTTP and browser actions only | These are the steps that never enter the PTY. Shell and DNS already appear in the shell tab. |
| Tab shape | One chronological tab per session | Avoids tab churn; matches how a run is read. |
| Entry timing | Append when the action returns | Dispatch is the single point that holds status, timing, headers, body, and TLS data. |
| Retention | Last 100,000 characters, like terminal job output | Bounds bridge memory and snapshot size; the full body remains in evidence. The terminal dock still has 20k lines of xterm scrollback. |
| TLS source | Upstream certificate on the managed HTTP exchange | No new network path; the gateway already holds the verified TLS connection. |
| TLS transport | One bounded base64 JSON response header, stripped by the worker | Reuses the existing request/result path without a new control endpoint. |
| Browser TLS | Not collected per subresource in this pass | Browser network items are recorded by request id; surfacing their certificates needs journal correlation and is separate work. |
| Restart | Tests log is live-only; past actions remain in Activity | No new evidence replay path. The tab appears with the first new action. |

## Expected files

- `app/runtime/protocol.py` — shared target-TLS header name.
- `app/runtime/gateway.py` — read the upstream certificate after the response
  headers arrive, stamp bounded metadata, remove any upstream-supplied header
  of the same name, and stamp the pinned-exchange result.
- `app/runtime/http.py` — strip all `X-Dylen-*` headers from the returned
  header map and decode the certificate metadata.
- `app/runtime/execution.py` — carry `target_tls` on `ManagedHttpResult`.
- `app/tools/dispatch.py` — `Observation.test_entry`, certificate block in the
  HTTP output and evidence metadata, compact entries for HTTP and browser
  outcomes.
- `app/ui/desktop_bridge.py` — per-session tests log, synthetic read-only job
  in the terminal workspace snapshot, live frame emission, control-character
  sanitization, action-id deduplication.
- `desktop/src/renderer/src/App.tsx` — do not auto-open the dock for the Tests
  job.
- `desktop/src/renderer/src/components/TerminalDock.tsx` — Tests label, no
  state dot or close button, no job controls, read-only pane, sensible status
  copy.
- This plan and `agent/notes/14-terminal-ui-handoff.md`.

## Failure paths

- Gateway cannot read a certificate (plain HTTP, resumed TLS without a
  certificate list): no TLS header; the action still completes.
- Malformed or oversized TLS header: worker ignores it; headers still return.
- Certificate fields contain control characters or long values: bounded at the
  gateway and sanitized again before the xterm write.
- Tests job arrives before the renderer has it: the client requests a workspace
  snapshot, which contains the accumulated log.
- Session switch: the log is keyed by engagement and session; a mismatch starts
  an empty log and the old tab disappears with the workspace replacement.
- Duplicate observation delivery: entries are deduplicated by action id.
- Text retention overflow: oldest text is dropped from the snapshot tail; the
  tab notes truncation through the existing snapshot-truncated state.

## Verification boundary

Implementation is verified by source inspection against these paths, a syntax
compile, image and app builds, and a live `GET https://dylen.app` check of the
Tests tab and Activity certificate block. No automated tests, lint, format, or
type checks are run. Browser per-subresource certificates remain unverified and
out of scope.

## Outcome

| Area | Implemented / evidence |
| --- | --- |
| Tests tab | Per-session bridge log, synthetic `tests-` job in the workspace snapshot, live frames, action-id dedupe, control-character sanitization. Dock shows one read-only **Tests** tab with no dot, close button, ownership, evidence, Take/Return/Interrupt/Stop, resize, or Ctrl+C interrupt. Auto-open skips it. |
| Tests content | HTTP entries: method/URL, status, duration, size, compact certificate line, allowlisted headers, body preview. Browser entries: operation/URL, status, duration, request count, title, error. 100,000-character retention with the existing truncation note. |
| TLS metadata | Gateway stamps bounded upstream leaf metadata (fingerprint, subject, issuer, SANs, validity, version, cipher, chain length, validation) into `X-Dylen-Target-TLS`; target-supplied values are removed; plain HTTP never carries it; the pinned path labels `operator_pinned`. Worker strips `X-Dylen-*` headers, decodes metadata, and `ManagedHttpResult.target_tls` carries it to dispatch. Evidence meta stores it; Activity prints a `tls:` block above the response headers. |
| Header casing | `content-type` and `location` lookups are now case-insensitive, so redirects and text-body previews do not depend on wire casing. |
| Builds | Worker `dylen-rift:latest` `sha256:802d610d…`, gateway `dylen-rift-gateway:latest` `sha256:ae96d2dd…`; app installed at `/Users/nd/Applications/Dylen Rift.app`. New shell and gateway containers are up; startup log reports `runtime=ready` with no manifest rejection. |
| Checks | Gateway module imports against the rebuilt image; a generated certificate round-tripped through `_certificate_metadata` and `_stamp_target_tls` (608-byte header, fingerprint match, spoofed header replaced). Formatting helpers produced the expected HTTP/browser entries. |
| Not verified | No managed HTTP action has run since the change, so the live Tests entry and Activity certificate block are unconfirmed. Browser per-subresource certificates remain out of scope. `openssl s_client` in the shell remains unsupported. |

