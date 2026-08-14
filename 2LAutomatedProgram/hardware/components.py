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

    @property
    def is_elevated(self) -> bool:
        return self._elevated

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

    def _send(self, elevate: bool) -> bool:
        """Write the relay only -- no travel-time wait. Returns the backend's
        module-acknowledgement bool; raises if the write itself failed (module
        unreachable), same failure surface elevate()/default() have always
        had. Split out from elevate()/default() so a caller (the manual
        panel) can tell "still talking to the module" apart from "now waiting
        out travel time" instead of treating the whole actuation as one
        opaque busy window."""
        ok = self._backend.set(self.relay_num, elevate)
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
