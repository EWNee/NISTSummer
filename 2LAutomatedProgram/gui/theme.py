"""Palette-aware semantic colors for the GUI.

Every status color (hint/success/warning/error/accent) used to be a single
hardcoded hex picked to read on a WHITE background -- fine in light mode,
dark-on-dark and unreadable under a dark Qt palette. This module resolves each
one from the CURRENT QPalette instead, so every call site across the GUI goes
through here rather than a literal hex.

Colors resolve once, at widget construction time -- there is no live
theme-switching, matching how the rest of the app already works. See the
README's "Dark-mode / theme contrast" section and tests_manual/check_theme.py.
"""

from __future__ import annotations

from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication

# hex pairs: (light-mode, dark-mode). Dark variants are deliberately brighter/
# lighter so they clear a dark background; light variants are picked to read
# on a white one.
_HINT = ("#666666", "#aaaaaa")
_SUCCESS = ("#2e7d32", "#66bb6a")
_WARNING = ("#b8860b", "#ffca28")
_ERROR = ("#c0392b", "#ef5350")
_ACCENT = ("#1565c0", "#64b5f6")

# Below this QPalette Window lightness (0-255), the palette reads as dark.
_DARK_LIGHTNESS_THRESHOLD = 128


def is_dark() -> bool:
    """True if the current application palette is a dark theme."""
    app = QApplication.instance()
    if app is None:
        return False
    return app.palette().color(QPalette.Window).lightness() < _DARK_LIGHTNESS_THRESHOLD


def _resolve(pair):
    return pair[1] if is_dark() else pair[0]


def hint() -> str:
    """Muted/secondary text (labels, captions, help text)."""
    return _resolve(_HINT)


def success() -> str:
    return _resolve(_SUCCESS)


def warning() -> str:
    return _resolve(_WARNING)


def error() -> str:
    return _resolve(_ERROR)


def accent() -> str:
    """Neutral emphasis color (not success/warning/error), e.g. a highlighted
    reference value."""
    return _resolve(_ACCENT)
