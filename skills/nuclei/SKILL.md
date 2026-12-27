# Nuclei

Compares a target with thousands of templates. Each one describes a known vulnerability, an exposed file, a default password or a bad setting, and how to recognize it.

## When it helps

Use it once you know what runs on a target, to cover known problems quickly. It is weak at everything particular to this application: broken access control, business logic, and holes nobody has written a template for. A clean result says little about those.

## Choosing options

- `tags` makes a run short and relevant. After httpx showed WordPress, use `wordpress`; for a quick look at leaks and settings, use `exposure,misconfig`. A run with every template takes thousands of requests and often more than half an hour.
- `severity` starts at `low`. Add `info` when you want to understand a target, not to find weaknesses: most of it is harmless detail.

Rift leaves out templates that can take a service down, guess passwords or intrude. It also turns off checks that need a server on the internet to call back to, so blind holes of that kind aren't covered. Say so if they matter here.

## Reading the result

A match means that an answer looked the way the template expects. That is a suspicion.

- Templates that only compare a **version number** are wrong often, because fixes are applied without changing it.
- Templates that **show data**, such as the content of a settings file, are usually right. Look at the answer yourself.
- One template matching on many paths is one problem, or a page that answers everything.
- The severity is about the general case. What it means here depends on what is reachable and whose data it is.

Before you call a match real, repeat the request by hand and check that the answer shows what is claimed. Until then, say "Nuclei suspects".

**Couldn't check** usually means the target stopped answering partway. It may be blocking the scan, so don't just start another.

## What to do next

Confirm the matches that would matter most. Then go where templates can't: what one user can see of another's, and what happens when steps are done in the wrong order.
