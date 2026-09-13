"""The single inline option picker used by every choice in the console.

Rendering goes through ``write`` and reading through ``ask``, so the caller owns
the input path. The flow passes its command-aware reader, which is why slash
commands still work at a choice prompt; tests can pass a stub.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from rich.text import Text

from app.ui import palette

CHOOSE_PROMPT = "Choose"


async def select_option(
    *,
    question: str,
    options: Sequence[tuple[str, str]],
    default: str | None,
    write: Callable[[object], None],
    ask: Callable[..., Awaitable[str]],
) -> str:
    """Render numbered options and read a selection until one is valid.

    A blank answer takes ``default`` when one is set. A number (1..n) or an
    option's key/label is accepted.
    """
    items = list(options)
    if not items:
        return default or ""
    write(Text.assemble(("? ", palette.ACCENT), (question, palette.FOREGROUND)))
    for index, (key, label) in enumerate(items, start=1):
        suffix = "  (default)" if default is not None and key == default else ""
        write(Text(f"  {index}) {label}{suffix}"))
    while True:
        answer = (await ask(CHOOSE_PROMPT, placeholder=f"Enter 1-{len(items)}")).strip().lower()
        if not answer:
            if default is not None:
                for k, lbl in items:
                    if k == default:
                        write(Text.assemble(("✔ ", palette.SUCCESS), (lbl, palette.FOREGROUND)))
                        break
                return default
            write(Text(f"Enter a number from 1 to {len(items)}.", style=palette.WARNING))
            continue
        if answer.isdigit() and 1 <= int(answer) <= len(items):
            chosen = items[int(answer) - 1]
            write(Text.assemble(("✔ ", palette.SUCCESS), (chosen[1], palette.FOREGROUND)))
            return chosen[0]
        for key, label in items:
            if answer == key.lower() or answer == label.strip().lower():
                write(Text.assemble(("✔ ", palette.SUCCESS), (label, palette.FOREGROUND)))
                return key
        write(Text(f"Not one of the options — enter 1 to {len(items)}.", style=palette.WARNING))
