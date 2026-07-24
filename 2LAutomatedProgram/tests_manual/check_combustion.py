"""Headless checks for core/combustion.py against the lab's stoichiometry model.

    python -m tests_manual.check_combustion

No hardware, no Qt. Verifies the gamma-based partial-pressure formula the
Equivalence Sweep tab relies on.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core.combustion import (  # noqa: E402
    FuelChoice,
    GammaTable,
    build_grid,
    compute_grid_point,
)


def _approx(a, b, tol=1e-3):
    assert abs(a - b) <= tol, f"{a} != {b} (tol {tol})"


def main():
    gt = GammaTable.load()

    # methane gamma from the table
    _approx(gt.gamma("METHANE"), 2.0)
    _approx(gt.gamma("PROPANE"), 5.0)

    # methane + air (XO2ox=0.21), phi=1, no water -> 9.5% fuel (textbook)
    gp = compute_grid_point(phi=1.0, total_pressure_torr=760.0,
                            fuels=[FuelChoice("V2", "METHANE", 1.0)],
                            x_o2_ox=0.21, x_h2o_ox=0.0, gamma_table=gt)
    _approx(gp.valve_pressures["V2"] / 760.0, 0.095, tol=0.001)
    o2, n2 = gp.valve_pressures["V5"], gp.valve_pressures["V6"]
    _approx(o2 / (o2 + n2), 0.21, tol=1e-6)                       # non-fuel O2 frac == XO2ox
    _approx(sum(gp.valve_pressures.values()) + gp.water_pressure_torr, 760.0, tol=1e-6)

    # independent recompute of the raw formula (phi=1.3, 3% water)
    X, gamma, phi, xo2, xh2o, P = 1.0, 2.0, 1.3, 0.21, 0.03, 600.0
    gxs = X * gamma
    amt = {"fuel": X * phi, "O2": gxs, "N2": (1 / xo2 - 1) * gxs}
    a_h2o = gxs * (1 / xo2) * xh2o / (1 - xh2o)
    tot = sum(amt.values()) + a_h2o
    gp2 = compute_grid_point(phi=phi, total_pressure_torr=P,
                             fuels=[FuelChoice("V2", "METHANE", 1.0)],
                             x_o2_ox=xo2, x_h2o_ox=xh2o, gamma_table=gt)
    _approx(gp2.valve_pressures["V2"], amt["fuel"] / tot * P, tol=1e-6)
    _approx(gp2.valve_pressures["V5"], amt["O2"] / tot * P, tol=1e-6)
    _approx(gp2.valve_pressures["V6"], amt["N2"] / tot * P, tol=1e-6)
    _approx(gp2.water_pressure_torr, a_h2o / tot * P, tol=1e-6)
    # water is XH2Oox of the wet-oxidizer (O2+N2+H2O) stream
    wet = gp2.valve_pressures["V5"] + gp2.valve_pressures["V6"] + gp2.water_pressure_torr
    _approx(gp2.water_pressure_torr / wet, 0.03, tol=1e-9)

    # 50/50 methane+propane blend -> gammaXsum 3.5
    gp3 = compute_grid_point(phi=1.0, total_pressure_torr=760.0,
                             fuels=[FuelChoice("V2", "METHANE", 0.5),
                                    FuelChoice("V1", "PROPANE", 0.5)],
                             x_o2_ox=0.21, x_h2o_ox=0.0, gamma_table=gt)
    gxs3 = 0.5 * 2 + 0.5 * 5
    tot3 = 1.0 + gxs3 / 0.21
    _approx(gp3.valve_pressures["V5"], gxs3 / tot3 * 760.0, tol=1e-6)

    # fuel fractions must sum to 1
    try:
        compute_grid_point(phi=1.0, total_pressure_torr=760.0,
                           fuels=[FuelChoice("V2", "METHANE", 0.5),
                                  FuelChoice("V1", "PROPANE", 0.4)],
                           x_o2_ox=0.21, x_h2o_ox=0.0, gamma_table=gt)
        raise AssertionError("expected a sum!=1 rejection")
    except ValueError:
        pass

    # grid dims incl. single-value pressure axis
    grid = build_grid(phi_range=(0.7, 1.3, 4), pressure_range=(500, 500, 1),
                      fuels=[FuelChoice("V2", "METHANE", 1.0)],
                      x_o2_ox=0.21, x_h2o_ox=0.0, gamma_table=gt)
    assert len(grid) == 4, len(grid)

    print("OK -- gamma-based stoichiometry matches expected values.")


if __name__ == "__main__":
    main()
