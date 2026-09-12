"""Shared palette for Rich renderables written into the transcript.

Textual theme variables (``$accent``) are not valid Rich style names, so Rich
renderables (Panels, Text) use these hex values. The Textual theme in
``app/ui/theme.py`` mirrors them.
"""

from __future__ import annotations

PRIMARY = "#bb9af7"
ACCENT = "#bb9af7"
SECONDARY = "#7aa2f7"
SUCCESS = "#9ece6a"
WARNING = "#e0af68"
ERROR = "#f7768e"
FOREGROUND = "#c0caf5"
DIM = "#565f89"
SURFACE = "#24283b"
PANEL = "#1f2335"
BACKGROUND = "#1a1b26"
BORDER_SUBTLE = "#3b4261"
BORDER_FOCUS = "#7aa2f7"
BADGE_BG = "#292e42"
HIGHLIGHT_BG = "#2f354f"
MUTED = "#787c99"
