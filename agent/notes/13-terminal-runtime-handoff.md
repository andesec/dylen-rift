# Sol terminal/runtime handoff

## Current handoff — 2026-11-15

**Status: BLOCKED_AT_GATE. The feature is not finished or usable for normal target execution.** This section is authoritative; the 2026-11-14 checkpoint below is historical. Do not assume its missing-feature list still describes the source, or that newly added code has passed integration.

### C3 browser checkpoint — 2026-11-15, 09:53 PKT: sandbox startup blocked

The user explicitly authorized one bounded controlled-browser scenario, disposable local Chromium/HTTPS/database resources, affected reruns and necessary image rebuilds. Work stopped at a reproduced browser startup blocker. The completed Stop/cleanup implementation and its `runtime/verification.partial.json` were preserved; C3 writes a separate `runtime/browser-verification.partial.json`.

Observed blocker: real `/usr/bin/chromium` launched as UID 10001 with `chromium_sandbox=True` exits before ready because it cannot initialize a sandbox. A fixed diagnostic container under the same worker security options reports user-namespace creation denied (`unshare(CLONE_NEWUSER)=-1`, errno=1), seccomp filtering active, and `/usr/lib/chromium/chrome-sandbox` absent. This establishes lack of a usable sandbox under the shipped policy; it does not isolate whether the namespace denial comes solely from Docker's seccomp filter or an additional VM/kernel restriction. Native Chromium diagnostics are retained in `/private/tmp/dylen-c3-browser.log` for this local run. No `--no-sandbox`, seccomp-unconfined, SYS_ADMIN, privileged mode, host browser or certificate-validation bypass was introduced.

Exact boundary: `BrowserWorker.run()` → `manager.chromium.launch(...)` fails; consequently `_request_browser()` gets EOF instead of a ready frame and currently surfaces JSONDecodeError internally. This secondary protocol error does not establish a scope/trust/pacing failure: no page was loaded and those assertions were not reached. The existing worker's StreamReader also emits a construction-outside-running-loop warning; it is recorded, not fixed in this blocked pass.

### C3 browser unblocked — 2026-11-15 (isolated verification, same authorizations)

**`controlled_browser=passed`.** Root causes found and corrected in order: (1) the daemon's default seccomp profile blocks `unshare` — added browser-only `runtime/seccomp-browser.json` (current moby default plus Playwright's clone/setns/unshare entry), wired via `--security-opt seccomp=` plus `--shm-size=256m` for browser workers only; (2) the zygote's fdinfo chroot needs capped `chroot` — added browser-only `CAP_SYS_CHROOT` (supervisor bounding set only; tool keeps zero caps); (3) `BrowserWorker` built its `StreamReader` outside the loop — deferred to `run()`; (4) `http_connect` never reloaded config, so a pre-registration CONNECT raced the token — reloads on every CONNECT like `request()`; (5) `certutil -A` imported only the first cert of the OpenSSL bundle into NSS — the gateway CA now ships in its own world-readable file; (6) the module-level sync `http_connect` shadowed the async method without awaiting it, so CONNECTs tunneled unauthenticated — one async delegating `http_connect`, and `request()` ignores CONNECT flows so each tunnel is decided exactly once.

Final run: `controlled_browser=passed`, `cleanup=passed`, all 7 substeps, 560ms asset gap at the configured 2/s, 24KB PNG screenshot, no leaked containers. Report remains `runtime/browser-verification.partial.json` (other A1–A17 scenarios unimplemented by design of this pass). No `--no-sandbox`, unconfined seccomp, privileged mode, host browser or trust bypass was introduced; terminal workers stay on the daemon default profile.

### Redundancy cleanup — 2026-11-15 (parallel auditor + implementation)

The background read-only audit (session `ses_e224d9192ffeY0DBQF9ScYQShJ`, completed) confirmed three redundancy clusters; the first is now removed, the others were dispositioned rather than cut:

1. **Dead host-Playwright stack deleted from `app/tools/dispatch.py` (~750 lines).** Verified repo-wide that every removed symbol had callers only in the unreachable region: `_browser_page`, gate-wait helpers, `_close_browser_page`, `_wait_for_browser_operation`, `_record_interrupted_browser_action`, the post-`return _managed_browser` tail of `_browser`, `_browser_snapshot`, `_publish_application_surface`, `_record_browser_response`, `_route_browser_request`, `_route_browser_websocket`, `_approve_browser_request`, `_authorize_browser_websocket`, `_authorize_browser_request`, plus 11 host-browser fields. Live path (`dispatch → _browser → _managed_browser → execution.request_browser`) untouched. Post-delete: syntax compiles, zero dangling references, and both isolated scenarios re-passed on the rebuilt image (`production_worker=passed`, `controlled_browser=passed`, cleanups pass, no leaked containers).
2. **Dual pacing/budget: verified single-enforcement, not cut.** Remaining `_wait_for_discovery_slot` serves only the direct bounded-`dig` DNS path (non-gateway traffic that would otherwise be unpaced); `_http_semaphore` is the retained in-flight bound the plan requires; `_count_managed_request`/`_auto_discovery_count` feed pre-check UX until C10 unifies display on lease data. Cutting any of these now would regress enforcement, not redundancy.
3. **Scope helpers: dead `_origin` removed; matchers deliberately kept split.** `scope.py:_host_of` strips ports/CIDR suffixes before hard-deny matching while `scope_rules.host_of` does not — unifying them would miss hard-deny rules on targets with ports (unsafe direction). The divergence is now documented at the function; new code should use `scope_rules`.

