"""Component abstractions for the 2L chamber.

Every physical component in Table 1 of ProcedureV3.docx is modeled here as
either an AC (Action Component -- something you actuate) or an SC (Sensor
Component -- something you read). Procedure code operates on these objects
(hw["V1"].open(), hw["SPT"].read()) and never touches relays or serial ports
directly, which is what lets the whole procedure layer run against a simulated
backend with zero changes.

State tracking note: the relay modules are write-only (no coil-status readback
exists in the Modbus code), so is_default_state() reflects the LAST STATE WE
COMMANDED, not verified hardware state. This is the same assumption
control_gui.py's RelayPanel already makes.

COMMANDED POSITION IS NOT FLOW. `is_elevated` flips the instant the relay write
returns, which on a motor-ball valve is about fifteen seconds before the ball
has finished turning (config/timings.yaml global.motor_valve_open_sec /
motor_valve_close_sec). That is the right answer for "what did we command", and
the wrong one for "is gas moving", so anything reasoning about FLOW asks
`passes_flow` / `flow_position` instead -- see AC.flow_position.
"""

from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)


class AC:
    """Action Component: any relay-actuated device with a default and elevated state.

    default()  -> relay OFF -> safe/resting state (closed valve, off pump)
    elevate()  -> relay ON  -> active state (open valve, on pump)
    """

    def __init__(self, label, relay_num, backend, *,
                 description="", default_state="off", elevated_state="on",
                 default_label=None, elevated_label=None, group=None, kind="valve"):
        self.label = label
        self.relay_num = relay_num
        self._backend = backend
        self.description = description
        self.default_state = default_state
        self.elevated_state = elevated_state
        self.default_label = default_label or default_state
        self.elevated_label = elevated_label or elevated_state
        self.group = group
        self.kind = kind
        self._elevated = False   # every component starts assumed in default state
        self._ctx = None
        # Motor-ball valve travel time. Set by hardware/registry.py from
        # valve_type + timings.yaml; stays 0 for solenoids and non-valves.
        self.open_delay_sec = 0.0
        self.close_delay_sec = 0.0
        # Travel-aware flow bookkeeping, written only by _send. See
        # flow_position for what the three fields mean together. Nothing has
        # been commanded yet, so there is no schedule and no doubt about an
        # acknowledgement that has not been asked for.
        self._flow_at: float | None = None    # monotonic deadline of the move
        self._flow_before = False             # credit flow before that deadline
        self._flow_after = False              # credit flow at/after it
        self._write_acked = True              # did the last write come back acked?

    @property
    def is_elevated(self) -> bool:
        return self._elevated

    # -- flow-relevant position ----------------------------------------------
    #
    # `is_elevated` above answers "what did we command". These two answer the
    # different, safety-relevant question "what may I assume about gas", and
    # they differ from it in two ways.
    #
    # TRAVEL. A relay write returns in milliseconds; the ball behind it takes
    # ~15 s. Both edges are therefore treated PESSIMISTICALLY -- an opening
    # valve carries nothing until its open travel has elapsed, and a closing
    # valve keeps carrying until its close travel has elapsed. The second half
    # is the one that matters: a panel that blanks a path 0.2 s into a 15 s
    # close is telling the operator "isolated" while gas is still moving.
    #
    # ACKNOWLEDGEMENT. A write that returns False reached the peer but was
    # never confirmed (real case: 2LManualProgram's control_gui returns
    # `len(response) > 0`). We do not know where that valve is, so it is
    # credited with nothing until a later write to it succeeds. A write that
    # RAISES never gets here at all -- _send propagates and leaves every field,
    # including _elevated, exactly as it was.

    @property
    def write_acknowledged(self) -> bool:
        """False once a relay write returned unacked, until a later one succeeds."""
        return self._write_acked

    @property
    def flow_position(self) -> bool | None:
        """Position flow may be reasoned from, or None when it is unknown.

        True/False are "treat this as open/closed for the purpose of gas";
        None means the last write was not acknowledged, so the position is
        genuinely unknown and callers should contribute nothing rather than
        guess a side. Three-way valves need that distinction -- for them
        `False` is a real routing, not an absence of one.
        """
        if not self._write_acked:
            return None
        return self._resolved_flow_position()

    @property
    def passes_flow(self) -> bool:
        """True when a two-way gate may be assumed to be passing gas right now."""
        return self.flow_position is True

    def _resolved_flow_position(self) -> bool:
        """The travel schedule evaluated at this instant, ignoring the ack.

        Falls back to the commanded latch in the two cases where the schedule
        cannot be trusted: no write has gone through _send yet (a freshly built
        component, a ManualAC the operator moved by hand, IGT_IGB driven
        through IgnitionSystem), or something assigned `_elevated` directly
        behind our back -- in which case that assignment is the more recent
        statement of intent and wins.
        """
        if self._flow_at is None or self._flow_after != self._elevated:
            return self._elevated
        if time.monotonic() >= self._flow_at:
            return self._flow_after
        return self._flow_before

    @property
    def state_label(self) -> str:
        return self.elevated_label if self._elevated else self.default_label

    def bind_context(self, ctx):
        """So elevate()/default() can skip their travel-time wait in skip_waits
        (soft test) mode. Bound once, to every AC, when the engine is built
        (hardware/registry.py::Hardware.bind_context) -- shared by the manual
        control panel and terminal, since they actuate the same components."""
        self._ctx = ctx

    def _actuation_wait(self, seconds):
        if seconds <= 0:
            return
        if self._ctx is None:
            time.sleep(seconds)
            return
        if self._ctx.skip_waits:
            return
        # Interruptible: an abort landing mid-travel must not block the
        # worker thread (and therefore the manual panel's unlock) for the
        # rest of a motor-ball valve's real ~15s travel time. See
        # RunContext.pause_for_actuation for why this never raises.
        self._ctx.pause_for_actuation(seconds)

    def _flow_travel_sec(self, elevate) -> float:
        """Travel time the FLOW model should wait out for this move.

        Deliberately mirrors _actuation_wait's own decisions rather than just
        reading open/close_delay_sec: in skip_waits (soft test) mode nobody
        actually waits fifteen seconds, so a schematic that insisted on the
        full window would sit dark through an entire simulated run.
        """
        seconds = self.open_delay_sec if elevate else self.close_delay_sec
        if seconds <= 0:
            return 0.0
        if self._ctx is not None and self._ctx.skip_waits:
            return 0.0
        return float(seconds)

    def _note_write(self, elevate, acknowledged):
        """Record what the flow model may assume, given this write.

        Called from _send BEFORE `_elevated` is reassigned, because the credit
        this move starts from is whatever the PREVIOUS schedule says right now.
        That is what makes reversing a valve mid-travel come out right:

          open, then close 5 s in   -- the previous schedule still reads
                                       "not open yet", so the new close starts
                                       from no-flow and stays there. The valve
                                       cracked open briefly; we do not credit
                                       it, exactly as we do not credit the
                                       first five seconds of any open.
          close, then re-open 5 s in -- the previous schedule still reads
                                       "open", so the re-open starts from flow
                                       and keeps it. Correct and pessimistic:
                                       a part-open ball being driven back open
                                       never stops passing gas.

        Either way the deadline is recomputed from now, so a reversal can never
        leave the valve waiting on the deadline of a move it abandoned.
        """
        self._flow_before = self._resolved_flow_position()
        self._flow_after = elevate
        self._flow_at = time.monotonic() + self._flow_travel_sec(elevate)
        self._write_acked = bool(acknowledged)

    def _send(self, elevate: bool) -> bool:
        """Write the relay only -- no travel-time wait. Returns the backend's
        module-acknowledgement bool; raises if the write itself failed (module
        unreachable), same failure surface elevate()/default() have always
        had. Split out from elevate()/default() so a caller (the manual
        panel) can tell "still talking to the module" apart from "now waiting
        out travel time" instead of treating the whole actuation as one
        opaque busy window."""
        if self.relay_num is None:
            raise ValueError(f"{self.label} has no assigned relay. Configure it in the Relay Map.")
        ok = self._backend.set(self.relay_num, elevate)
        # Order matters: _note_write reads the schedule the OLD command left
        # behind, so it has to run while `_elevated` still holds that command.
        self._note_write(elevate, ok)
        self._elevated = elevate
        logger.info("%s -> %s (%s)", self.label,
                   self.elevated_label if elevate else self.default_label,
                   "elevated" if elevate else "default")
        return ok

    def elevate(self):
        self._send(True)
        self._actuation_wait(self.open_delay_sec)

    def default(self):
        self._send(False)
        self._actuation_wait(self.close_delay_sec)

    def is_default_state(self):
        """True if in default state. Never None for a real AC (state is tracked)."""
        return not self._elevated

    def __repr__(self):
        return f"<{type(self).__name__} {self.label} relay={self.relay_num}>"


