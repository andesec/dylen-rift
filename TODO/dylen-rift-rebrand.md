# Dylen Rift rebrand — 2026-11-17

Approved: the user selected **Dylen Rift**, the standalone manta with its long internal lightning split, and requested the app name and logos be updated.

| Decision | Outcome |
|---|---|
| Display name | Dylen Rift throughout app chrome, menus, startup, chat identity and documentation |
| Logo | Selected `exec-1fad56a2-3055-40f3-9fbe-350bada453e8.png`; original blue/cyan mark and pale background |
| Surrounding shapes | None |
| Saved state | Preserve Electron's existing `Dylen Pen Tester` settings directory and backend paths, identifiers and environment variables |
| Repository/folder follow-up | User requested `andesec/dylen-rift` and `/Users/nd/dev/andesec/dylen-rift` |
| Installation follow-up | User explicitly selected a self-contained macOS app with bundled Python backend; install in `~/Applications` alongside Orbit |
| Verification | Source/diff inspection and image-export inspection only; no tests, linting, formatting, typechecking, model calls or app restart |

## Expected files

- `desktop/package.json`, `desktop/package-lock.json`, `desktop/electron-builder.yml`: product/package display identity, packaged native icon resources.
- `desktop/scripts/prep-mac.cjs`, `desktop/src/main/index.ts`, `desktop/src/main/index.js`: macOS bundle branding, native menus/window name and stable settings path. Keep the tracked JavaScript counterpart consistent without compiling unrelated changes.
- `desktop/src/renderer/index.html`, `desktop/src/renderer/src/App.tsx`, `desktop/src/renderer/src/theme.ts`, `desktop/src/renderer/src/components/Sidebar.tsx`, `desktop/src/renderer/src/components/ChatView.tsx`: titles, labels and logo imports.
- `desktop/src/renderer/src/index.css`: shared rounded-square corners for sidebar, transcript and startup logo images.
- `desktop/src/renderer/src/assets/logo/rift.png`: selected source artwork; replaces `ocean-light.png`.
- `desktop/build/icon.png`, `desktop/build/icon.icns`, `desktop/build/icon.ico`: native exports from the same selected artwork.
- `app/prompts/system.md`, `app/flow.py`: assistant display identity and exit help label only.
- `README.md`, `HOWTO.md`, `Makefile`: product prose/headings and startup messages; retain actual paths, commands and infrastructure names.
- `agent/plan.md`, `agent/notes/14-terminal-ui-handoff.md`: approved branding and implementation/verification handoff.

## Failure paths and boundaries

- Renaming Electron's app must not silently select a new settings directory. Keep the existing directory explicitly, including on first launch.
- Include the runtime PNG in packaged files because the native window/Dock icon loads `build/icon.png` at runtime.
- Export all native formats from the selected master; do not use the rejected shield or extended-bolt variants.
- Preserve existing unrelated working-tree changes. Existing sessions, database configuration, provider headers, repository URL and consent/scope behavior remain outside the rename.
- The later explicit repository rename brings the Git remote and documentation URLs into scope; database/container/session identifiers remain unchanged.
- Live appearance, macOS icon refresh and packaged application launch remain unverified until manually checked.

## Delivery

Name and artwork changes implemented. Source review confirmed the renderer imports, native menus, package metadata and settings-path preservation. The selected renderer master matches the approved image byte for byte. PNG/ICO dimensions and opacity were inspected; macOS's icon converter exported the ICNS successfully outside the filesystem sandbox.

### macOS Dock correction

The user's Dock screenshot showed a hard square tile. Inspection confirmed the previous 1024px native icon had alpha transparency, while the initial Rift export was fully opaque. Corrected the native PNG/ICNS/ICO exports using the existing squircle contour in `scratch/icon_light.svg`: an 824px tile centered within a transparent 1024px canvas. The selected source artwork and renderer asset remain unchanged. This is native icon presentation, not an added ring or logo boundary. Inspected alpha values, export sizes and a preview composited on gray to verify the rounded contour; the preview viewer otherwise displayed transparent corner RGB misleadingly. ICNS export succeeded using macOS's converter outside the sandbox. Live Dock refresh remains unverified and needs an app relaunch.

Verification remains image/source inspection only. No automated/browser tests, lint, formatting, typechecking, model calls, packaged launch or engagement restart.