Changes limited to C3:
- `app/runtime/execution.py`: extract the unchanged admitted browser lifecycle into private `_request_browser()`. Public `request_browser()` still requires normal verified readiness, then invokes the same body. The fixture invokes only the private production body against its fixed disposable policy/resources; no readiness override, production test flag or verification approval was added. Browser launch/control and all scope, TLS, ownership, accounting and revocation logic remain intact.
- `tests/fixtures/runtime_acceptance.py`: add fixed `--scenario controlled_browser` selection (default remains production_worker), preserve partial facts on scenario failure, stage the real scoped gateway/browser startup, and record the sandbox diagnostic plus explicit pending substeps. Startup alone cannot pass C3: the fixture deliberately refuses promotion until the remaining assertions are implemented and observed. The post-startup asset/revocation/persistence portion remains incomplete because the required startup gate failed.
- Rebuilt the existing production worker image only. No gateway changes, dispatcher/UI changes, raw-scan/DNS/WebSocket work or changes to Stop/cleanup.

Final invocation: `uv run python tests/fixtures/runtime_acceptance.py --scenario controlled_browser --output runtime/browser-verification.json`. Latest report completed `2026-11-15T04:53:46.136094+00:00` (09:53 PKT), `controlled_browser=failed`, current stage `chromium_startup`, `cleanup=passed`, `passed_checks=[]`, source/image identities unchanged. Harness exit=2, no full report published. Successful substeps: isolated target/database setup, migration through 0007, scoped gateway/pin policy setup, browser worker setup through Chromium launch, and removal of owned browser/gateway/fixture resources. Certificate trust is configured but not proven by a successful TLS page load. The partial report does not claim asset requests, request correlation/pacing, out-of-scope rejection, background revocation or persisted screenshot/text/network proof.

Required next action: review and supply a **browser-only sandbox-capable container policy**, enabling the required unprivileged user-namespace operations while retaining the other syscall restrictions, UID separation, network-none, resource limits and Chromium sandbox. Playwright documents a default-Docker-based profile with additional clone/setns/unshare permissions: https://playwright.dev/docs/docker#crawling-and-scraping. Confirm VM/kernel support under that reviewed policy; do not simply install a setuid helper and remove no-new-privileges. This is the specific security-policy boundary requiring a follow-up decision/review; no broader implementation was attempted. Normal target execution stays disabled.

### Stop/cleanup milestone completed — 2026-11-15, 09:34 PKT

**The assigned production-worker and fixture-cleanup milestone passes.** This update supersedes the failing Stop descriptions below, but does not close the full C2/A7 row or activate normal execution.

Root cause was reproduced: a signal-0 permission probe under the container's root identity failed against the UID-10001 tool process group. Effective capability mask `0xc1` lacked CAP_KILL; the supervisor could not signal the tool and continued waiting. Repeated cleanup also reproduced an already-removed authority directory failure.

Changes:
- `app/runtime/execution.py`: add CAP_KILL for the trusted supervisor; test programs still drop UID/GID and retain zero effective/permitted/ambient capabilities (fixture-confirmed). Stop revokes authority first, bounds control send/graceful completion to two seconds and escalates to exact-container removal. Removal also covers descendants that leave the PTY group.
- `app/runtime/worker.py`: serialize group termination, retain two-second TERM grace, then KILL with bounded reaping, including group remnants after parent exit. Acceptance timeouts were not increased.
- `app/runtime/execution.py`: coalesce cleanup callers onto one shielded task. Already-absent authority directories are harmless. Genuine cleanup failures set state=error, emit a generic error, log and propagate; completion notification is always set in finally. Check that the removed container is actually absent.
- `tests/fixtures/runtime_acceptance.py`: assert supervisor signal permission and zero tool capabilities; join two repeated concurrent cleanup calls and check the canceled outcome is preserved.

Final verification: rebuilt the production worker image only (`docker build --target production -t dylen-pt:latest .`), then ran the authorized `uv run python tests/fixtures/runtime_acceptance.py --output runtime/verification.json`. Report completed `2026-11-15T04:34:44.412332+00:00` (09:34 PKT): `production_worker=passed`, `cleanup=passed`, source/image identities unchanged. Worker image `sha256:f4a02ef465d0353288d9e80a1963180a24bfc44c70aa304c85190ef0260d40a2`; source manifest `0953d9188aedd747e4c7ea89277adadf39faf0d58e441e9a934810a5923d3790`.

Successful substeps: temporary migration through 0007; real worker startup/live PTY; stale input rejected/current input accepted; dummy-secret redaction; direct-socket blocking; two correlated HTTPS receipts spaced 514,082,233 ns apart; reviewed file export; successful/canceled persisted evidence; descendant/container removal; repeated cleanup; valid audit chain; sealed leases with exactly two settled sends. No cleanup escalation/failure occurred in the final run.

The harness exits 2 because unrelated scenarios remain missing and writes only `runtime/verification.partial.json`, with `passed_checks=[]`. Normal execution remains disabled; no acceptance results were fabricated. Cleanup-error notification and forced fallback were inspected, not fault-injected; this scenario does not prove TERM-resistant/escaped descendant behavior. Native approval, browser, WebSocket, DNS, other failure matrices and UI work remain unverified/outside this task. OrbStack was initially stopped and was started for the authorized disposable harness. No real engagements, external targets, credentials, models or browser launches were used. Only the two runtime files, the existing acceptance fixture, this note and the partial report changed in this task.

### Confirmed decisions

