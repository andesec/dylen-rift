# Scope clarity and runtime recovery — 2026-11-17

## Follow-up: reproduced failures after restart

The user retried and reported runtime startup failures plus repeated approval of an already-saved hostname. The saved engagement policy contains both the wildcard and exact hostname: persistence worked. `ScopeGate::_entry_matches` ignored its parsed `host` argument and sent raw `host:port` to the shared hostname matcher. The correction is confined to `app/security/scope.py`: match parsed host for non-URL targets, retaining original URL scheme/port for URL-origin rules. This also preserves hostname exclusions for host:port input.

Read-only inspection of the installed gateway image (copied from a stopped, then removed temporary container) found a differing `app/runtime/protocol.py`. The exact shared-rule manifests differ: host `dd0c769aa40883bd6f28e584def2041c847cb5bdd1274738ac3282d2442c744c`, installed gateway `d6762689a6a9ece6ec77ec31bdb82b52d38d47561bb44e12836e5b297fceaaf6`. The gateway explicitly rejects that mismatch. Required recovery is rebuilding the existing worker/gateway images; no manifest bypass or gateway behavior rewrite. Additional expected files: only `app/security/scope.py` and this follow-up note/documentation. Branding files are owned by the other agent, whose completion was awaited as requested. Runtime image rebuild and subsequent source comparison pending; no tests or target actions run.

Follow-up outcome: changed only `_entry_matches` in `app/security/scope.py` (two code lines plus explanation). `make runtime-build` succeeded: worker `sha256:557132d7e8ec8d1336ff68c30bef9636265d61ad13912107a60c79aa47df6c9f`, gateway `sha256:54bd4e1062d92615180c61127520fb51eb837d81919c45e4b494f3b3396938b7`. Copied shared sources from stopped, network-disabled containers and compared all seven gateway manifest inputs with the host; all match. Worker protocol and corrected matcher also match. Temporary inspection containers were removed. The user explicitly chose **Keep verification to code inspection** when offered regression/gateway tests; no tests were created or run. Runtime startup/target execution are not proven by image build and source comparison. App restart pending.

Separate observed limitation: synthetic-host DNS steps are rejected when ScopeGate cannot resolve the name before running the DNS query. Negative DNS responses are also rejected by the relay/parser. These semantics were inspected but not changed as part of the hostname:port/image correction; no claim that wildcard-negative-DNS research now works.

User requested the scope clarification fix, then reported a blocked run falsely labeled complete. The user rejected manually selecting DNS IPs for normal application use; use the machine's configured DNS when no explicit override exists.

| Decision | Intended behavior |
| --- | --- |
| Wildcard setup | Ask Domain and all subdomains versus Subdomains only for an interactive wildcard whose parent is not already explicitly covered/excluded. Add the parent only after the corresponding choice, before scope review and authorization. Keep imported and existing engagement scope unchanged. |
| Scope approval | Identify the outside target and explain the saved scope change in the native prompt. Preserve exact-action hashes, approval choices, gates and audits. |
| DNS setup | Discover system default DNS at startup when no resolver override is configured. No public-provider IPs are hardcoded or persisted. Preserve existing resolver validation and managed DNS scope/pacing/accounting. |
| Failure reporting | Missing usable DNS is an existing runtime setup failure, reported as such by readiness and action results. No automatic retries or new stop rules. |
| Completion | Blocked/error research remains unfinished and retryable; never claim completion for that run. Preserve actual startup failure summaries instead of inferring TLS/exit-code failures from incidental words. |

Expected code: `app/engagement/onboarding.py`, `app/flow.py`, `app/ui/desktop_bridge.py`, `app/environment.py`, `app/startup.py`, `app/config.py`, `app/exceptions.py`, `app/runtime/execution.py`, `app/tools/dispatch.py`, `app/agent/executor.py`. Expected docs: this plan, `HOWTO.md`, `config.example.toml`, `agent/notes/09-session-resume.md` and `agent/notes/14-terminal-ui-handoff.md`.

Failure paths to inspect: existing parent/exclusions; canceled scope selection; imported scope; DNS discovery unavailable/invalid/local-only; explicit override; canceled/blocked/error research; session resume; runtime setup exceptions before any worker/request starts. Verification is source inspection and a lightweight review of the final change against these paths. No automated/browser tests, lint/type/format checks, model requests or target probes. No engagement rerun or restart without instruction.

## Outcome

| Area | Implemented / evidence |
| --- | --- |
| DNS | Bootstrap reads system default DNS when the override is empty. macOS uses unscoped default `scutil --dns` configuration; Unix reads `/etc/resolv.conf`. Existing resolver validation is reused. No provider IPs or detected addresses were written to configuration. Read-only `scutil --dns` confirms the machine has default DNS servers; the Python discovery path is inspected, not exercised by a separate test. |
| Setup messages | Existing readiness includes usable DNS configuration. `RuntimeSetupError` carries only controlled recovery messages through command, script, HTTP, browser and TCP result handling. Preserved the HTTP error outcome so existing first-step stop behavior is unchanged. |
| Completion | Shared finished-step criteria drive unfinished/retry/resume/replay behavior; answered actions use the existing status mapper. Blocked/error/canceled steps no longer count as completed. Missing-exit-code results keep the actual safe observation summary. |
| Scope | Interactive wildcard setup asks the approved two choices before scope review and authorization. Existing domain coverage/exclusions are respected; file imports and stored engagement scopes are not expanded. Native approval names an outside target and explains the saved change. |
| Review | One lightweight source review covered producer/status mapping, completion/retry call sites, all runtime setup callers, DNS precedence/validation, scope cancellation/import/exclusion paths and trusted decision semantics. No unrelated edits were introduced in this task; pre-existing worktree changes remain. |
| Activation | Restarted with `make dev` under the user's earlier restart authorization. Vite/Electron/Python launched; the new startup log reports `env_ready=True` with no DNS discovery error. No automatic retry, model request, target probe or engagement rerun performed. This does not prove gateway target traffic. |

Limitations: system default addresses are used, not per-domain supplemental VPN routing. Local-only DNS stubs remain subject to the existing controlled-container resolver validation. Windows native DNS discovery is outside the Unix/macOS implementation here. No automated, browser, lint, format or type checks were run.
