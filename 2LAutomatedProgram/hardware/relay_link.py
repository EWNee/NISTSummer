"""Relay backends for the component layer.

RelayBackend wraps the battle-tested relay control code from
2LManualProgram/GUI/control_gui.py (control_relay + persistent sockets +
_relay_lock) -- we do NOT reimplement the Modbus protocol. control_gui.py is
imported lazily so that SimulatedRelayBackend (and therefore the entire
procedure layer in simulate mode) works with no PySide6 / no hardware installed.

Relay numbering: components.yaml and control_gui.RELAY_LABELS number relays
1-32. control_relay() uses 0-31 (channel_in). The conversion happens here, in
one place.
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# control_gui.py lives in the sibling manual-program tree. Same sys.path.insert
# convention control_gui.py itself uses to reach baritronMensorClasses.py.
_MANUAL_GUI = Path(__file__).resolve().parent.parent.parent / "2LManualProgram" / "GUI"


def _import_control_gui():
    if str(_MANUAL_GUI) not in sys.path:
        sys.path.insert(0, str(_MANUAL_GUI))
    import control_gui  # noqa: E402  (lazy, intentional)
    return control_gui


class RelayBackend:
    """Real relay backend. Delegates to control_gui.control_relay over Modbus TCP."""

    def __init__(self):
        self._cg = _import_control_gui()

    def set(self, relay_num_1_32: int, on: bool) -> bool:
        """Actuate relay (1-32). Returns True on module acknowledgement.

        A REAL bool, and the ONLY thing a falsy one may mean here is "the
        module was asked to confirm and did not". Everything downstream treats
        it that way -- AC._note_write drops the component out of the flow
        model, ActuationController paints solid yellow and latches
        UNREACHABLE -- so a backend that returned falsy for any other reason
        (no ack channel, a forgotten `return`) would condemn a perfectly good
        write to "position unknown" until the next successful one.

        control_relay is honest about exactly that distinction: it returns
        `len(response) > 0` (2LManualProgram/GUI/control_gui.py, a real bool)
        and RAISES when the module cannot be reached at all. The bool() is a
        type guard, not a repair -- this program does not own control_gui.py,
        and a non-bool truthy leaking out of it must not become the ack that
        clears UNREACHABLE by accident. If it ever starts returning None, that
        is a bug to fix upstream, not to paper over here: guessing "acked" for
        an unknown return is the one direction this must never fail in.
        """
        channel_in = relay_num_1_32 - 1     # 1-32 -> 0-31
        action = "ON" if on else "OFF"
        return bool(self._cg.control_relay(channel_in=channel_in,
                                           control_action=action))

    def close(self):
        self._cg.close_relay_connections()


class SimulatedRelayBackend:
    """In-memory relay backend for simulate/soft-test runs. No sockets, no Qt.

    Records the last commanded state of every relay so tests can assert on it.
    """

    def __init__(self):
        self._state: dict[int, bool] = {}
        self._lock = threading.Lock()

    def set(self, relay_num_1_32: int, on: bool) -> bool:
        with self._lock:
            self._state[relay_num_1_32] = on
        logger.debug("[SIM] relay %d -> %s", relay_num_1_32, "ON" if on else "OFF")
        return True

    def get(self, relay_num_1_32: int) -> bool:
        with self._lock:
            return self._state.get(relay_num_1_32, False)

    def close(self):
        pass