- The user explicitly approved conservative first-version pacing on 2026-11-15: one upstream exchange at a time, followed by the configured interval. This replaces the earlier request-start/concurrency contract. Slow responses slow the whole engagement; the configured rate is a ceiling, not a throughput promise.
- Docker-only execution, xterm.js, separate operator/agent input ownership, engagement-wide accounting, and no host fallback remain agreed.
- The user asked to prioritize implementation and limit testing. A final batch was authorized: worker/gateway image builds, the existing isolated gateway test, and desktop TypeScript/build/mirror emission. No real target, engagement, credential, model call or browser launch was authorized or performed.
- Completion pass: the additional production-runtime acceptance batch was explicitly answered **“Implement the harness but do not run it.”** No acceptance run, container creation, migration, Chromium launch, build, typecheck or automated check was performed in this pass. Earlier permissions remain valid for their original commands; they do not authorize this new harness.
- Subsequent instruction **“ok run and check now”**, followed by **“continue”**, authorizes the isolated harness and affected failure reruns. The earlier no-run stopping boundary below is superseded. Current results are recorded here and in `runtime/verification.partial.json`; normal execution has not been enabled.

### Implementation added or corrected in this continuation

These are source changes, not claims of passing runtime acceptance:

| Area | Actual implementation / location |
|---|---|
| Gateway gate | Removed fixture-only scope bypass and insecure upstream verification. Fixture now bootstraps the production GatewayService with real source/policy checks and scoped CA trust. Fixed its invalid short capabilities and added a whole-run timeout. |
| Gateway controls | Recheck authority after queue waits; check actual URL rather than Host-derived pretty_url; reject resolved excluded IPs; stop generic TCP/UDP and uncounted WebSocket upgrades; fail requests closed on journal errors; kill active flows when clients disconnect. |
| TLS | Disabled pre-authorization upstream certificate sniffing; fixed no-SNI IP certificate selection; added explicitly scoped, expiring certificate-pin policy and a pin-before-HTTP transport in app/runtime/tls.py. Pin transport and original certificate metadata are unverified. |
| Accounting / scheduling | DNS attempts consume the shared budget and acquire separate slots for resolver retries; canceled scheduler futures are resolved; orphaned granted leases are released. Budget refunds now require a post-shutdown acknowledgement, not a live accounting snapshot. |
| Worker setup / termination | Added trusted setup CHOWN capability while tool processes still drop privileges; made staged files readable; publish only public CA material to tool-readable storage; include curl trust. Kill process-group remnants when the parent exits. These paths need a real production-worker check. |
| Controlled browser | New app/runtime/browser.py actor, request_browser in execution.py, and _managed_browser in dispatch.py. Identity-specific persistent network-none container, in-container Playwright, per-request review, bounded framed results, screenshot capture, native trust-store setup, and lease revocation between actions. No browser has been launched to validate this code. |
| Managed TCP | probe_tcp plus the private gateway operations socket and TcpConnectAction dispatch. Scoped, scheduled, payload-free per-port results and evidence. No actual probe smoke check has run. |
| Worker file output | ShellAction/RunScriptAction.output_files, framed post-exit exports, safe regular-file reads, size/hash checks, workspace quota and intervening-edit detection. Dispatcher forwards reviewed output names. Export implementation is unverified. |
| Script client | app/runtime/script_client.py, exported as dylen_net in the worker image. Uses the managed proxy/trust configuration, bounded capture and explicit ManagedRequestError. |
| Agent interaction | drive_terminal_job is connected to research and testing. Bounded terminal-only continuations, event/idle-based waits, operator ownership, corrected read cursors and post-approval state checks. No model calls were made to test it. |
| Local targets | DiscoveryPolicy.local_target_bindings plus reviewed proposal support and gateway logical-origin → explicit endpoint mapping. Generic Docker/host aliases are not allowed. Automatic bundled Juice Shop network/mapping setup is still absent. |
| Desktop | Renderer typecheck issues corrected; node target ES2020; headless package's broken module entry handled via its supported CommonJS entry; reconnect marks missing screen history unavailable; dock displays plain-text fallback. Existing Terra composition is preserved. |
| Readiness | readiness validates runtime/verification.json against current implementation hash, image IDs and A1–A17. No such acceptance report has been generated. start_job/probe_tcp/request_browser reject verification_pending instead of running through it. This currently blocks all normal managed target execution. |

### Checks actually performed

- The existing gateway fixture initially failed because Docker was stopped, then exposed invalid fixture capabilities and a scoped-certificate failure. Those defects were corrected.
- `uv run pytest tests/test_runtime_isolation.py -q` passed on intermediate revisions (`1 passed in 28.99s`, `28.87s`, and `28.74s`). The fixture uses the gateway image for its probe worker; this does **not** verify the real production PTY worker, browser, exports, DB migration, certificate-pin transport, or all acceptance scenarios.
- `./node_modules/.bin/tsc --noEmit` in desktop passed after binding/asset declaration fixes.
- `npm run build:electron` passed after correcting the Node target and headless dependency resolution. Renderer, main and preload bundles were built; existing large-chunk warnings remain.
- `make runtime-build` completed for worker and gateway images at an intermediate snapshot.
- `uv run python -m compileall -q app` passed at an intermediate snapshot. This is syntax compilation only, not an import, behavior, migration or security check.
- **Source changed after those results.** The newest browser, mapping/pin, readiness and helper changes are not covered by a fresh final image/build/gateway result. In particular terminalState.ts now sets allowProposedApi=true, while its emitted terminalState.js still has false. Re-emit before claiming the desktop output matches source.
- No broader tests, lint, formatting, mypy, browser/visual checks, real session execution, DB migration, target traffic or model-provider calls were performed.

### Finite completion table — 2026-11-15 completion pass

This table replaces the broad remaining-work list. Existing completed implementations above remain completed unless a named failure contradicts them. “Unrun” means source exists but the specific evidence below has not been obtained. Arbitrary raw scanning remains excluded. The scheduler remains one upstream exchange followed by the configured interval.

