"""Shared actuation state machine for the manual control surfaces.

WHY THIS EXISTS. The button grid (gui/manual_control_panel.py) and the
schematic (gui/schematic_control_panel.py) are two VIEWS of the same thing:
click a component, command the opposite state, watch the color track what the
relay is actually doing. The rules for that -- especially which yellow means
"travelling" and which means "I cannot reach this device" -- were arrived at
the hard way and are safety-relevant: an operator who misreads "unconfirmed"
as "closed" is an operator who thinks a valve is shut when it is not.

Keeping one copy of those rules per view would guarantee they drift. So the
state machine lives here, widget-free, and each view just asks
`state_of(label)` on every tick and paints accordingly. Views own pixels;
this owns truth.

THE COLOR RULES, in one place:

  ON / OFF            solid green / solid grey -- a known, confirmed state.
  MANUAL              blue -- a ManualAC, whose position only the operator can
                      change; the GUI is tracking, not commanding.
  OPENING / CLOSING   FLASHING yellow-green / yellow-grey. The component is
                      mid-travel and we know it, because the relay write came
                      back acked. The flash previews the color it is heading
                      toward.
  BUSY                SOLID yellow. Reserved for "this state is not confirmed":
                      a write in flight that has not been acked yet, or a write
                      that failed outright.
  UNREACHABLE         SOLID yellow, same as BUSY and deliberately so. An
                      UNCONFIRMED write means the module never confirmed the
                      command, so the component is in no known state. Snapping
                      the view back to ON/OFF would report a position we do not
                      actually know we are in. It clears only when a later
                      write to the same label succeeds.

                      Two different failures land here, and both must. A write
                      that RAISES never reached the module at all. A write that
                      merely returns False reached a peer that then said
                      nothing useful (real case: 2LManualProgram's control_gui
                      acks with `len(response) > 0`). The second used to settle
                      to solid green once the travel wait finished, which is
                      the exact claim -- "confirmed, and here is the position"
                      -- this state exists to avoid making.

That solid-versus-flashing distinction is the whole point: solid yellow always
means "unconfirmed", flashing yellow always means "confirmed, and moving".
An unreachable module must therefore NEVER flash -- which is why the flash does
not begin at click time but only once AC._send returns. The relay write and the
travel-time wait are two separate steps (see hardware/components.py), and only
the first tells us anything about connectivity.

TOGGLING MID-TRAVEL IS ALLOWED, deliberately. `toggle` does not refuse a label
that is already busy. A motor-ball valve's travel-time wait happens AFTER the
relay has flipped and `is_elevated` has already updated, so a click mid-travel
reads the just-commanded direction and reverses it immediately. The relay
responds at once even though the previous click's thread is still sleeping out
its bookkeeping. The FLOW model (hardware/components.py::AC._note_write) knows
about this and recomputes its travel window from the reversing click, so a
reversed valve never waits on the deadline of the move it abandoned.

IGT_IGB is the one component that is not actuated through a relay: it has no
Modbus relay (components.yaml: `relay: null`) and is driven on the NI cDAQ by
hardware/hvps_ignition_stub.py::IgnitionSystem. Pass `ignition=` so its
toggle routes through energize_relay()/de_energize_relay() rather than the
guarded, always-raising elevate()/default() on the component itself.
"""

from __future__ import annotations

import threading
from enum import Enum

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from hardware.components import ManualAC, PlaceholderActuator

#: How often live state is re-read and the flash phase advances.
TICK_MS = 250


class State(Enum):
    """What a component should be painted as right now."""

    ON = "on"
    OFF = "off"
    MANUAL = "manual"
    BUSY = "busy"                # solid yellow: unconfirmed
    UNREACHABLE = "unreachable"  # solid yellow: last write failed
    OPENING = "opening"          # flashing yellow/green
    CLOSING = "closing"          # flashing yellow/grey


