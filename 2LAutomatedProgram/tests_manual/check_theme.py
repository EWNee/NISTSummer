"""Check GUI contrast: theme.py's palette-awareness, and a source-level guard
against hardcoded colors creeping back in.

BACKGROUND. Two failure shapes were found across the GUI:
  1. Labels hardcoded a single hex/named color (e.g. "color: gray",
     "color: #c0392b") picked to read on a WHITE background. On a dark Qt
     palette those same colors are dark-on-dark and unreadable.
  2. manual_control_panel.py's valve buttons set a fixed `background-color`
     with NO paired `color:` at all, so the text inherited the palette's
     default button-text color -- fine in light mode, invisible (light text on
     the same light background) in dark mode.

The fix: gui/theme.py resolves hint/success/warning/error/accent colors from
the CURRENT QPalette, and every semantic-color call site in the GUI goes
through it; the fixed-background buttons now pair their background with an
explicit, matching text color instead of leaving it to inherit anything.

This check verifies theme.py's own logic (no app needed beyond a bare
QApplication) and then scans gui/*.py source for exactly the two patterns that
caused the bug, so a future edit can't reintroduce either one silently.

Run:  python -m tests_manual.check_theme
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from PySide6.QtGui import QPalette, QColor           # noqa: E402
from PySide6.QtWidgets import QApplication            # noqa: E402

from gui import theme                                  # noqa: E402

_GUI_DIR = _ROOT / "gui"

# Files allowed to contain a literal hex/named color outside theme.py:
#   - mie_surface_view.py / fill_test_chart.py: matplotlib plot colors, drawn
#     on the plot's OWN canvas (always a white/light figure background
#     regardless of the Qt palette) -- a completely different rendering
#     surface than a themed Qt widget, so they are correctly exempt.
#   - actuation.py: the shared state palette (ON/OFF/BUSY/OPENING/...) that
#     BOTH manual control surfaces paint from -- semantic state colors,
#     deliberately identical under any OS theme. It is checked structurally
#     below (every entry must pair a background with an explicit ink color)
#     rather than merely allow-listed.
#
# manual_control_panel.py is deliberately NOT exempt any more. It used to hold
# its own copy of the state colors; it now builds every style from
# actuation.colors_for(), so it should contain no color literal at all and the
# scan below is free to say so.
_EXEMPT_FILES = {"actuation.py", "mie_surface_view.py",
                 "fill_test_chart.py", "theme.py"}

# A bare CSS color with no theme.*() call anywhere on the same logical
# statement. Matches "color: gray", "color: #c0392b", 'color:#fff', etc. Applied
# to setStyleSheet(...) string literals and QColor("...")/Qt.darkGreen calls.
_SUSPECT_PATTERNS = [
    re.compile(r"""color:\s*(gray|#[0-9a-fA-F]{3,6})\s*;"""),
    re.compile(r"""QColor\(\s*['"]#[0-9a-fA-F]{3,6}['"]\s*\)"""),
    re.compile(r"""Qt\.(dark\w+|red|blue|green|yellow|cyan|magenta)\b"""),
]


