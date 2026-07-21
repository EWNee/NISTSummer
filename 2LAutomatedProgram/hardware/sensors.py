"""SensorHub: wraps the three real pressure gauge classes from 2LManualProgram
and exposes them by name to the component layer.

The procedure doc only ever says "SPT" (static pressure transducer); which
physical gauge is authoritative for a given check isn't pinned down yet, so the
hub exposes all three (baritron, mensor, omega) and lets callers pick. The SPT
SC component (registry) calls read_primary(), which returns the first available
reading in a configured preference order.

Gauge classes are imported lazily so simulate-mode runs (and the components
smoke test) don't require pyserial / opencv / a camera to be installed.
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_PRESSURE_SENSORS_DIR = (
    Path(__file__).resolve().parent.parent.parent / "2LManualProgram" / "Pressure Sensors"
)


def _import_gauges():
    if str(_PRESSURE_SENSORS_DIR) not in sys.path:
        sys.path.insert(0, str(_PRESSURE_SENSORS_DIR))
    import baritronMensorClasses as g  # noqa: E402
    return g


# Default per-gauge construction parameters. Match the defaults control_gui.py
# uses in its SensorPanel config fields; override via SensorHub(config=...).
_DEFAULT_CONFIG = {
    "baritron": {"port_input": 3},
    "mensor": {"port": "COM1", "address": "*", "native_unit": "kpa"},
    "omega": {"camera_index": 1},
}

# Preference order when a caller asks for "the SPT reading" without naming a gauge.
_DEFAULT_PREFERENCE = ["mensor", "baritron", "omega"]


class SensorHub:
    """Lazily constructs and reads the three gauges. Thread-safe: each gauge's
    read is serialized behind its own lock (the underlying serial/camera I/O is
    not reentrant)."""

    def __init__(self, config=None, preference=None, simulate=False):
        self._config = {**_DEFAULT_CONFIG, **(config or {})}
        self._preference = preference or list(_DEFAULT_PREFERENCE)
        self._simulate = simulate
        self._gauges: dict[str, object] = {}
        self._locks: dict[str, threading.Lock] = {
            name: threading.Lock() for name in _DEFAULT_CONFIG
        }
        self._sim_values: dict[str, float] = {name: 760.0 for name in _DEFAULT_CONFIG}

    # -- simulate support ----------------------------------------------------
    def set_simulated_value(self, gauge, value):
        """Tests inject synthetic readings through here."""
        self._sim_values[gauge] = value

    # -- construction --------------------------------------------------------
    def _get_gauge(self, name):
        if name in self._gauges:
            return self._gauges[name]
        g = _import_gauges()
        params = self._config.get(name, {})
        if name == "baritron":
            gauge = g.BaratronGauge(**params)
        elif name == "mensor":
            gauge = g.MensorCPT6100Gauge(**params)
        elif name == "omega":
            gauge = g.OmegaGauge(**params)
        else:
            raise ValueError(f"Unknown gauge {name!r}")
        self._gauges[name] = gauge
        return gauge

    # -- reads ---------------------------------------------------------------
    def read(self, gauge_name) -> float | None:
        """Read a single named gauge in Torr. Returns None on failure."""
        if self._simulate:
            return self._sim_values.get(gauge_name)
        with self._locks[gauge_name]:
            try:
                gauge = self._get_gauge(gauge_name)
            except Exception as e:
                logger.error("Failed to construct gauge %s: %s", gauge_name, e)
                return None
            try:
                if gauge_name == "mensor":
                    return gauge.read_pressure_torr()
                return gauge.read_pressure()   # baritron & omega both return Torr
            except Exception as e:
                logger.error("Read error on gauge %s: %s", gauge_name, e)
                return None

    def read_primary(self, candidates=None) -> float | None:
        """Return the first successful reading among `candidates` (or the hub's
        default preference order). Used by the SPT SC component."""
        order = self._ordered(candidates)
        for name in order:
            value = self.read(name)
            if value is not None:
                return value
        return None

    def read_all(self, candidates=None) -> dict[str, float | None]:
        """Read every candidate gauge; returns {gauge_name: value|None}."""
        return {name: self.read(name) for name in self._ordered(candidates)}

    def _ordered(self, candidates):
        if not candidates:
            return list(self._preference)
        # keep the hub's preference order, filtered to the requested candidates
        pref = [n for n in self._preference if n in candidates]
        extra = [n for n in candidates if n not in pref]
        return pref + extra

    def release(self):
        for name, gauge in self._gauges.items():
            release = getattr(gauge, "release", None)
            if callable(release):
                try:
                    release()
                except Exception:
                    pass
        self._gauges.clear()
