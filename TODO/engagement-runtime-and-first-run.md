# Engagement runtime + first-run setup

## Status

**Adopted.** The image-tag rename and local image rebuild are implemented. The
engagement-host container refactor and the Setup/Settings screen remain planning
only until the operator explicitly starts them. This file is the approved shape;
the terminal fixes already in the working tree are separate.

## Decision

Use **one long-lived engagement-host container for all engagements** instead of
one shell/worker container per engagement or per job. Gateway, browser, Postgres
remain separate.

Engagements are folders under the host workspace:

```
/workspace/engagements/<engagement_id>/
```

Each folder is owned by a dedicated per-engagement Linux UID/GID (0700), and the
shell/processes for that engagement run as that UID. A shared folder without
per-UID permissions is not acceptable: engagement A could read engagement B's
client data.

## Why keep this minimum isolation

- **Gateway**: must stay separate. It is the only egress path, holds the scoped
  CA/capabilities/journal, and enforces network scope. Sharing it with a shell
  lets a command read or alter gateway authority and bypass the scope-checked
  wire.
- **Folders**: per-engagement UIDs are the minimum needed to keep one
  engagement's files and target data out of another's shell. The container's
  root supervisor can read all folders, so a root compromise still exposes all
  engagements; that is the accepted trade-off versus per-engagement containers.
- **Per-job containers**: not required. The shared shell already runs in one
  process tree; scripts/HTTP can run as additional processes in the engagement
  host under the engagement UID. This removes the per-job box count.
- **Browser**: separate because it needs a different seccomp profile,
  `SYS_CHROOT`, shared memory, and resource limits.

## Target topology

| Resource | Count | Notes |
|---|---|---|
| Postgres | 1 | Compose service, existing volume |
| Browser (watchable) | 1 | Compose service |
| Controlled browser worker | 0–1 | Created only for a browser action |
| Gateway | 1 per active engagement | Scope/capability boundary |
| Engagement host | 1 per app instance | Long-lived, `--network none`, shared workspace volume, per-engagement workers via `docker exec` |
| Juice Shop / learning lab | optional | Compose `juice-shop` profile; started/stopped from Setup/Settings as a guided practice target |

## Runtime approach

1. Create `dylen-rift-engagement-host` once per runtime generation, mounting a
   shared `dylen-rift-workspace` volume and a per-engagement auth directory root.
2. Create `/workspace/engagements/<engagement_id>` with UID/GID allocation
   (deterministic from the engagement UUID) and 0700 permissions.
3. Start shell/script/HTTP workers with `docker exec` in the host container,
   passing the engagement folder, UID/GID, auth/capability directory, and job
   protocol. Keep the existing worker protocol and per-job evidence/finalizers.
4. Per-engagement Stop terminates the engagement's process groups and revokes
   its gateway capability, without removing the host container.
5. Stale-generation cleanup removes the old host container; the workspace volume
   persists. Old per-engagement `dylen-workspace-*` volumes need a one-time copy
   into `/workspace/engagements/<id>` or a documented "new engagements only"
   cutover.

## First-run setup wizard

Add an in-app **Setup** screen (also reachable later as Settings), replacing the
manual `.env`/Docker checklist as the primary path:

1. **Welcome** — what the app needs; no target actions yet.
2. **Docker** — detect CLI + daemon; if missing, show OrbStack (recommended on
   macOS) and Docker Desktop links plus **Check again**. Do not install silently.
3. **Database** — detect the bundled Compose Postgres or an existing URL; offer
   **Start bundled Postgres** and show status.
4. **Runtime images** — check for the pinned `dylen-rift` worker, gateway, and
   browser images by digest; if missing, offer **Download runtime images** from
   GHCR with progress. **Build from source** is an advanced/development fallback,
   not the default first-run path.
5. **Provider** — API key (write-only secret field), model, thinking level;
   persist to `~/.dylen-rift/.env` (the migration target) with mode 600. Never
   return the key to the renderer or logs.
6. **Workspace** — Compose project (`dylen-rift`), workspace volume/folder root,
   optional DNS override; advanced overrides only.
7. **Learning lab (optional)** — start/stop the bundled Juice Shop practice
   target from the `juice-shop` Compose profile, show its status and host port,
   and offer the local-target binding/checklist needed to use it in a learning
   engagement. It is not started automatically for a real engagement.
8. **Readiness** — run the existing preflight/readiness and show pass/fail with
   an actionable next step; finish with **Start using Dylen Rift**.

Backend needs: `get_environment` (reuse `environment_status`), `settings_save`,
`docker_check`, `postgres_start`, `runtime_build`, `learning_lab_start`,
`learning_lab_stop`, `readiness_check`. The existing `run_preflight()` already
distinguishes Docker missing/stopped and required packages; the renderer
currently ignores `environment_status`.

The wizard is a guided setup, not a hidden bypass: target actions stay disabled
until Docker, images, Postgres, and readiness pass. The operator can still open
the app to run setup.

## Naming and migration

- Compose project/group: `dylen-rift` (already changed).
- Runtime image tags: `dylen-rift:latest`, `dylen-rift-gateway:latest`,
  `dylen-rift-browser:latest`.
- New environment names, written by Setup/Settings:
  `DYLEN_RIFT_DATABASE_URL`, `DYLEN_RIFT_DEFAULT_MODEL`,
  `DYLEN_RIFT_THINKING_LEVEL`, `DYLEN_RIFT_CACHE_RETENTION`,
  `DYLEN_RIFT_LOG_LEVEL`, `DYLEN_RIFT_DNS_RESOLVERS`,
  `DYLEN_RIFT_COMPOSE_PROJECT`, plus `OPENCODE_API_KEY` unchanged.
