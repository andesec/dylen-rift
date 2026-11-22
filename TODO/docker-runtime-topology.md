# Docker runtime topology and naming

**Status: adopted, planning only.** The implementation plan is
`TODO/engagement-runtime-and-first-run.md`; do not start the runtime refactor
until the operator explicitly begins it.

## Current state (source inspection)

- Workspace storage is already **one Docker volume per engagement**:
  `dylen-workspace-{engagement_id[:12]}` labeled `app.dylen.role=workspace`,
  mounted at `/workspace`. That is the engagement's folder/store and it survives
  container replacement.
- A running engagement can also have:
  - one gateway container `dylen-gateway-*` with egress, capabilities, CA and journal;
  - one shared shell container `dylen-shell-*` with `--network none`;
  - ephemeral worker containers `dylen-worker-*` for scripts/HTTP;
  - an ephemeral controlled browser container when a BrowserAction runs.
- The duplicate `dylen-gateway-*` boxes in Docker Desktop were stale/ungrouped
  gateways from failed starts (`network ... already exists` in the live log), not
  one gateway per engagement folder. `_ensure_gateway` now removes same-generation
  leftovers before recreating.

## Why the gateway is separate

The gateway is the scope-enforcing egress boundary. It holds target capabilities,
the scoped CA, the request journal, and the only network path out. Tool and shell
containers run with `--network none`. Putting the shell and gateway in one
container would let a shell command read or alter gateway authority, or connect
around the gateway, creating a scope escape. This is a hard safety boundary.

The controlled browser also needs a different seccomp profile, `SYS_CHROOT`,
shared-memory size, and resource limits, so it cannot share the hardened
shell container profile.

## Options

| Option | Shape | Pros | Cons |
|---|---|---|---|
| A (recommended if box count matters) | One per-engagement engagement container for the shared shell + scripts/HTTP, one gateway, browser only when used | One folder + one long-lived tool container per engagement; shared shell state is natural; fewer boxes | Per-job container isolation and whole-container Stop are lost; worker protocol must supervise multiple process groups; needs re-verification |
| B | One workspace container for all engagements with `/workspace/engagements/<id>` folders | Fewest boxes; literal "one folder in one container" | One engagement can read another's files; violates the plan's per-engagement access rule; not recommended |
| C (current) | Per-engagement workspace volume, shell container, ephemeral job containers, separate gateway | Strongest isolation, bounded cleanup, per-job resource limits and Stop | More boxes; needs grouping/cleanup of stale containers |

## Naming

- Compose project/group and runtime labels now use `dylen-rift`.
- Runtime image names are moving to `dylen-rift:latest`,
  `dylen-rift-gateway:latest`, and `dylen-rift-browser:latest`, published as
  `ghcr.io/andesec/...` and pinned by digest for installed-app use. The
  acceptance fixture and readiness pins must be updated and the images
  rebuilt/re-verified in the same change.
- Existing Compose data volumes are pinned to their old `dylen-pt_*` names so
  `docker compose up` keeps the current Postgres/session data.
- The Postgres database name and `~/.dylen-pt` paths still use the old
  identifier until the data migration.

## Decision

- Adopted: **one engagement-host container for all engagements**, with
  `/workspace/engagements/<id>` folders owned by per-engagement UIDs and
  `0700`. Gateway, browser, and Postgres remain separate. Per-job containers are
  removed. See `TODO/engagement-runtime-and-first-run.md` for the implementation
  plan and migration.
