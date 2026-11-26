"""Manual Control Panel: relay/valve buttons grouped by subsystem.

This is one of two VIEWS of the same components; the other is the P&ID
(gui/schematic_control_panel.py). The Control Center shows the schematic, while
the Fill Testing and Manual Ignition tabs use this grid.

STATE AND COLOR ARE NOT DECIDED HERE. gui/actuation.py owns the state machine
-- in particular which yellow means "travelling" and which means "I cannot
reach this device" -- and this panel just asks `state_of(label)` whenever the
controller says something changed, and paints the answer. The color rules are
written down once, in that module's docstring.

This panel used to keep its own copy of those rules: its own busy/unreachable
bookkeeping, its own actuation thread, its own result slot. They drifted, in
exactly the way actuation.py's docstring warns they would. The local result
handler took the `connected` flag the relay write returned and never read it,
so a write that reached a peer which then failed to acknowledge it (real case:
2LManualProgram/GUI/control_gui.py acks with `len(response) > 0`) settled the
button to solid green ON once the travel wait finished -- the grid reporting a
position nobody had confirmed, which is the one claim solid yellow exists to
avoid making. The schematic, driving the shared controller, was correct at the
same moment. Hence: one state machine, two views.

Buttons actuate through that controller, which drives the same Hardware
abstraction the engine uses, so manual and automated actuation stay consistent.

The controller re-reads component state every actuation.TICK_MS and emits
`changed`; this panel recolors from it, so the grid stays a truthful readout of
relay state even while LOCKED during an automated run (the engine is actuating
the same components underneath). lock()/unlock() disable/enable interaction
without stopping that polling.

IGT_IGB (the internal ignition relay) is the one component not actuated through
a relay: it has no Modbus relay (components.yaml: relay: null) and is driven on
the NI cDAQ by hardware/hvps_ignition_stub.py::IgnitionSystem. Pass `ignition=`
so its button routes through energize_relay()/de_energize_relay() rather than
the guarded, always-raising elevate()/default() on the component itself; the
controller does that routing. Without an `ignition`, the button still renders
but clicking it just logs that no ignition system is wired up.

`groups=` optionally restricts which component groups render at all -- used by
the Manual Ignition tab to show just the ignition group instead of the whole
rig.

`controller=` shares one state machine with another view, the same way
SchematicControlPanel takes one. Views sharing a controller agree by
construction rather than by both happening to be right.

Each group's buttons live in a _FlowBox, a QGroupBox that re-wraps its grid to
however many columns fit the box's current width, so the panel never needs a
horizontal scrollbar regardless of window size or how many relays a group has.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from gui import actuation
from gui import schematic_layout
from gui import theme

_BUTTON_SIZE = (112, 40)   # a little smaller than the old 150x46


def _style(state, flash_on):
    """The Qt stylesheet for one actuation state, resolved for the flash phase.

    Both halves come from gui/actuation.py, and both are needed: setting the
    background alone leaves the text inheriting the palette's default
    button-text color -- fine on a light palette, invisible (light text on
    these same fixed light backgrounds) under a dark one.
    """
    background, ink = actuation.colors_for(state, flash_on)
    return f"background-color: {background}; color: {ink};"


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
    """The button-grid view of the shared actuation state machine.

    Exposes the same lock()/unlock() contract as the schematic panel, since
    main_window locks every manual surface for the duration of an automated run.
    """

    def __init__(self, hardware, log_fn=None, parent=None, ignition=None, groups=None,
                 chrome=True, controller=None):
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
        self._group_filter = set(groups) if groups else None
        self._buttons: dict[str, QPushButton] = {}

        # A caller may share one controller across several views so they agree
        # by construction; otherwise this panel owns its own. Built before the
        # buttons, which take their opening color from it.
        self._controller = controller or actuation.ActuationController(
            hardware, log_fn=self._log, parent=self, ignition=ignition)
        self._controller.changed.connect(self._refresh_states)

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

    def _build_group(self, group, components):
        buttons = []
        for c in components:
            if not hasattr(c, "elevate"):   # skip sensors
                continue
            btn = QPushButton(self._button_text(c))
            btn.setFixedSize(*_BUTTON_SIZE)
            btn.setStyleSheet(_style(self._controller.state_of(c.label),
                                     self._controller.flash_on))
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

    # -- interaction ---------------------------------------------------------
    def _toggle(self, label):
        """Command the opposite of whatever is currently commanded.

        Everything this used to do -- the busy bookkeeping, the worker thread,
        the ManualAC and ignition special cases, the refusal to act while
        locked -- now lives in ActuationController.toggle, including the
        deliberate decision NOT to refuse a label that is already travelling.
        """
        self._controller.toggle(label)

    # -- live state ----------------------------------------------------------
    def _refresh_states(self):
        flash_on = self._controller.flash_on
        enabled = not self._controller.locked
        for label, btn in self._buttons.items():
            btn.setStyleSheet(_style(self._controller.state_of(label), flash_on))
            btn.setEnabled(enabled and self._controller.is_configured(label))
            if not self._controller.is_busy(label):
                # Not refreshed mid-travel: the relay flips (and is_elevated
                # with it) BEFORE the travel wait, so the text would read out
                # the just-commanded direction as though it were a position
                # already reached. The color is already saying "moving".
                btn.setText(self._button_text(self._hw[label]))

    # -- lock / unlock -------------------------------------------------------
    # Only the title is this panel's business. The buttons' enabled state
    # follows self._controller.locked in _refresh_states, so a shared
    # controller locked through another view disables these buttons too.
    def lock(self, reason="automation running"):
        self._controller.lock(reason)
        if self._chrome:
            self.setTitle(f"Manual Control Panel  (LOCKED - {reason})")

    def unlock(self):
        self._controller.unlock()
        if self._chrome:
            self.setTitle("Manual Control Panel")