| Row | Required behavior / current code location | Current finding | Exact completion evidence |
|---|---|---|---|
| C1 | Acceptance report production and validation: execution.py readiness/implementation_manifest; verification.py; tests/fixtures/runtime_acceptance.py | Producer/validator now exercised: actual failures produce only a partial report and exit 2. Remaining named acceptance scenarios are not implemented; this harness alone cannot produce a full A1–A17 report. Ordinary execution stays disabled. | Harness records observed results/failures and source/image/protocol/dependency identities; incomplete runs write only verification.partial.json and exit 2. All required executable scenarios must exist and pass before verification.json can be published; readiness rejects absent/stale/label-only/partial proof. |
| C2 | Approved command/script → real PTY worker → scoped HTTPS/pacer → live output/input/stop → persisted result: execution.py, worker.py, worker_entrypoint.py, dispatch.py terminal finalizer, desktop_bridge.py | **Passing 2026-11-15:** production-worker milestone (real completion, live output/input revision, redaction, two HTTPS receipts, reviewed export, persisted successful/canceled evidence, descendant/container removal, repeated cleanup, budget settlement); new `stop_race` scenario proves a queued request never sends after its job ends (capability revoked before the process tree is touched, 1 grant only, queued→canceled journaling, sealed single-send settlement); new `rate_change_requeued` proves a queued request is re-paced when policy changes (60.09s gap under the new 1/min pair, same gateway, no revoke, 2 sealed). Remaining: model-driven agent continuations need a live model call, which verification forbids; completion finalization without an extra model call is proven via persisted evidence. | Current partial report proves the production-worker scenario plus stop-race (queued-never-sent, capability revoked first) and rate-change re-pacing; model-driven agent continuations remain unverifiable without a live model call. |
| C3 | Controlled browser: browser.py, execution.py request_browser, dispatch.py _managed_browser | **Passed 2026-11-15:** sandbox blocker resolved with a browser-only seccomp profile (unshare/setns/clone allowed for the Chromium sandbox; browser-only SYS_CHROOT + 256MiB shm); fixed `http_connect` config-reload race, NSS trust-bundle import (gateway CA now shipped separately), browser `StreamReader` loop binding, and an unauthenticated-tunnel bug (module-level `http_connect` shadowed the async method without awaiting it). `managed_browser` scenario passes all 7 substeps (sandboxed launch, TLS trust, paced assets, out-of-scope rejection, revocation quiet, bounded screenshot) with sealed budget settlement. | Real worker lifecycle, scoped HTTPS through the shared pacer, live output/input/stop and persisted result/evidence. |
| C4 | Managed TCP: execution.py probe_tcp, gateway.py private operations, dispatch.py _tcp_connect | **Passed 2026-11-15:** new `managed_tcp_probes` scenario exercises the private production body (`_probe_tcp`) with disposable resources only. Open/refused/timeout ports returned correlated request IDs; paced gaps held; infrastructure (link-local) and out-of-scope (TEST-NET-3) probes returned blocked with zero target receipts; one 8-credit block sealed with exactly 3 consumed. Public `probe_tcp` keeps its readiness gate; fixture uses the private body like C2/C3. | Disposable allowed/refused/timeout ports return correlated, paced, scoped results; infrastructure/out-of-scope ports create no target receipt. |
| C5 | Safe staged workspace/export: worker.py _export_files, execution.py _stage_workspace/_read_job, workspace.py | **Passed 2026-11-15:** new `unsafe_export_matrix` scenario proves symlink/hardlink/FIFO/traversal/per-file-cap rejection with no export frames and no host writes, torn-write exports pinned to quiesced sanitized bytes with secret redaction, plus host workspace-quota and intervening-edit rejection via direct `save_worker_output` checks. | Reviewed regular output imports with matching hash; symlink/hardlink/FIFO/traversal/raced edits and quota overflow reject without host reads, hangs or unsafe overwrite. |
| C6 | Required WebSocket and DNS mediation: gateway.py, dns.py, worker_bridge.py, browser.py | **Mostly implemented + verified 2026-11-15:** gateway paces/counts each outgoing WebSocket application message through the shared scheduler with budget accounting and per-message journaling (new `managed_websocket` scenario: redirect + upgrade counted, two paced messages correlated, out-of-scope blocked with zero target traffic, 4 leases sealed); new `dns_mediation` scenario proves fresh/cached/coalesced A/AAAA/HTTPS(+hints) questions share accounting and spacing with zero uncounted sends. Found and closed a real enforcement gap: mitmproxy resolved upstream hostnames itself (bypassing the pinned address), now every upstream connection is pinned to an authorized resolved IP via a new `server_connect` hook with fail-closed unbound handling. Remaining: worker loopback DNS relay, browser-side WebSocket authorize path (browser currently closes WS with explicit blocked coverage), ping/pong/close frame caps (no mitmproxy hook exists; documented limitation). | Isolated WebSocket messages/redirect handshakes and fresh/cached/coalesced A/AAAA/HTTPS queries share accounting and spacing; direct alternate DNS/UDP/QUIC remain blocked; no Docker resolver use. |
| C7 | Exact local-target mapping and scoped self-signed trust: policy.py bindings/pins, execution.py _gateway_config/_update_gateway, gateway.py, tls.py, gateway_service.py, native policy decisions | **Passed 2026-11-15:** `local_target_trust` passes 6/6 substeps on the rebuilt tree — local binding exact (Host preserved, bound IP, no DNS), infrastructure binding rejected at policy load, unbound origin blocked with zero target traffic, pin-mismatch denied fail-closed as 599 `tls_pin_changed` with zero application bytes and journaled evidence matching the observed chain, budget sealed with exact settlement. Two real defects found and fixed along the way: (1) CA rotation on scope change per §3.4 (regenerate scoped CA, restart only the mitmproxy child with the new config pre-written, new CA in `config_updated`, in-flight TLS drops fail-closed); (2) the `response` hook stripped the gateway's own deny attribution — denied flows now keep their 599 reason header. Clean log, cleanup passed. | Exact approved local origin/port works; fake control/metadata destinations stay denied; native-reviewed fingerprint/expiry works, changed fingerprint stops before application bytes and original chain is retained. | | Exact approved local origin/port works; fake control/metadata destinations stay denied; native-reviewed fingerprint/expiry works, changed fingerprint stops before application bytes and original chain is retained. |
| C8 | Evidence, budgets, exceptions and failure classification: repositories.py budget leases, migration 0007, gateway journal, dispatch.py, rate_exceptions.py | **Passed 2026-11-15:** new `budget_settlement_matrix` scenario proves 8/8 on disposable Postgres — exact settlement seals with matching counts, duplicates are idempotent, conflicting/overspend/negative settlements and invalid grants raise, the crash path (`_settle_gateway_leases` with no accounting) consumes credits as uncertain with zero refund, exhaustion returns None, and the consumed invariant holds (10/10, no overspend). Stop-race and rate-change runs independently confirm sealed single/double-send settlement. | Temporary Postgres migration and real job persist evidence; queue/proxy/partial failures cannot become clean; receipts reconcile with durable confirmed/reserved/uncertain counts, duplicate settlement and interrupted leases never overspend/refund unsafe credit; grants remain exact-job/native-bound. |
| C9 | Reconnect/restart/redaction/ownership: terminalState.ts, execution.py, redaction.py, native challenge handlers | **Code complete 2026-11-15, checks unrun:** `desktop_bridge` now appends read-only restored snapshots from persisted terminal evidence (bounded blob read, action-status state mapping, 32-cap) so an engine restart restores completed history instead of an empty dock; live jobs take precedence by job ID. Orphan-container reconciliation on restart already exists via generation-scoped cleanup on lock acquire. Renderer already treats final states read-only with plain-text fallback. Lifecycle/replay checks unrun. | Reload does not rerun or replay input; interrupted engine history restores sanitized output; secret split/escape output is absent from model/renderer/artifacts; one-use approval and ownership revision reject stale input. |
| C10 | Renderer-facing contract: types.ts, hooks/useTerminalWorkspace.ts, desktop_bridge.py snapshots | **Backend code complete 2026-11-15, UI presentation remains Terra's:** `TerminalJob.snapshot()` now includes a truncated `command` label; `desktop_bridge` workspace snapshot now includes best-effort `queue` (gateway `queue_status`, defaults 0/0) and `pending_exception` (first live capability exception with destinations/protocols/ports/expiry/waived controls); `types.ts` adds `command`, `TerminalQueueView`, `TerminalPendingExceptionView`; hook parses them with strict bounds and backward-compatible defaults. DNS/setup split counters still ride on the existing budget `sent/confirmed/reserved/uncertain` fields. Remaining UI-only work (Terra): render queue, pending-exception three-choice panel, and command labels without duplicating the reducer or subscribing twice. | Typed backend→hook snapshots supply actual display-ready values and exact review payloads; typecheck passes; remaining presentation-only bindings enumerated in note 14 without duplicate reducer/subscription. |
| C11 | Source/generated consistency and operator documentation: desktop main/preload TS+JS/d.ts, HOWTO.md, README.md, canonical plan/guardrails | **Nearly complete 2026-11-15:** HOWTO gains a live-terminal + rate section (dock behavior, queue/budget display, verification flag, exceptions, inspection trust); `npm run build:electron` passes on the latest tree and re-emitted mirrors (tsc incremental; `tsc --noEmit` clean); plan outcomes + both handoffs current. Remaining: final diff review for unintended changes; full A1–A17 still unrun. | Approved desktop build regenerates mirrors from final source; final diff review finds no unintended changes; current docs state conservative pacing, setup, supported protocols, report command and actual limitations. |

