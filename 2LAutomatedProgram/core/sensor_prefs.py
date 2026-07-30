"""Which physical gauge is authoritative for hw["SPT"] reads.

The procedure doc only ever says "SPT" (static pressure transducer); which of
the three real gauges (mensor, baritron, omega) backs it wasn't pinned down,
so hardware/sensors.py::SensorHub silently preferred mensor whenever it had a
reading. That meant a fill test (or anything else reading hw["SPT"]) was
quietly reading the Mensor even on a bench where the Baratron or OMEGA is the
one actually trusted -- this module makes that choice explicit and operator-set
instead.

Deliberately independent of core/relay_map.py's override file: this is a bench
preference (which real gauge to trust), not a ProcedureV3 Table 1 default, so
it must survive "Reset to Procedure Defaults" on the Relay Map tab.

DPT (dynamic pressure transducer) is NOT part of this choice -- it serves a
different purpose (AC-coupled ignition-shot capture, not a static reading) and
is wired up entirely separately (hardware/dpt.py).
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config" / "spt_gauge.yaml"

GAUGES = ("mensor", "baritron", "omega")
# Matches hardware/sensors.py's historical (hardcoded) preference order, so a
# fresh install with no override file behaves exactly as before this existed.
DEFAULT_GAUGE = "mensor"


def default_path() -> Path:
    return _DEFAULT_PATH


def load(path=None) -> str:
    """Return the selected gauge name. A missing, empty, corrupt, or invalid
    file all fall back to DEFAULT_GAUGE rather than raising -- this must never
    stop the program from starting."""
    path = Path(path) if path else _DEFAULT_PATH
    if not path.exists():
        return DEFAULT_GAUGE
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except Exception as e:
        logger.warning("Could not parse %s (%s); using %s.", path.name, e, DEFAULT_GAUGE)
        return DEFAULT_GAUGE
    gauge = raw.get("gauge") if isinstance(raw, dict) else None
    if gauge not in GAUGES:
        if gauge is not None:
            logger.warning("%s names unknown gauge %r; using %s.",
                           path.name, gauge, DEFAULT_GAUGE)
        return DEFAULT_GAUGE
    return gauge


def save(gauge: str, path=None) -> Path:
    if gauge not in GAUGES:
        raise ValueError(f"{gauge!r} is not one of {GAUGES}")
    path = Path(path) if path else _DEFAULT_PATH
    header = (
        "# Which physical gauge is authoritative for hw[\"SPT\"] reads, set from\n"
        "# the Relay Map tab's \"Working pressure sensor\" dropdown. DPT is a\n"
        "# separate sensor (dynamic, ignition-shot capture) and is not part of\n"
        "# this choice.\n"
    )
    path.write_text(header + yaml.safe_dump({"gauge": gauge}, sort_keys=False))
    return path


def clear(path=None) -> None:
    """Remove the override file (back to DEFAULT_GAUGE)."""
    path = Path(path) if path else _DEFAULT_PATH
    if path.exists():
        path.unlink()
