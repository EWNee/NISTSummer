"""Manual Control Panel: relay/valve buttons grouped by subsystem.

Placeholder for the eventual plumbing-schematic overlay (see schematic_layout.py).
Buttons actuate components through the Hardware abstraction (same path the engine
uses), so manual and automated actuation stay consistent.

A QTimer polls component state every 250 ms and recolors buttons, so the panel
stays a truthful readout of relay state even while LOCKED during an automated
run (the engine is actuating the same components underneath).

lock()/unlock() disable/enable interaction without stopping the state polling.

IGT_IGB (the internal ignition relay) is the one exception to "actuate through
Hardware": it has no Modbus relay (components.yaml: relay: null), so it's
driven on the NI cDAQ by hardware/hvps_ignition_stub.py::IgnitionSystem
instead. Pass `ignition=` so its button routes through
energize_relay()/de_energize_relay() rather than the (guarded, always-raising)
elevate()/default() on the component itself. Without an `ignition`, the button
still renders but clicking it just logs that no ignition system is wired up.

`groups=` optionally restricts which component groups render at all -- used by
the Manual Ignition tab to show just the ignition group instead of the whole
rig.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui import schematic_layout
from gui import theme
from hardware.components import ManualAC, PlaceholderActuator

# Each of these pairs a FIXED background with an EXPLICIT matching text color --
# these are semantic state colors (on/off/busy/manual) meant to look the same
# regardless of OS theme, unlike the palette-aware theme.*() colors elsewhere.
# The bug this fixes: the backgrounds used to be set alone, so the text
# inherited the palette's default button-text color -- fine in light mode,
# invisible (light text on these same light backgrounds) in dark mode.
_TEXT = "color: #111111;"
_ON_STYLE = f"background-color: #2ecc71; {_TEXT}"
_OFF_STYLE = f"background-color: #d9d9d9; {_TEXT}"
_BUSY_STYLE = f"background-color: #f1c40f; {_TEXT}"
_MANUAL_STYLE = f"background-color: #aed6f1; {_TEXT}"   # manual valves: operator-controlled


class ManualControlPanel(QGroupBox):
    _result = Signal(str, bool, str)   # (label, ok, error)

    def __init__(self, hardware, log_fn=None, parent=None, ignition=None, groups=None):
        super().__init__("Manual Control Panel", parent)
        self._hw = hardware
        self._log = log_fn or (lambda m: None)
        self._ignition = ignition
        self._group_filter = set(groups) if groups else None
        self._buttons: dict[str, QPushButton] = {}
        self._busy: set[str] = set()
        self._locked = False

        self._result.connect(self._on_result)

        root = QVBoxLayout(self)

        note = QLabel("Placeholder layout (grouped by subsystem). A plumbing "
                      "schematic overlay will replace this.")
        note.setStyleSheet(f"color: {theme.hint()}; font-style: italic;")
        note.setWordWrap(True)
        root.addWidget(note)

        hw_groups = self._hw.by_group()
        present = [g for g in hw_groups if g and g != "system"
                  and (self._group_filter is None or g in self._group_filter)]
        for group in schematic_layout.ordered_groups(present):
            box = self._build_group(group, hw_groups[group])
            root.addWidget(box)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_states)
        self._timer.start(250)

    def _build_group(self, group, components):
        box = QGroupBox(schematic_layout.GROUP_TITLES.get(group, group))
        grid = QGridLayout(box)
        col_count = 4
        idx = 0
        for c in components:
            if not hasattr(c, "elevate"):   # skip sensors
                continue
            btn = QPushButton(self._button_text(c))
            btn.setFixedSize(150, 46)
            btn.setStyleSheet(_MANUAL_STYLE if isinstance(c, ManualAC) else _OFF_STYLE)
            btn.clicked.connect(lambda _=False, label=c.label: self._toggle(label))
            r, col = divmod(idx, col_count)
            grid.addWidget(btn, r, col)
            self._buttons[c.label] = btn
            idx += 1
        return box

    def _button_text(self, c):
        return f"{c.label}\n{c.state_label}"

    # -- actuation -----------------------------------------------------------
    def _needs_ignition_system(self, c):
        """True for IGT_IGB-shaped components: a placeholder_actuator with no
        relay, meaning it's driven through IgnitionSystem, not a relay write."""
        return isinstance(c, PlaceholderActuator) and c.relay_num is None

    def _toggle(self, label):
        """Command the opposite of whatever's currently commanded.

        Deliberately does NOT block on `label in self._busy`: a motor-ball
        valve's travel-time wait (hardware/components.py::AC._actuation_wait)
        happens AFTER the relay is already flipped and `is_elevated` already
        updated, so a click mid-travel reads the just-commanded direction and
        reverses it immediately -- the relay responds right away even though
        the previous click's background thread is still sleeping out its
        travel-time bookkeeping."""
        if self._locked:
            return
        c = self._hw[label]
        if isinstance(c, ManualAC):
            # No relay -- just flip tracked display state (operator does the physical move).
            c._elevated = not c._elevated
            self._refresh_states()
            self._log(f"{label}: marked {c.state_label} (manual valve).")
            return
        if self._needs_ignition_system(c) and self._ignition is None:
            self._log(f"{label}: no ignition system wired to this panel.")
            return
        desired_elevate = not c.is_elevated
        self._busy.add(label)
        btn = self._buttons[label]
        btn.setStyleSheet(_BUSY_STYLE)
        threading.Thread(target=self._actuate, args=(label, desired_elevate),
                         daemon=True).start()

    def _actuate(self, label, elevate):
        ok, error = True, ""
        try:
            c = self._hw[label]
            if self._needs_ignition_system(c):
                # No relay_num -- route through IgnitionSystem instead of the
                # (guarded) elevate()/default(), which always raises for this
                # component. energize_relay() also arms/reads the DPT the same
                # way an automated trigger() does -- see
                # hardware/hvps_ignition_stub.py.
                if elevate:
                    self._ignition.energize_relay()
                else:
                    self._ignition.de_energize_relay()
                c._elevated = not self._ignition.is_charging
            else:
                c.elevate() if elevate else c.default()
        except Exception as e:
            ok, error = False, str(e)
        self._result.emit(label, ok, error)

    @Slot(str, bool, str)
    def _on_result(self, label, ok, error):
        self._busy.discard(label)
        btn = self._buttons[label]
        btn.setEnabled(not self._locked)
        c = self._hw[label]
        btn.setText(self._button_text(c))
        btn.setStyleSheet(_ON_STYLE if c.is_elevated else _OFF_STYLE)
        if ok:
            self._log(f"{label} -> {c.state_label}")
        else:
            self._log(f"{label} actuation FAILED: {error}")

    # -- live state polling --------------------------------------------------
    def _refresh_states(self):
        for label, btn in self._buttons.items():
            if label in self._busy:
                continue
            c = self._hw[label]
            btn.setText(self._button_text(c))
            if isinstance(c, ManualAC):
                btn.setStyleSheet(_MANUAL_STYLE)
            else:
                btn.setStyleSheet(_ON_STYLE if c.is_elevated else _OFF_STYLE)

    # -- lock / unlock -------------------------------------------------------
    def lock(self, reason="automation running"):
        self._locked = True
        for btn in self._buttons.values():
            btn.setEnabled(False)
        self.setTitle(f"Manual Control Panel  (LOCKED - {reason})")

    def unlock(self):
        self._locked = False
        for label, btn in self._buttons.items():
            if label not in self._busy:
                btn.setEnabled(True)
        self.setTitle("Manual Control Panel")