Rows closed: 0/11 in this completion pass. Previously passing intermediate gateway/build checks remain recorded above, not invalidated or promoted to production-path acceptance.

### Authorized production-check progress — 2026-11-15

Current images were rebuilt and the isolated production scenario was run. Actual defects found and corrected: eager agent/tool package imports caused a circular import; host ScopeGate used a different IP/URL matcher from the gateway; Docker archive copies could not transfer the scoped CA/live tmpfs workspace; workspace ownership prevented setup/chdir; a blocking stdin thread kept failed workers alive; pinned response header tuples used strings where mitmproxy requires bytes. Each change follows a concrete failed run. The fixture's container path and target-startup diagnostic capture were also corrected.

Temporary Postgres successfully migrated through **0007**. After the pinned-response header fix, the latest run passed its first worker's completion, live output, dummy-secret redaction, stale-input rejection/current-revision input, two correlated HTTPS receipts at least 500ms apart, normal export and production persisted-evidence assertions. It then failed waiting 15s for the second worker to stop with a child process. Controller cleanup also failed on a missing auth directory; fixture fallback cleanup ran and the report correctly records cleanup failure. Budget reconciliation/settlement and canceled evidence assertions after that boundary were not reached. These are partial observations, not a full C2/A7 pass. No browser/model/real-target call was made.

Latest result: `runtime/verification.partial.json`, completed 15 November 2026 at 09:34 PKT (04:34 UTC), `production_worker=passed`, `cleanup=passed`, `passed_checks=[]`; source/image identities unchanged during the run. No full verification report was published. The narrow Stop/cleanup task is complete; the preceding failure narrative is historical.

### Previous stopping boundary — superseded by explicit run authorization

