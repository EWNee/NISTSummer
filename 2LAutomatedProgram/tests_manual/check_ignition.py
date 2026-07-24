"""Headless checks for core/ignition.py (ignition-energy lookup + setpoint solver).

    python -m tests_manual.check_ignition

No hardware, no Qt. Verifies the energy math, interpolation/extrapolation,
provenance, the round-up safety guarantee (delivered >= target), and the
measurement write-path the future minimum-ignition test will use.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core.ignition import (  # noqa: E402
    IgnitionEnergyTable,
    canonical_fuel_key,
    energy_mj,
    voltage_for_energy_kv,
)

_TABLE = _ROOT / "config" / "ignition_energy.json"


def _approx(a, b, tol=1e-6):
    assert abs(a - b) <= tol, f"{a} != {b}"


def main():
    # energy <-> voltage (E_mJ = 500*C*V^2)
    _approx(energy_mj(1.0, 10.0), 50000.0)
    _approx(voltage_for_energy_kv(1.0, energy_mj(1.0, 7.3)), 7.3)

    # canonical fuel keys
    assert canonical_fuel_key({"METHANE": 1.0}) == "METHANE"
    assert canonical_fuel_key({"PROPANE": 0.4, "METHANE": 0.6}) == "METHANE:0.600+PROPANE:0.400"

    t = IgnitionEnergyTable.load(_TABLE)
    C = {"fuel": "METHANE", "phi": 1.0, "total_pressure_torr": 760.0,
         "x_o2_ox": 0.21, "x_h2o_ox": 0.0}

    # exact / interpolated / extrapolated / default
    assert t.lookup(C).method == "exact"
    assert t.lookup({**C, "total_pressure_torr": 570.0}).method == "interpolated"
    assert t.lookup({**C, "total_pressure_torr": 1500.0}).method == "extrapolated"
    nodata = t.lookup({**C, "fuel": "PROPANE"})
    assert nodata.method == "default" and "default" in nodata.provenance

    # setpoint: delivered >= target (round up), voltage within max, feasibility flagged
    for target in [0.05, 0.3, 5.0, 500.0, energy_mj(0.01, 10.0)]:
        sp = t.recommend_setpoint(target)
        assert sp.feasible and sp.delivered_energy_mj >= target - 1e-9
        assert sp.voltage_kv <= t.voltage_max_kv + 1e-9
    over = t.recommend_setpoint(energy_mj(1.0, 15.0) * 2)   # beyond the whole bank
    assert not over.feasible

    # write-path (what the future minimum-ignition test calls): appends an
    # 'empirical', timestamped record; original seeds are left intact.
    with tempfile.TemporaryDirectory() as d:
        scratch = Path(d) / "ign.json"
        shutil.copy(_TABLE, scratch)
        tw = IgnitionEnergyTable.load(scratch)
        n_original = sum(1 for r in tw.records if r.source == "original")
        rec = tw.record_measurement({**C, "total_pressure_torr": 600.0},
                                    energy_mj=0.42, note="MIE test")
        assert rec.source == "empirical" and rec.timestamp
        reloaded = IgnitionEnergyTable.load(scratch)   # persisted to disk
        assert sum(1 for r in reloaded.records if r.source == "original") == n_original
        res = reloaded.lookup({**C, "total_pressure_torr": 600.0})
        assert "empirical" in res.provenance
        _approx(res.energy_mj, 0.42)

    print("OK -- ignition energy lookup, setpoint round-up, and write-path verified.")


if __name__ == "__main__":
    main()
