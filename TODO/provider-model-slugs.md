# Provider model slugs — 2026-11-17

Approved scope: update current model slugs and restart; replace the retired MiMo V2.5 Pro picker entry with V2.6 Pro. Keep the selected model unchanged.

| Decision | Outcome |
| --- | --- |
| DeepSeek V4.1 Flash | Send `deepseek-v4.1-flash`; remove obsolete `deepseek-flash` translation. |
| MiMo | Replace catalog/picker entry with `mimo-v2.6-pro`, as approved. |
| Other five entries | Slugs match the public Go catalog; retain them. |
| Provider rejection | Explain HTTP failures without showing provider response bodies. |

Expected files: `app/providers/catalog.py`, `app/ui/desktop_bridge.py`, `desktop/src/renderer/src/App.tsx`, `app/flow.py`, this plan, and `agent/notes/06-opencode-port.md`.

Verification: compare entries with the public `https://opencode.ai/zen/go/v1/models` catalog, inspect changes, restart the app. No automated checks or inference requests. Request parameters and model-specific runtime behavior are outside this slug update; previously saved MiMo V2.5 selections are not silently migrated.

Implemented: DeepSeek mapping, MiMo catalog/picker entries, and safe provider HTTP messages. All seven outgoing model IDs match the fetched public catalog; inspection found no obsolete slugs in the three edited catalog/picker sources. Restarted with `make dev`; the development server is ready and Electron launched the Python engine. No inference request was made. Separate finding: Qwen 3.8 Max is advertised only on the messages API, while the existing factory routes it through chat completions. That transport mismatch remains outside this slug change.