The next dependency is the **unrun `LocalAcceptance.production_worker()` scenario in `tests/fixtures/runtime_acceptance.py`**, not another gateway-only run. The user permitted writing this harness and explicitly declined running it. Stop here before dependent browser/protocol/UI work. The one authorization needed to resume this ordered completion pass is permission to run that isolated production-worker harness and affected failure reruns; do not ask again for the already-approved image/build/gateway commands.

Intended command, **not executed**:

```sh
uv run python tests/fixtures/runtime_acceptance.py --output runtime/verification.json
```

The driver accepts no target/database/command inputs. It requires a local Unix-socket Docker engine, checks the production worker's shipped Python sources against the checkout, uses immutable inspected image IDs, creates a uniquely labeled internal HTTPS target network and a separate temporary Postgres with an ephemeral loopback port, and uses a temporary HOME for engagement/session/files. The fixture invokes the production private `_activate_job` body shared by `start_job`, with real gateway scope/authentication/TLS/budget/ownership and production finalization; it does **not** override readiness or claim native/public admission was tested. There is no production test-mode flag or public unverified start path. It disconnects the fixture gateway's normal egress before releasing the fixed script's input and cleans only its own generation/resources. No automatic global stale cleanup is invoked.

The current scenario intentionally cannot satisfy all A1–A17. `app/runtime/verification.py` lists the other required scenario names and refuses absent observations; these are missing check implementations, not passing labels. The current driver would write a partial report even if its worker scenario passed. No `verification.json` or partial report was created during this pass.

Files changed in this pass: this note; `agent/notes/09-session-resume.md`; `app/runtime/execution.py`; new `app/runtime/verification.py`; new `tests/fixtures/runtime_acceptance.py`; `app/storage/repositories.py` (`mark_running` only); `app/tools/dispatch.py` (the two running calls and terminal finalization timestamp). Terra's presentation, dependency versions and generated mirrors were not changed. Source inspection/manual cross-file review only; the new code has no claimed runtime/syntax/build result.

Planning/history/read-only files remain available. Normal managed target execution remains unusable until matching complete acceptance exists. No additional transport was enabled in this pass.

### Resume boundaries

- Preserve all existing dirty changes, including Terra's. No agents were spawned or contacted.
- Current source additions include app/runtime/browser.py and script_client.py, app/exceptions.py changes, policy mapping/pin types, dispatcher/runtime/controller integration, and desktop build fixes. Build fixes also touched desktop/tsconfig.node.json, the Vite asset declaration, and unused bindings in BrowserScreenView/ChatView; they did not redesign those views.
- The browser and export implementations need review before anyone marks them complete. The supported first-version scheduler is explicitly conservative; do not silently replace it with an early-permit queue that can burst.
- The current main/preload/hook exports and action names documented below remain the integration entry points. New output_files fields are part of the reviewed action digest. TLS pins/local mappings must go through the existing native-reviewed policy flow.
- Do not use this handoff's intermediate passing checks as permission to enable unverified transports or fabricate A1–A17 completion.

---

## Historical checkpoint — 2026-11-14 (superseded by the current section)

Date: 2026-11-14  
Status: **BLOCKED_AT_GATE**

This checkout is not `READY_FOR_UI` and does not prove enforced pacing for the current code. An earlier disposable Item 1 fixture revision passed with `uv run pytest tests/test_runtime_isolation.py -q` (`1 passed in 18.74s`). After that result, the production and fixture paths changed materially: trusted bridge capability injection, explicit paced DNS, scoped TLS authority, durable budget leases, persistent gateway management and production worker orchestration were added. No permission was obtained to rebuild or rerun the changed path before this checkpoint. The earlier result is historical evidence, not a current gate result.

Concurrent Terra renderer work is already present in this checkout with [14-terminal-ui-handoff.md](14-terminal-ui-handoff.md). It was not dispatched or verified by this Sol work. Preserve it as uncommitted user/concurrent work.

## Completed in code

- Exact `{count, per}` rates with rational, upward-rounded nanosecond spacing and bounds of 1/minute through 100/second.
- Fair per-job scheduler, bounded queues, conservative one-upstream-exchange lease, client queue cancellation and active-disconnect release.
- Pinned mitmproxy 12.3.1 gateway image, shared rule/source hash handshake, status 599 gateway failures and request journal.
- Network-none command/script/HTTP workers; CPU, memory, PID, swap and tmpfs bounds; no writable host workspace mount.
- Persistent `docker exec -i` gateway management process. Bootstrap/control secrets travel on framed stdin, not argv or renderer IPC.
- Root-only, non-dumpable local bridge with protected-header replacement. The tested command runs as UID/GID 10001 and cannot read bridge/capability files or supervisor memory.
- Explicit A/AAAA DNS to configured resolver IPs, using the shared scheduler, TTL cache and in-flight coalescing. Docker DNS is not intentionally used by gateway resolution.
- Preliminary name scope followed by gateway infrastructure/scope/resolved-IP checks and IP pinning before upstream connection.
- Ephemeral root plus path-length-zero signing intermediate with critical scope-derived DNS/IP name constraints. The root private key is never written; signing material remains in gateway tmpfs.
- Gateway-side request budget plus Postgres block leases, migration `0007`, normal settlement and conservative uncertain settlement.
- Native, digest-bound decisions for desktop actions, policy writes, terminal input, rate changes and one-run rate/count exceptions. Public preload cannot return a trusted decision.
- PTY jobs, ownership revisions, Take/Return/Interrupt/Stop, absolute output cursors, bounded capture, one background evidence finalizer and typed final states.
- Registered-secret streaming redaction across chunks/ANSI decorations, 100 ms masked holdback and filtering of privileged clipboard/notification/file/window terminal escapes.
- Descriptor-relative `O_NOFOLLOW|O_NONBLOCK` regular-file reads and safe-copy staging into a 128 MiB worker tmpfs.
- Electron sandbox/context isolation, IPC sender/origin/type/size checks, navigation blocking, dynamic production/development Content Security Policy, power suspend revocation and headless xterm replay state.
- One renderer controller and readonly view model; exact xterm dependencies are installed and pinned.
- Host HTTP transport was replaced for explicit `HttpAction`. Host browser execution is blocked before launch; no silent fallback remains for that action path.