class Valve(AC):
    """Solenoid valve. open == elevate, close == default."""

    def open(self):
        self.elevate()

    def close(self):
        self.default()


class Pump(AC):
    """Pump. on == elevate, off == default."""

    def on(self):
        self.elevate()

    def off(self):
        self.default()


class ThreeWayValve(AC):
    """3-way valve (MP31, MP32). No open/close alias -- both states are named
    plumbing configurations, so callers use elevate()/default() explicitly."""


class PlaceholderActuator(AC):
    """AC-shaped component whose actuation is real for the relay portion but
    whose richer behavior is stubbed elsewhere (HVPS on/off is real via relay,
    but its trigger/current-draw live in hvps_ignition_stub.py).

    Behaves exactly like an AC for relay actuation; exists as a distinct type
    so the manual panel / registry can flag it. IGT_IGB has no relay at all,
    so elevate()/default() are guarded.
    """

    def elevate(self):
        if self.relay_num is None:
            raise NotImplementedError(
                f"{self.label} has no relay; actuate it via IgnitionSystem, not directly."
            )
        super().elevate()

    def default(self):
        if self.relay_num is None:
            raise NotImplementedError(
                f"{self.label} has no relay; actuate it via IgnitionSystem, not directly."
            )
        super().default()


class ManualAC(AC):
    """A valve with no relay (V2 had MV1/MV2/MEV, all dropped in V3).
    elevate()/default() cannot move hardware -- they emit an operator prompt and
    block until acknowledged.

    is_default_state() returns None ("unknown -- no feedback"), and
    check_default_state() excludes manual components for that reason.
    """

    def __init__(self, label, backend=None, *, ctx=None, **kwargs):
        super().__init__(label, None, backend, **kwargs)
        self._ctx = ctx

    def bind_context(self, ctx):
        """Procedures get their RunContext at run time, not construction time."""
        self._ctx = ctx

    def elevate(self):
        self._prompt_flip(self.elevated_label)
        self._elevated = True

    def default(self):
        self._prompt_flip(self.default_label)
        self._elevated = False

    def _prompt_flip(self, target_label):
        msg = f"Manually set {self.label} ({self.description}) to: {target_label}"
        if self._ctx is not None:
            self._ctx.prompt(msg)
        else:
            logger.warning("No context bound for manual component %s; prompt skipped: %s",
                           self.label, msg)

    def is_default_state(self):
        return None   # unknown -- operator-controlled, no feedback


class SC:
    """Sensor Component: read-only device (pressure transducer)."""

    def __init__(self, label, reader, *, description="", unit="Torr", group=None, kind="sensor"):
        self.label = label
        self._reader = reader     # callable () -> float|None, or object with .read()
        self.description = description
        self.unit = unit
        self.group = group
        self.kind = kind

    def read(self):
        if callable(self._reader):
            return self._reader()
        return self._reader.read()

    def is_default_state(self):
        return True   # sensors have no actuation state

    def __repr__(self):
        return f"<{type(self).__name__} {self.label} unit={self.unit}>"
