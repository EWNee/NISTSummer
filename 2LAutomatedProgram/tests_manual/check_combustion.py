"""Headless checks for core/combustion.py against known combustion values.

    python -m tests_manual.check_combustion

No hardware, no Qt. Verifies the equivalence-ratio stoichiometry that the
Equivalence Sweep tab relies on.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core.combustion import (  # noqa: E402
    GasesConfig,
    blended_fuel_demand,
    blended_o2_fraction,
    build_grid,
    compute_grid_point,
    o2_demand,
)


def _approx(a, b, tol=1e-3):
    assert abs(a - b) <= tol, f"{a} != {b} (tol {tol})"


def main():
    g = GasesConfig.load()

    # O2 demands
    _approx(o2_demand(g.species["CH4"]), 2.0)
    _approx(o2_demand(g.species["CO2"]), 0.0)

    # methane-air phi=1 -> 9.5% fuel (textbook stoichiometric)
    gp = compute_grid_point(phi=1.0, total_pressure_torr=760.0,
                            fuel_components={"V2": 1.0}, ox_components={"V4": 1.0},
                            water_mole_fraction=0.0, gases=g)
    _approx(gp.valve_pressures["V2"] / 760.0, 0.095, tol=0.001)
    _approx(sum(gp.valve_pressures.values()) + gp.water_pressure_torr, 760.0, tol=1e-6)

    # methane-O2 phi=1 -> fuel fraction 1/3
    gp2 = compute_grid_point(phi=1.0, total_pressure_torr=760.0,
                             fuel_components={"V2": 1.0}, ox_components={"V5": 1.0},
                             water_mole_fraction=0.0, gases=g)
    _approx(gp2.valve_pressures["V2"] / 760.0, 1.0 / 3.0, tol=0.001)

    # rich phi=2 doubles fuel:O2 vs phi=1
    o2f = g.valve_o2_fraction("V4")
    r1 = gp.valve_pressures["V2"] / (gp.valve_pressures["V4"] * o2f)
    gp3 = compute_grid_point(phi=2.0, total_pressure_torr=760.0,
                             fuel_components={"V2": 1.0}, ox_components={"V4": 1.0},
                             water_mole_fraction=0.0, gases=g)
    r2 = gp3.valve_pressures["V2"] / (gp3.valve_pressures["V4"] * o2f)
    _approx(r2 / r1, 2.0, tol=1e-6)

    # water mole fraction respected + total conserved
    gp4 = compute_grid_point(phi=1.0, total_pressure_torr=1000.0,
                             fuel_components={"V2": 1.0}, ox_components={"V4": 1.0},
                             water_mole_fraction=0.1, gases=g)
    _approx(gp4.water_pressure_torr, 100.0, tol=1e-6)
    _approx(sum(gp4.valve_pressures.values()) + gp4.water_pressure_torr, 1000.0, tol=1e-6)

    # fuel blend demand: 50/50 R1(assume propane, D=5) + CH4(D=2) = 3.5
    g2 = GasesConfig.load()
    g2.supply_valves["V1"] = {"R1": 1.0}
    _approx(blended_fuel_demand({"V1": 0.5, "V2": 0.5}, g2), 3.5, tol=1e-9)

    # custom 3-gas oxidizer O2:N2:CO2 = 30:50:20 -> y_O2 = 0.30
    _approx(blended_o2_fraction({"V5": 30, "V6": 50, "V1": 20}, GasesConfig.load()),
            0.30, tol=1e-9)

    # grid dimensions
    grid = build_grid(phi_range=(0.6, 1.4, 5), pressure_range=(400, 760, 4),
                      fuel_components={"V2": 1.0}, ox_components={"V4": 1.0},
                      water_mole_fraction=0.0, gases=g)
    assert len(grid) == 20, len(grid)

    print("OK -- combustion stoichiometry matches expected values.")


if __name__ == "__main__":
    main()