## Incomplete or blocked paths

1. **Current Item 1 proof is missing.** Rebuild both runtime images and rerun the changed disposable fixture before this can become `READY_FOR_UI`.
2. **Controlled browser is not implemented.** `BrowserAction` records a typed blocked outcome and launches no host browser. The legacy code remains unreachable below that return and should be removed only after the controlled browser replacement exists.
3. **Managed TCP-connect checks are not implemented.** `TcpConnectAction` remains fail-closed. Raw scanners and proxy-incompatible tools have no supported transport.
4. **Worker export is not implemented.** Host-to-worker staging is safe and bounded; worker-produced files are deleted with the tmpfs rather than exported. The approved, quiesced, quota-checked export flow is still required.
5. **Local-lab binding is not implemented.** A dedicated gateway network exists, but there is no explicit Juice Shop/host logical-to-physical mapping.
6. **Self-signed target fingerprint trust is not implemented.** Upstream validation remains enabled and such targets fail closed.
7. **DNS HTTPS/type-65 questions, WebSocket application-message counting and a faithful browser active-time watchdog are not implemented.**
8. **Gateway response enforcement is incomplete for arbitrary shell tools.** The explicit HTTP helper bounds streamed response capture; proxy-aware shell tools rely on mitmproxy streaming and do not yet have the complete per-flow/aggregate response-abort accounting in the specification.
9. **Connection/TLS setup pacing and resolved-IP pinning need runtime proof against pinned mitmproxy.** They are implemented at the request hook but unverified after the production rewrite.
10. **Compose-contained `app` cannot own host Docker.** The native desktop/CLI controller is the supported owner in this checkpoint; Compose target actions fail closed.
11. **Engine-restart completed-screen restoration and approved output checkpoint persistence are incomplete.** Renderer reload within one Electron main process is supported.
12. **Generated desktop mirrors are stale.** `desktop/src/main/index.ts`, `pythonBridge.ts` and `preload/index.ts` are authoritative. Their checked-in `.js`/`.d.ts` mirrors were not regenerated after the latest edits because no build/typecheck permission was granted.
13. **Documentation is incomplete.** `HOWTO.md` and `README.md` still need final runtime-image, resolver, OrbStack, TLS, local-target, terminal and exception guidance.

No approved deviation converts these missing paths into supported behavior. They are blocked or absent and must not be advertised.

## Renderer contract

Authoritative files:

- `desktop/src/renderer/src/types.ts`
- `desktop/src/renderer/src/hooks/useTerminalWorkspace.ts`
- `desktop/src/preload/index.ts`
- `desktop/src/main/index.ts`
- `desktop/src/main/pythonBridge.ts`
- `desktop/src/main/terminalState.ts`
- `app/ui/desktop_bridge.py`

Hook export:

```ts
export function useTerminalWorkspace(): TerminalWorkspaceController
```

`TerminalWorkspaceController` contains:

```ts
{
  readonly view: TerminalWorkspaceView;
  readonly actions: TerminalWorkspaceActions;
  handleEngineEvent(event: EngineEvent): void;
}
```

`App.tsx` owns the only hook instance. Its existing single `window.dylen.onEngineEvent` subscription calls `terminalWorkspace.handleEngineEvent(engineEvent)` before the existing app switch. Components must consume this controller; they must not call the hook again, subscribe to `window.dylen`, send raw engine messages or maintain another job reducer.

### Display model

`view` supplies backend/main-derived values:

- `protocolVersion`, `generation`, `suspended`, `waiting`, `error`
- `readiness`: `state`, `message`, `recoverable`, `verified`
- `rate`: exact string `count`, `per: second|minute`, display `label`
- `budget`: `state`, `limit`, `used`, `sent`, `confirmed`, `reserved`, `uncertain`, `remaining`, `label`
- `secretRefs`: reference names only; never values
- `jobs[]`: IDs, action ID, generation, final/live state, owner/revision, sequence, absolute cursor, full headless checkpoint or explicit fallback, exit/duration/truncation and evidence ID

The UI must render these values and must not calculate pacing, budgets, verification or ownership.

### Actions

- `submit(command, purpose, timeoutSeconds?)`
- `stageInput(jobId, {text, purpose})` or `stageInput(jobId, {secretRef, purpose})`
- `resize(jobId, rows, cols)`
- `takeControl(jobId)`, `returnToAgent(jobId)`, `interrupt(jobId)`, `stop(jobId)`
- `refresh()`
- `reviewRate(count, per)`
- `reviewException(request)`
- `subscribeOutput(jobId, callback)` and `subscribeSnapshot(jobId, callback)`, each returning an unsubscribe function

The controller adds a unique `command_id`, current generation, ownership revision and cursor. Input is staged only. Electron main shows the private native decision; the public API has no approval-result method.

### Engine messages

Renderer requests accepted by main are allowlisted. Terminal/rate request shapes are:

```text
terminal_submit: command_id, command, purpose, timeout_seconds
terminal_input_request: command_id, job_id, generation, owner_revision, cursor, purpose, exactly one of text|secret_ref
terminal_resize: command_id, job_id, generation, rows, cols
terminal_control: command_id, operation(snapshot|take_control|return_to_agent|interrupt|stop), job_id/generation when required
rate_policy_review: command_id, count, per
rate_exception_review: command_id, jobId, generation, actionId, destinations[], protocols[], ports[], timeoutSeconds, waiveRequestCount
```

