# 08 — Skill files (Agent Skills)

Date: 2026-09-11
Status: implemented in `app/skills/` (loader + models), starter pack in `skills/`.

## Decision

Support runtime pentest **skill packs** using the industry-standard Agent Skills
format (Anthropic-compatible): a directory containing `SKILL.md` with YAML
frontmatter, plus optional bundled resources. This is a **product feature**, not
a coding-agent convention.

## Format

```markdown
---
name: sql-injection
description: Detect and confirm SQL injection ...
license: MIT
allowed-tools: read_file http_request
metadata:
  framework: OWASP-WSTG
  refs: [WSTG-INPV-05]
---

# Body / methodology
```

- Required: `name`, `description`.
- `name`: lowercase alphanumeric words joined by single hyphens, <= 64 chars,
  and must equal the containing directory name.
- `description`: non-empty, <= 1024 chars.
- Optional: `license`, `allowed-tools` (string or list), `metadata` (free map).
- Unknown top-level keys are tolerated (the standard allows extras such as
  `argument-hint`).

## Locations and precedence

- Bundled packs: `skills/` (copied into the image at `/app/skills`).
- User packs: `~/.dylen-pt/skills/` (persisted in the `pt-sessions` volume, so
  they live alongside sessions).
- Root precedence is user before bundled; first registration wins, so a user
  pack overrides a bundled pack of the same name.

## API (`app/skills/`)

- `SkillRegistry(roots)` / `discover_skills(roots)` — discover and validate.
- `registry.catalog()` — `{name: description}` for the prompt (progressive
  disclosure; bodies are not loaded here).
- `registry.load(name)` — full body plus bundled resource list.
- `registry.read_resource(name, relative_path)` — read one bundled file, with a
  path-traversal guard (`Path.is_relative_to`).
- Errors: `SkillError` / `SkillValidationError` / `SkillNotFoundError` carry
  log context; the UI layer must present generic messages.

## Dependencies

`pyyaml` is required for frontmatter parsing. Add it to `pyproject.toml` when the
project skeleton lands (M0). The loader is the only consumer.

## Safety

Skill content is guidance only. ScopeGate, the permission engine, and the
destructive-action ceiling still gate every action a skill suggests. Bundled
packs must not describe out-of-scope or destructive behavior.
