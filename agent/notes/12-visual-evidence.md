# Browser visual evidence and coverage readability

Date: 2026-09-24

Browser actions save their redacted rendered-page or network observation as a
session-qualified `.txt` file in the engagement workspace. Explicit screenshot
actions also save a PNG there; the Files view previews PNGs. The database
retains linked browser and rendered-page evidence records. Text workspace files
remain limited to 64 KiB and PNGs to 10 MiB.

When the executor captures a screenshot, reads screenshot evidence, or reads a
saved PNG, the image is attached to the next relevant model turn. File
discussion can also include the selected screenshot. Opening a file in the UI
only previews it; it does not submit it to a model. The shared streaming history
sanitizer removes binary image payloads after the turn, so later calls do not
resend them; a later decision that depends on visual detail should use
`read_file` or `read_evidence` to attach the saved image on that turn. The
original remains available in Files and session evidence. Prompts direct models
to report visible details, distinguish observation from inference, and use DOM
and network evidence when available.

The Coverage view uses the available content width, readable table typography,
wrapping for long notes, and note-aware search. Verification was by code
inspection only; no automated, browser, lint, format, or type checks were run.