Relevant events are:

```text
terminal_workspace: complete bounded snapshot and display-ready rate/budget/readiness
terminal_frame: job_id, generation, seq, absolute cursor, sanitized terminal text, plain-text fallback delta
terminal_started|terminal_state|terminal_ownership|terminal_finished|terminal_error|terminal_finalized
terminal_input_result|terminal_control_result|terminal_request_error
rate_policy_result|rate_exception_result
command_ack: command_id, applied|rejected, generic message
```

Unknown/stale generations, revisions, cursors and duplicate command IDs are rejected before PTY access.

### Snapshot/cursor semantics

- `seq` is monotonic per job and orders state/output events.
- `cursor` is an absolute lifetime character cursor, not an index into the retained tail.
- Backend text retention is bounded; `output_start_cursor` identifies its retained start internally.
- Electron main owns `@xterm/headless` state and the serialize addon. A serialized checkpoint is sent whole up to 4 MiB; it is never tail-sliced mid-escape.
- If a checkpoint exceeds the bound, `screenStateAvailable` is false and `plainTextFallback` is supplied. Completed jobs are read-only.
- Subscriptions must be installed in an effect and both unsubscribe callbacks plus the view xterm instance must be disposed on job change/unmount. Input is never replayed.

## Native bridge

Python emits `trusted_decision_request` with a 32-hex challenge ID, 64-hex digest, title/message/detail, 1–3 choices and a cancel key. `PythonBridge` intercepts it before renderer delivery and serializes native dialogs. Electron returns `trusted_decision_result` privately with the same challenge/digest. Python accepts it once only while that exact future is pending. Close, malformed data and dialog errors select the cancel key.

`window.dylen` exposes only:

- `sendToEngine(allowlistedMessage)`
- `onEngineEvent(callback)`
- `onMenuAction(callback)`
- `setThemeMode(boolean)`

It does not expose secrets, native decisions, Docker settings or an approval result channel.

## Current Terra composition

Concurrent UI files already mount the controller:

- `TerminalDock.tsx` subscribes/unsubscribes xterm snapshots/output, stages input, resizes, controls ownership and stops jobs.
- `RateLimitControl.tsx` renders the supplied exact pair and budget and requests rate review.
- `App.tsx` has one controller instance and passes it into `TerminalDock`.
- `AgentPanel.tsx` and `TitleBar.tsx` contain activity/header entry points.

Do not add another subscription or reducer. Current UI does not render the exception request flow, queue/DNS/setup counters or the new explicit screen-state fallback, and it still needs combined contract review.

## Dependencies

Installed exact terminal packages:

- `@xterm/xterm` 6.0.0
- `@xterm/headless` 6.0.0
- `@xterm/addon-fit` 0.11.0
- `@xterm/addon-serialize` 0.14.0

Gateway base: `ghcr.io/mitmproxy/mitmproxy:12.3.1` pinned to digest `sha256:2711066c855659b5af8b1dbb84494ed3eff69b42ece439c60b4fe09a2db829d4`.

`npm install` updated `desktop/package-lock.json`. It reported existing dependency issues (29 total: 1 low, 6 moderate, 20 high, 2 critical) and script-approval warnings. No audit fix or dependency rewrite was authorized.

## Checkout and changed-file context

Base observed at implementation start: branch `main`, HEAD `cfe1019`. No commit was created. Do not assume any commit contains this work.

Sol-owned/new capability paths include:

- `Dockerfile`, `Makefile`, `app/__main__.py`, `app/config.py`, `app/environment.py`, `app/startup.py`
- `app/runtime/` (protocol, gateway/service, DNS/TLS, bridge/entrypoint, execution, worker, watchdog, HTTP helper)
- `app/security/{policy,default_policy,scope,scope_rules,infrastructure,rate_limit,rate_exceptions,redaction}.py|yaml`
- `app/storage/models.py`, `app/storage/repositories.py`, `migrations/versions/0007_runtime_budget_leases.py`
- `app/tools/{dispatch,workspace}.py`, `app/agent/{schemas,executor}.py`, `app/prompts/executor.md`, `app/flow.py`, `app/ui/desktop_bridge.py`
- Electron main/preload/controller/types and dependency manifests
- `runtime/gateway-requirements.*`, `tests/test_runtime_isolation.py`, `tests/fixtures/*`
- this note, the canonical plan outcome and `agent/plan.md`

Pre-existing/unrelated dirty files were preserved. Terra-owned concurrent paths are listed in note 14. `App.tsx` is shared integration territory and contains both controller plumbing and Terra composition.

## Checks and acceptance remaining

Run:

- Historical only: `uv run pytest tests/test_runtime_isolation.py -q` → `1 passed in 18.74s` before later runtime changes.

Not run after the current changes:

- runtime image builds or source-hash handshake
- changed Item 1 fixture
- migration execution
- Python tests, lint, formatting or mypy
- TypeScript typecheck, Vite/Electron build or generated JS/declaration emission
- browser/visual/accessibility checks
- A1–A17 acceptance matrix
- live target, real engagement, credential or model calls

The next authorized verification batch should be the smallest current gate: build the two disposable runtime images, run only the isolated gateway fixture with its local target/resolver/temp directories, then inspect target receipts, journal correlation, capability forgery, cancellation and source-manifest readiness. Do not use real engagement data or credentials. Browser/TCP/export work remains implementation work even if that check passes.

Until those blockers are resolved, the UI must show verification pending/error and this handoff remains `BLOCKED_AT_GATE`.