# Each state pairs a FIXED background with an EXPLICIT text/ink color. These are
# semantic state colors and are meant to look the same regardless of OS theme,
# unlike the palette-aware theme.*() colors used elsewhere in the GUI.
#
# The bug the explicit ink color prevents: backgrounds used to be set alone, so
# text inherited the palette's default button-text color -- fine on a light
# palette, invisible (light text on these same light backgrounds) under a dark
# one. Anything drawn ON one of these backgrounds must use its ink color, never
# the palette's.
_INK = "#111111"
_GREEN = "#2ecc71"
_GREY = "#d9d9d9"
_YELLOW = "#f1c40f"
_BLUE = "#aed6f1"

#: state -> (background, ink). For the two flashing states this is the phase-off
#: color; FLASH_ALTERNATE holds the phase-on color they alternate with.
COLORS = {
    State.ON: (_GREEN, _INK),
    State.OFF: (_GREY, _INK),
    State.MANUAL: (_BLUE, _INK),
    State.BUSY: (_YELLOW, _INK),
    State.UNREACHABLE: (_YELLOW, _INK),
    State.OPENING: (_YELLOW, _INK),
    State.CLOSING: (_YELLOW, _INK),
}

#: Pipes currently carrying flow (see gui/pnid_flow.py). Deliberately NOT one
#: of the state colors above: flow is a different claim from valve position --
#: a valve can be open with nothing moving through it -- so it must not be
#: confusable with ON at a glance. Cyan reads against both the light and dark
#: palettes and against every state color a chip can take.
FLOW = "#00bcd4"

#: The color a flashing state alternates to, previewing where it is headed.
FLASH_ALTERNATE = {
    State.OPENING: (_GREEN, _INK),
    State.CLOSING: (_GREY, _INK),
}


def colors_for(state: State, flash_on: bool) -> tuple[str, str]:
    """(background, ink) for `state`, resolving the flash phase for OPENING/CLOSING.

    Non-flashing states ignore `flash_on` entirely, which is what keeps solid
    yellow (unconfirmed) visually distinct from flashing yellow (moving).
    """
    if flash_on and state in FLASH_ALTERNATE:
        return FLASH_ALTERNATE[state]
    return COLORS[state]


