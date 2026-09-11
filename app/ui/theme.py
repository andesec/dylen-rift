"""Dylen terminal theme.

Dark, low-glare palette with a purple accent, in the spirit of Gemini CLI and
Codex. Registered with the Textual app at startup; the same hex values back the
Rich renderables via ``app/ui/palette.py``.
"""

from __future__ import annotations

from textual.theme import Theme

from app.ui import palette

DYLEN_THEME = Theme(
    name="dylen",
    dark=True,
    primary=palette.PRIMARY,
    secondary=palette.SECONDARY,
    accent=palette.ACCENT,
    success=palette.SUCCESS,
    warning=palette.WARNING,
    error=palette.ERROR,
    foreground=palette.FOREGROUND,
    background=palette.BACKGROUND,
    surface=palette.SURFACE,
    panel=palette.PANEL,
    boost=palette.SURFACE,
)