### In-app corner correction

The user's in-app screenshot showed square logo tiles in the sidebar and transcript. These views and both startup screens use the square renderer artwork without corner styling. Apply a shared 22% border radius to `.sidebar-brand img`, `.message-avatar img` and `.splash-logo`, preserving their sizes and the source artwork. User explicitly requested rounded-square in-app logos. Verification is selector/call-site and diff inspection; live rendering remains unverified.

## Repository rename and self-contained installation

Approved by the user's follow-up requests and explicit self-contained-install selection. GitHub's rename was confirmed with the authenticated CLI. The app is for this Apple Silicon Mac; PostgreSQL and Docker/OrbStack remain external services under the established architecture.

Additional expected files and local state:

- `desktop/scripts/package-backend.sh`: stage a pinned, checksum-verified official Python 3.13.18 standalone runtime, production dependencies from the frozen lockfile, app/migrations/skills and the exact source/resource files required by existing runtime manifests. Never stage `.env`, sessions or runtime observations.
- `desktop/package.json`, `desktop/electron-builder.yml`, `.gitignore`: reproducible Apple Silicon `.app` build, bundled backend resources, exclude local packaging output from Git. Use electron-builder's standard entitlements because the configured custom file does not exist.
- `desktop/src/main/pythonBridge.ts` and its tracked JavaScript counterpart: explicit packaged backend/interpreter paths and native tool PATH; retain the existing development launch path.
- `app/config.py`, `HOWTO.md`: load private `~/.dylen-pt/.env` for installed credentials without embedding them in the app. Existing process and project environment values retain precedence.
- `desktop/src/main/index.ts` and its tracked JavaScript counterpart: new GitHub documentation URL.
- `agent/plan.md`, `agent/notes/14-terminal-ui-handoff.md`: record rename, installation results and remaining verification.
- Local `.git/config`: new origin; `.git` worktree links repaired after moving the main checkout.
- Ignored `.venv/bin` launchers and activation files: replace only the old absolute checkout prefix, preserving the installed environment.
- Local source `.env` copied to the previously absent private `~/.dylen-pt/.env` with owner-only permissions; never overwrite an existing private configuration silently.

Build and installation are authorized. No automated/browser tests, target activity or live model probes are authorized. Inspect build output and installed bundle resources; any launch verification must avoid initiating an engagement. Codex must reopen the renamed project directory after the move.

Packaging finding: the installed Electron signer identifies all non-text files as binaries, including portable Python's GIFs and Windows launcher data. Restricted individual signing within backend resources to the observed native executables (`python3.13`, Playwright's `node`) and `.so`/`.dylib` libraries. The outer app signature still seals all data. Set `PYTHONDONTWRITEBYTECODE=1` for the packaged backend so imports do not mutate signed bundle resources. Rebuilt after the first signing pass to include these corrections; only the corrected build was installed.

| Delivery item | Observed outcome |
|---|---|
| GitHub | Authenticated CLI confirms `andesec/dylen-rift`; origin uses its SSH URL |
| Build | `npm --prefix desktop run pack:mac` completed; signed Apple Silicon app produced |
| Install | `/Users/nd/Applications/Dylen Rift.app`; bundled Python reports 3.13.18 |
| Signature | `codesign --verify --deep --strict` succeeded before and after installation |
| Credentials | Existing source `.env` copied to previously absent `~/.dylen-pt/.env` with mode 600; no `.env` found in bundled backend |
| Review | Inspected packaged bridge paths, frozen dependency staging, source-manifest resources and signing coverage; all observed Mach-O backend files are covered |
| Folder move | Final step; result recorded below after the move and Git worktree repair |
| Boundaries | No automated/browser tests, lint/format/type checks, target actions, paid model calls or installed-app launch; existing resume behavior can continue engagement work, so launch is left to the operator |

Folder move completed: `/Users/nd/dev/andesec/dylen-pt` → `/Users/nd/dev/andesec/dylen-rift`. Repaired the existing linked worktree's Git metadata. Git status was byte-identical before and after the move; origin fetch/push both use `git@github.com:andesec/dylen-rift.git`. Rebased the ignored virtual-environment launchers/activation files onto the new absolute path. Reopen the project in Codex from the renamed directory.