def main():
    app = QApplication.instance() or QApplication([])

    # -- theme.py resolves against the CURRENT palette -----------------------
    light_palette = QPalette()
    light_palette.setColor(QPalette.Window, QColor("#f0f0f0"))
    app.setPalette(light_palette)
    assert not theme.is_dark(), "a light Window color should not read as dark"
    light_hint = theme.hint()
    light_error = theme.error()

    dark_palette = QPalette()
    dark_palette.setColor(QPalette.Window, QColor("#1e1e1e"))
    app.setPalette(dark_palette)
    assert theme.is_dark(), "a near-black Window color should read as dark"
    dark_hint = theme.hint()
    dark_error = theme.error()

    assert light_hint != dark_hint, "hint() should differ between light and dark palettes"
    assert light_error != dark_error, "error() should differ between light and dark palettes"

    # every dark variant must actually be LIGHTER than its light counterpart
    # (the whole point: brighter text is what clears a dark background)
    for name, (light_hex, dark_hex) in {
        "hint": (light_hint, dark_hint),
        "success": (theme.success(), None),
        "warning": (theme.warning(), None),
        "error": (light_error, dark_error),
        "accent": (theme.accent(), None),
    }.items():
        if dark_hex is None:
            continue
        l_lightness = QColor(light_hex).lightness()
        d_lightness = QColor(dark_hex).lightness()
        assert d_lightness > l_lightness, (
            f"{name}: dark-mode variant ({dark_hex}, lightness {d_lightness}) should be "
            f"brighter than the light-mode one ({light_hex}, lightness {l_lightness})")
    print("OK  theme.py resolves distinct, brighter colors under a dark palette")

    # restore a neutral palette for anything constructed after this
    app.setPalette(QPalette())

    # -- source-level guard: no hardcoded colors outside the exempt files -----
    offenders = []
    for path in sorted(_GUI_DIR.glob("*.py")):
        if path.name in _EXEMPT_FILES:
            continue
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if "theme." in line:
                continue   # already going through the palette-aware module
            for pattern in _SUSPECT_PATTERNS:
                if pattern.search(line):
                    offenders.append(f"{path.relative_to(_ROOT)}:{lineno}: {line.strip()}")
    if offenders:
        raise AssertionError(
            "Found hardcoded color(s) outside gui/theme.py -- these will look "
            "wrong on a dark palette (see the module docstring):\n  "
            + "\n  ".join(offenders))
    print(f"OK  no hardcoded colors outside theme.py across "
          f"{len(list(_GUI_DIR.glob('*.py'))) - len(_EXEMPT_FILES)} scanned GUI files")

    # -- manual_control_panel's buttons: bg always paired with a text color ---
    # The panel no longer decides these colors, it formats them, so the rule to
    # enforce is that whatever it formats carries BOTH halves. A background set
    # on its own leaves the text inheriting the palette's button-text color,
    # which is invisible on these fixed light backgrounds under a dark theme --
    # the bug this file was written for.
    mc_path = _GUI_DIR / "manual_control_panel.py"
    mc_text = mc_path.read_text(encoding="utf-8")
    style_lines = [l for l in mc_text.splitlines() if "background-color:" in l]
    assert style_lines, "expected to find the valve button style"
    for line in style_lines:
        assert "color:" in line.split("background-color:", 1)[1], (
            f"a background-color without a paired text color will be invisible "
            f"in dark mode: {line.strip()}")
    assert "actuation.colors_for(" in mc_text, (
        "manual_control_panel.py must take its state colors from "
        "gui/actuation.py, not keep a second copy of them -- see that module's "
        "docstring on why one copy per view is guaranteed to drift")
    print(f"OK  manual_control_panel.py paints from actuation.colors_for(), and "
          f"every background it formats pairs with an explicit text color "
          f"({len(style_lines)} styles checked)")

    # -- actuation.py's shared state palette: same rule, checked on the data --
    # This is the schematic panel's equivalent of the button styles above. The
    # schematic paints symbol ink directly onto these backgrounds, so an entry
    # without its own ink color would inherit the palette's and vanish under a
    # dark theme -- the exact bug this file was written for.
    from gui import actuation                        # noqa: PLC0415 -- needs the QApplication above

    assert set(actuation.COLORS) == set(actuation.State), (
        "every actuation.State needs a color; missing: "
        f"{sorted(s.name for s in set(actuation.State) - set(actuation.COLORS))}")
    for state, pair in actuation.COLORS.items():
        assert len(pair) == 2 and all(c.startswith("#") for c in pair), (
            f"{state.name} must pair an explicit background AND ink color, got {pair!r}")
    # The solid/flashing distinction is safety-relevant, not cosmetic: solid
    # yellow means "unconfirmed", flashing means "confirmed and moving".
    for state in (actuation.State.BUSY, actuation.State.UNREACHABLE):
        assert (actuation.colors_for(state, True)
                == actuation.colors_for(state, False)), (
            f"{state.name} must NOT flash -- solid yellow is what distinguishes "
            "an unreachable device from one that is merely travelling")
    print(f"OK  every actuation state color pairs with explicit ink "
          f"({len(actuation.COLORS)} states checked), and BUSY/UNREACHABLE stay solid")

    print("\nOK -- GUI contrast verified: theme.py is palette-aware, and no "
          "hardcoded colors remain outside it or the matplotlib plot files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
