"""Manual Control Panel: relay/valve buttons grouped by subsystem.

Placeholder for the eventual plumbing-schematic overlay (see schematic_layout.py).
Buttons actuate components through the Hardware abstraction (same path the engine
uses), so manual and automated actuation stay consistent.

A QTimer polls component state every 250 ms and recolors buttons, so the panel
stays a truthful readout of relay state even while LOCKED during an automated
run (the engine is actuating the same components underneath). The same tick
drives a flash phase for buttons mid-travel (see "waiting state" below).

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

Waiting state: a motor-ball valve mid-travel used to just show solid yellow,
which is also the color reserved elsewhere for "can't reach this device at
all" (e.g. a Modbus module that stopped answering). To keep those visually
distinct, a busy button FLASHES instead: yellow/green while opening (elevate),
yellow/grey while closing (default) -- previewing the ON/OFF color it's
headed toward. Plain solid yellow stays free for non-travel warnings.

That flash only starts once the relay write is actually acknowledged. The
write and the travel-time wait are two separate steps (AC._send then
AC._actuation_wait); a click shows solid yellow for the write itself, and
only starts flashing once _send comes back connected -- so an unreachable
Modbus module never flashes, it just sits solid yellow, same as any other
"can't talk to this device" indication. A write that fails outright (raises)
leaves the button solid yellow rather than snapping back to ON/OFF, since
that state is now unconfirmed, not a step towards a known state -- it clears
only once a later write to the same label succeeds.

Each group's buttons live in a _FlowBox, a QGroupBox that re-wraps its grid to
however many columns fit the box's current width, so the panel never needs a
horizontal scrollbar regardless of window size or how many relays a group has.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QTimer, Qt, Signal, Slot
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
_BUSY_STYLE = f"background-color: #f1c40f; {_TEXT}"     # reserved for non-travel warnings
_OPENING_STYLES = (_BUSY_STYLE, _ON_STYLE)               # flash yellow/green
_CLOSING_STYLES = (_BUSY_STYLE, _OFF_STYLE)              # flash yellow/grey
_MANUAL_STYLE = f"background-color: #aed6f1; {_TEXT}"   # manual valves: operator-controlled

_BUTTON_SIZE = (112, 40)   # a little smaller than the old 150x46


class _FlowBox(QGroupBox):
    """A QGroupBox that re-flows its buttons into however many columns fit its
    current width, so a wide group never forces the panel to scroll sideways
    -- it just grows taller instead."""

    def __init__(self, title, buttons, button_w, parent=None, max_cols=None):
        """`max_cols` caps the reflow, for callers that need a known shape.

        The Control Center's ignition strip is an OVERLAY on the schematic with
        no layout managing it, so it has to size itself -- and a box whose
        column count depends on its width cannot, because its width depends on
        its column count. Pinning it to one column breaks that circle and gives
        a narrow vertical strip, which is the right shape for a corner anyway.
        """
        super().__init__(title, parent)
        self._buttons = buttons
        self._button_w = button_w
        self._max_cols = max_cols
        self._grid = QGridLayout(self)
        self._grid.setSpacing(6)
        self._cols = 0
        for b in buttons:
            b.setParent(self)
        self._relayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self):
        spacing = self._grid.spacing() or 0
        margins = self._grid.contentsMargins()
        avail = self.width() - margins.left() - margins.right()
        cols = max(1, avail // (self._button_w + spacing))
        cols = min(cols, len(self._buttons)) or 1
        if self._max_cols:
            cols = min(cols, self._max_cols)
        if cols == self._cols:
            return
        self._cols = cols
        while self._grid.count():
            self._grid.takeAt(0)
        for idx, btn in enumerate(self._buttons):
            r, c = divmod(idx, cols)
            self._grid.addWidget(btn, r, c, Qt.AlignLeft | Qt.AlignTop)


class ManualControlPanel(QGroupBox):
    _result = Signal(str, bool, bool, str)   # (label, ok, connected, error)

    def __init__(self, hardware, log_fn=None, parent=None, ignition=None, groups=None,
                 chrome=True):
        """`chrome=False` strips the panel down to bare buttons.

        No outer title, no group headings, no explanatory note, no frame. Used
        when this panel is embedded inside another one -- the Control Center
        pins a two-button ignition strip into the corner of the schematic --
        where a box-inside-a-box repeating the words "Manual Control Panel"
        is just noise around the only thing that matters, the buttons.
        """
        super().__init__("" if not chrome else "Manual Control Panel", parent)
        self._chrome = chrome
        if not chrome:
            self.setFlat(True)
        self._hw = hardware
        self._log = log_fn or (lambda m: None)
        self._ignition = ignition
        self._group_filter = set(groups) if groups else None
        self._buttons: dict[str, QPushButton] = {}
        self._busy: set[str] = set()
        self._busy_elevating: dict[str, bool] = {}   # label -> True if opening, False if closing
        self._busy_connected: dict[str, bool] = {}   # label -> module acked the write yet?
        self._unreachable: set[str] = set()           # labels whose last write failed outright
        self._flash_on = False
        self._locked = False

        self._result.connect(self._on_result)

        root = QVBoxLayout(self)

        # The note used to promise a plumbing schematic "will replace this".
        # It exists now -- gui/schematic_control_panel.py, and it is what the
        # Control Center shows -- so this grid is no longer a placeholder; it
        # is the layout the tabs that want buttons deliberately use.
        if chrome:
            note = QLabel("Grouped by subsystem. The Control Center shows these "
                          "same components on the plumbing schematic instead.")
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
        buttons = []
        for c in components:
            if not hasattr(c, "elevate"):   # skip sensors
                continue
            btn = QPushButton(self._button_text(c))
            btn.setFixedSize(*_BUTTON_SIZE)
            btn.setStyleSheet(_MANUAL_STYLE if isinstance(c, ManualAC) else _OFF_STYLE)
            btn.clicked.connect(lambda _=False, label=c.label: self._toggle(label))
            buttons.append(btn)
            self._buttons[c.label] = btn
        title = schematic_layout.GROUP_TITLES.get(group, group) if self._chrome else ""
        box = _FlowBox(title, buttons, _BUTTON_SIZE[0],
                       max_cols=1 if not self._chrome else None)
        if not self._chrome:
            box.setFlat(True)
        return box

    def _button_text(self, c):
        relay = getattr(c, "relay_num", None)
        relay_txt = f"relay {relay}" if relay is not None else "no relay"
        return f"{c.label} ({relay_txt})\n{c.state_label}"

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
        self._busy_elevating[label] = desired_elevate
        self._busy_connected.pop(label, None)   # unknown until the write is acked
        btn = self._buttons[label]
        btn.setStyleSheet(_BUSY_STYLE)           # solid yellow until connectivity is confirmed
        threading.Thread(target=self._actuate, args=(label, desired_elevate),
                         daemon=True).start()

    def _actuate(self, label, elevate):
        ok, error, connected = True, "", True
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
                # Write the relay first (fast; raises/returns False if the
                # module can't be reached) and only start the travel-time
                # wait once it's acked -- self._busy_connected flips as soon
                # as this returns, so _refresh_states knows whether to flash
                # or hold solid yellow for the rest of this busy window.
                connected = c._send(elevate)
                self._busy_connected[label] = connected
                wait = c.open_delay_sec if elevate else c.close_delay_sec
                c._actuation_wait(wait)
        except Exception as e:
            ok, error, connected = False, str(e), False
        self._result.emit(label, ok, connected, error)

    @Slot(str, bool, bool, str)
    def _on_result(self, label, ok, connected, error):
        self._busy.discard(label)
        self._busy_elevating.pop(label, None)
        self._busy_connected.pop(label, None)
        btn = self._buttons[label]
        btn.setEnabled(not self._locked)
        c = self._hw[label]
        btn.setText(self._button_text(c))
        if ok:
            self._unreachable.discard(label)
            btn.setStyleSheet(_ON_STYLE if c.is_elevated else _OFF_STYLE)
            self._log(f"{label} -> {c.state_label}")
        else:
            # A failed write means the module didn't confirm the command --
            # that's not a known ON/OFF state, so leave it solid yellow
            # (same color reserved for "can't reach this device") instead of
            # reporting a state we don't actually know we're in. It clears
            # the next time a write to this label succeeds.
            self._unreachable.add(label)
            btn.setStyleSheet(_BUSY_STYLE)
            self._log(f"{label} actuation FAILED: {error}")

    # -- live state polling --------------------------------------------------
    def _refresh_states(self):
        self._flash_on = not self._flash_on
        for label, btn in self._buttons.items():
            if label in self._busy:
                if self._busy_connected.get(label, False):
                    styles = (_OPENING_STYLES if self._busy_elevating.get(label, True)
                             else _CLOSING_STYLES)
                    btn.setStyleSheet(styles[int(self._flash_on)])
                else:
                    btn.setStyleSheet(_BUSY_STYLE)   # write not (yet) confirmed -- don't flash
                continue
            c = self._hw[label]
            btn.setText(self._button_text(c))
            if label in self._unreachable:
                btn.setStyleSheet(_BUSY_STYLE)
            elif isinstance(c, ManualAC):
                btn.setStyleSheet(_MANUAL_STYLE)
            else:
                btn.setStyleSheet(_ON_STYLE if c.is_elevated else _OFF_STYLE)

    # -- lock / unlock -------------------------------------------------------
    def lock(self, reason="automation running"):
        self._locked = True
        for btn in self._buttons.values():
            btn.setEnabled(False)
        if self._chrome:
            self.setTitle(f"Manual Control Panel  (LOCKED - {reason})")

    def unlock(self):
        self._locked = False
        for label, btn in self._buttons.items():
            if label not in self._busy:
                btn.setEnabled(True)
        if self._chrome:
            self.setTitle("Manual Control Panel")