class ActuationController(QObject):
    """Owns busy/unreachable bookkeeping and the flash phase for one Hardware.

    Views connect to `changed` and repaint from `state_of()`. Several views may
    share one controller -- they then agree by construction, which is the point.
    """

    #: Emitted every tick and on every completed actuation. Views repaint here.
    changed = Signal()
    #: (label, ok, connected, error) -- internal hop from worker thread to GUI.
    _result = Signal(str, bool, bool, str)

    def __init__(self, hardware, log_fn=None, parent=None, ignition=None):
        super().__init__(parent)
        self._hw = hardware
        self._log = log_fn or (lambda m: None)
        self._ignition = ignition

        self._busy: set[str] = set()
        self._busy_elevating: dict[str, bool] = {}   # label -> True if opening
        self._busy_connected: dict[str, bool] = {}   # label -> write acked yet?
        self._unreachable: set[str] = set()          # last write failed outright
        self._flash_on = False
        self._locked = False

        self._result.connect(self._on_result)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(TICK_MS)

    # -- query ---------------------------------------------------------------
    @property
    def locked(self) -> bool:
        return self._locked

    @property
    def flash_on(self) -> bool:
        """Current flash phase; views use it to pick between the two flash colors."""
        return self._flash_on

    def state_of(self, label) -> State:
        """The paint state for `label`. See the color rules in the module docstring."""
        if label in self._busy:
            # Not acked yet -> we do not know it is moving, so it stays solid.
            if not self._busy_connected.get(label, False):
                return State.BUSY
            return State.OPENING if self._busy_elevating.get(label, True) else State.CLOSING
        if label in self._unreachable:
            return State.UNREACHABLE
        component = self._hw[label]
        if isinstance(component, ManualAC):
            return State.MANUAL
        return State.ON if component.is_elevated else State.OFF

    def is_busy(self, label) -> bool:
        return label in self._busy

    # -- actuation -----------------------------------------------------------
    def _needs_ignition_system(self, component) -> bool:
        """True for IGT_IGB-shaped components: a placeholder actuator with no
        relay, so it is driven through IgnitionSystem rather than a relay write."""
        return isinstance(component, PlaceholderActuator) and component.relay_num is None

    def toggle(self, label) -> None:
        """Command the opposite of whatever is currently commanded.

        Deliberately does NOT refuse a busy label -- see the module docstring on
        toggling mid-travel.
        """
        if self._locked:
            return
        component = self._hw[label]

        if isinstance(component, ManualAC):
            # No relay: the operator makes the physical move, we track it.
            component._elevated = not component._elevated
            self._log(f"{label}: marked {component.state_label} (manual valve).")
            self.changed.emit()
            return

        if self._needs_ignition_system(component) and self._ignition is None:
            self._log(f"{label}: no ignition system wired to this panel.")
            return

        desired = not component.is_elevated
        self._busy.add(label)
        self._busy_elevating[label] = desired
        self._busy_connected.pop(label, None)   # unknown until the write is acked
        self.changed.emit()
        threading.Thread(target=self._actuate, args=(label, desired), daemon=True).start()

    def _actuate(self, label, elevate) -> None:
        """Worker thread: write the relay, then sit out the travel time."""
        ok, error, connected = True, "", True
        try:
            component = self._hw[label]
            if self._needs_ignition_system(component):
                # energize_relay() also arms/reads the DPT the same way an
                # automated trigger() does -- see hardware/hvps_ignition_stub.py.
                if elevate:
                    self._ignition.energize_relay()
                else:
                    self._ignition.de_energize_relay()
                component._elevated = not self._ignition.is_charging
            else:
                # Write first (fast; returns False / raises if the module is not
                # reachable) and only THEN start the travel-time wait, so
                # _busy_connected flips as soon as connectivity is known and the
                # view can decide between flashing and solid yellow.
                connected = component._send(elevate)
                self._busy_connected[label] = connected
                wait = component.open_delay_sec if elevate else component.close_delay_sec
                component._actuation_wait(wait)
        except Exception as exc:                      # noqa: BLE001 -- reported, not swallowed
            ok, error, connected = False, str(exc), False
        self._result.emit(label, ok, connected, error)

    @Slot(str, bool, bool, str)
    def _on_result(self, label, ok, connected, error) -> None:
        """Settle a finished actuation into a resting colour.

        `connected` is the ack the relay write itself returned, and it is read
        here rather than only during travel: an unacked write is unconfirmed
        for good, not just until the travel timer runs out. Without this the
        solid yellow shown while an unacked valve travelled turned green the
        moment it stopped, which reads as "confirmed open" -- and is precisely
        the claim we cannot make. It stays yellow until a later write to the
        same label comes back acked.
        """
        self._busy.discard(label)
        self._busy_elevating.pop(label, None)
        self._busy_connected.pop(label, None)
        if ok and connected:
            self._unreachable.discard(label)
            self._log(f"{label} -> {self._hw[label].state_label}")
        elif ok:
            # The write went out; nothing came back to confirm it. Position
            # unknown, so stay solid yellow rather than report one.
            self._unreachable.add(label)
            self._log(f"{label}: write NOT acknowledged; position unconfirmed.")
        else:
            # Unconfirmed, not known-closed. Stays solid yellow until a later
            # write to this label succeeds.
            self._unreachable.add(label)
            self._log(f"{label} actuation FAILED: {error}")
        self.changed.emit()

    # -- ticking -------------------------------------------------------------
    def _tick(self) -> None:
        self._flash_on = not self._flash_on
        self.changed.emit()

    # -- lock / unlock -------------------------------------------------------
    def lock(self, reason="automation running") -> None:
        """Block operator input. Polling continues, so views stay a truthful
        readout while the engine actuates the same components underneath."""
        self._locked = True
        self.changed.emit()

    def unlock(self) -> None:
        self._locked = False
        self.changed.emit()