- Legacy `DYLEN_PT_*` names are read only by the one-time migration, rewritten
  to the new names, and then no longer used.
- Home/config/session path target: `~/.dylen-rift` instead of `~/.dylen-pt`.
  Migration copies config, `.env`, scopes, sessions, evidence and skills, then
  leaves the old directory untouched until the operator removes it.
- Postgres database target: `dylen-rift` instead of `dylen-pt`. Migration is a
  dump/restore or `ALTER DATABASE` with the app stopped; the pinned Postgres
  volume keeps the old data until the migration succeeds.
- The Setup/Settings screen owns these names. The environment file is an advanced
  fallback, not the first-run path.

## Image/runtime rename

**Implemented for local tags.** `WORKER_IMAGE`/`GATEWAY_IMAGE` are
`dylen-rift:latest` and `dylen-rift-gateway:latest`; the Compose browser and app
images are `dylen-rift-browser:latest` and `dylen-rift:latest`. The Makefile,
both Compose files, runtime constants, and the acceptance fixture pin were
updated, and the worker/gateway images were rebuilt locally.

Still required before target execution is considered verified again: the
isolated acceptance harness has not been re-run against the rebuilt images.
Never fall back to the old `dylen-pt` tags. The GHCR release workflow is still
pending.

## Expected files

- `app/runtime/execution.py`, `app/runtime/worker.py`, `app/runtime/worker_entrypoint.py`
- `app/startup.py`, `app/environment.py`, `app/config.py`
- `app/ui/desktop_bridge.py`, `desktop/src/main/index.ts`, `desktop/src/preload/index.ts`
- `desktop/src/renderer/src/App.tsx`, new setup/settings component, `types.ts`, `useTerminalWorkspace.ts` only if the readiness contract changes
- `docker-compose.yml`, `docker-compose.debug.yml`, `HOWTO.md`
- `.github/workflows/release-images.yml` for GHCR build/push/sign
- `tests/fixtures/runtime_acceptance.py` only for the image-tag rename and the
  affected acceptance run (not for unrelated test changes)
- `agent/notes/14-terminal-ui-handoff.md` or a new runtime note

## Image distribution

Publish the runtime images to **GitHub Container Registry (GHCR)** and have the
installed app pull pinned images. Keep local builds for development.

- Packages: `ghcr.io/andesec/dylen-rift`,
  `ghcr.io/andesec/dylen-rift-gateway`, `ghcr.io/andesec/dylen-rift-browser`.
- Release tagging: append the app version and an immutable digest reference
  (e.g. `0.1.0` and `sha256:...`). Production uses the pinned digest, never a
  floating `latest`.
- Build/push in GitHub Actions on release tags with
  `docker/build-push-action`, multi-arch (`linux/amd64`, `linux/arm64`),
  provenance/SBOM and image signing (cosign/Sigstore). Keep base images pinned;
  the gateway base already uses a digest.
- Visibility: public packages for v1 so the installed app can pull without a
  GitHub login. Private packages would require app-managed registry credentials
  or a PAT during setup; treat that as a later distribution decision.
- Setup/Settings checks local images by digest, pulls from GHCR when missing,
  verifies the digest/signature, and offers local build only as a fallback.
- Offline/no-registry case: target actions stay disabled and setup explains that
  either network access or a local build is required. Never silently run an
  unpinned or unverified image.
- `make runtime-build` remains the development/local-build path; CI publishing is
  the installed-app path.

## Failure paths

- Docker CLI missing: show install choices; no target actions.
- Docker daemon stopped: show start OrbStack/Docker; retry.
- Images missing/stale: show the pull/build action and command output; no target actions.
- GHCR unavailable, unauthenticated or rate-limited: show the registry error and
  the local-build fallback; do not run an unpinned image.
- Image digest/signature mismatch: refuse to use it and show the expected and
  observed digest.
- Postgres unavailable: start bundled service or enter URL; the existing recovery
  screen remains the fallback.
- API key missing/invalid: setup step stays incomplete; no model calls.
- Workspace folder permissions/UID allocation failure: fail closed; do not start
  a shell with broad access.
- Migration of old workspace volumes missing/corrupt: new engagements start
  clean; old volumes are left untouched and reported.
- Learning-lab start failure or host-port conflict: show the actual Compose error
  and the occupied port; do not register the lab target until it is reachable.
- Image rename before the new tags are built: setup shows the missing image and
  the build action; it does not fall back to `dylen-pt`.
- Env/home/database migration failure: leave the old config/data in place, report
  the failed step, and do not half-write the new location.

## Implementation order (not started)

1. ~~Rename runtime images/tags and update the acceptance fixture/readiness
   pins~~ (local tags done; worker, gateway, and browser images rebuilt). Still
   open: add the GHCR release workflow, publish/pull by pinned digest, and re-run
   the isolated harness.
2. Implement the engagement-host container, shared workspace volume, per-UID
   folders, and migration of existing workspace volumes.
3. Add Setup/Settings with Docker, Postgres, images, provider, workspace, learning
   lab, and readiness steps.
4. Re-run the terminal live acceptance checklist on the new runtime and update
   HOWTO/notes with observed results.

## Verification boundary

Source inspection and the authorized Python/TypeScript/build checks only. No
Docker container creation, image build, app launch, target/model call, or live
shell run without explicit authorization. The container-topology change needs a
real Docker acceptance run before it is claimed working.
