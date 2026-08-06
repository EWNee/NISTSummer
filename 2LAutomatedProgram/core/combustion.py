"""Combustion stoichiometry for the equivalence-ratio x total-pressure sweep.

Turns a sweep spec -- a fuel blend (each fuel on a supply valve, with a mole
fraction), an oxidizer O2 fraction, a water mole fraction, and a target
(phi, total pressure) -- into the per-valve partial pressures the recipe system
fills the chamber to (RecipeParams.gas_targets + liquid_target_pressure_torr).

Gamma (the stoichiometric O2 demand per mole of a fuel) is looked up per fuel
from config/fuels_gamma.csv (GammaTable), so adding a fuel or fixing a value is
a table edit -- no code change.

Formula (as specified by the lab)
---------------------------------
For fuel reactants j with mole fractions X[j] (summing to 1) and gammas g[j]:

    gammaXsum = sum_j X[j] * g[j]

Relative molar amounts of every species:

    fuel j :  X[j] * phi
    O2     :  gammaXsum
    N2     :  (1/XO2ox - 1) * gammaXsum
    H2O    :  gammaXsum * (1/XO2ox) * XH2Oox / (1 - XH2Oox)

where
    XO2ox  = O2 mole fraction of the oxidizer (0.21 for air)
    XH2Oox = water mole fraction of the wet-oxidizer stream (O2 + N2 + H2O)

Partial pressure of each species = (its amount / sum of all amounts) x P_total.
Fuels dose on their assigned valves; O2 and N2 dose on whichever valves hold the
"oxidizer_o2" / "oxidizer_n2" roles (V5 / V6 by default), H2O as liquid (LIPV).

Sanity check baked into the tests: a single fuel at phi=1 with XO2ox=0.21 and no
water gives fuel mole fraction gammaXsum-dependent -- for methane (gamma 2) that
is 9.5%, the textbook stoichiometric methane-air value.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

# FALLBACK valve assignments, used only when no Hardware registry is available
# (headless math checks, doctests). The real answer comes from component roles:
#   hw.by_role("fuel")            -> which valves can carry a fuel
#   hw.role_holder("oxidizer_o2") -> where O2 doses
#   hw.role_holder("oxidizer_n2") -> where N2 doses
#   hw.role_holder("oxidizer_air") -> where straight air doses (single-valve mode)
# so that reassigning a valve in the GUI's Relay Map tab changes the sweep too.
# (Water doses as liquid via LIPV -> RecipeParams.liquid_target_pressure_torr.)
#
# These defaults match ProcedureV3's Table 1: V1 is CO2-only now, so it is NOT a
# fuel valve; CH4 (V2) plus the R1-R3 reactant lines (V7/V8/V3) are.
DEFAULT_FUEL_VALVES = ["V2", "V3", "V7", "V8"]
DEFAULT_O2_VALVE = "V5"
DEFAULT_N2_VALVE = "V6"
DEFAULT_AIR_VALVE = "V4"

# Standard dry-air O2 mole fraction, used when the "straight air" oxidizer
# mode is selected instead of a specific N2/O2 fill.
AIR_O2_FRACTION = 0.20946


def fuel_valves(hw=None):
    """Valves that can carry a fuel, from component roles when hw is given."""
    if hw is None:
        return list(DEFAULT_FUEL_VALVES)
    return hw.by_role("fuel") or list(DEFAULT_FUEL_VALVES)


def o2_valve(hw=None):
    if hw is None:
        return DEFAULT_O2_VALVE
    return hw.role_holder("oxidizer_o2") or DEFAULT_O2_VALVE


def n2_valve(hw=None):
    if hw is None:
        return DEFAULT_N2_VALVE
    return hw.role_holder("oxidizer_n2") or DEFAULT_N2_VALVE


def air_valve(hw=None):
    if hw is None:
        return DEFAULT_AIR_VALVE
    return hw.role_holder("oxidizer_air") or DEFAULT_AIR_VALVE

_GAMMA_CSV = Path(__file__).resolve().parent.parent / "config" / "fuels_gamma.csv"


@dataclass
class FuelEntry:
    name: str
    chemical_name: str = ""
    numH: float = 0.0
    numF: float = 0.0
    gamma: float = 0.0
    mw: float = 0.0


class GammaTable:
    """Fuel-name -> gamma (and formula/MW) lookup, loaded from a CSV so it can be
    edited/extended from the GUI later."""

    COLUMNS = ["name", "chemical_name", "numH", "numF", "gamma", "MW"]

    def __init__(self, entries):
        self._entries = {e.name: e for e in entries}

    @classmethod
    def load(cls, path=_GAMMA_CSV) -> "GammaTable":
        entries = []
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                name = (row.get("name") or "").strip()
                if not name:
                    continue
                entries.append(FuelEntry(
                    name=name,
                    chemical_name=(row.get("chemical_name") or "").strip(),
                    numH=_num(row.get("numH")),
                    numF=_num(row.get("numF")),
                    gamma=_num(row.get("gamma")),
                    mw=_num(row.get("MW")),
                ))
        if not entries:
            raise ValueError(f"No fuel rows found in {path}.")
        return cls(entries)

    def names(self):
        return list(self._entries.keys())

    def entries(self):
        """FuelEntry list in file order (for the GUI editor)."""
        return list(self._entries.values())

    def get(self, name) -> FuelEntry:
        try:
            return self._entries[name]
        except KeyError:
            raise KeyError(f"Fuel {name!r} is not in the gamma table "
                           f"(config/fuels_gamma.csv).")

    def gamma(self, name) -> float:
        return self.get(name).gamma


def write_gamma_csv(path, rows):
    """Write a gamma table CSV from `rows` (iterable of dicts keyed by
    GammaTable.COLUMNS). Used by the GUI editor. Overwrites `path`."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=GammaTable.COLUMNS)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in GammaTable.COLUMNS})


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


@dataclass
class FuelChoice:
    valve: str          # e.g. "V1"
    fuel_name: str      # a name in the gamma table
    mole_fraction: float  # X[j]; the active choices' fractions sum to 1


@dataclass
class GridPoint:
    phi: float
    total_pressure_torr: float
    valve_pressures: dict            # valve -> partial pressure (fuels + O2/N2)
    water_pressure_torr: float
    labels: dict = field(default_factory=dict)   # valve -> display label (fuel name / "O2" / "N2")

    def gas_targets(self) -> list:
        """RecipeParams.gas_targets form, smallest partial pressure first
        (ProcedureV3 fills gases smallest -> largest partial pressure)."""
        items = sorted(self.valve_pressures.items(), key=lambda kv: kv[1])
        return [{"gas_valve": v, "target_pressure_torr": round(p, 4)}
                for v, p in items if p > 0]


def _validate_fuels(fuels):
    active = [f for f in fuels if f.mole_fraction > 0]
    if not active:
        raise ValueError("Select at least one fuel with a mole fraction > 0.")
    valves = [f.valve for f in active]
    if len(set(valves)) != len(valves):
        raise ValueError("Each fuel valve can carry only one fuel.")
    total = sum(f.mole_fraction for f in active)
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"Fuel mole fractions must sum to 1.00 (got {total:.4f}).")
    return active


def compute_grid_point(*, phi, total_pressure_torr, fuels, x_o2_ox,
                       x_h2o_ox, gamma_table: GammaTable,
                       o2_valve=None, n2_valve=None, air_valve=None) -> GridPoint:
    """Partial pressures for one (phi, total pressure) point. See module docstring.

    o2_valve / n2_valve default to the fallbacks above; callers with a Hardware
    registry should pass the role holders so a remapped bench is honored.

    air_valve: when given (straight-air oxidizer mode), the combined O2+N2
    amount doses on this single valve instead of split across o2_valve/
    n2_valve -- x_o2_ox should be AIR_O2_FRACTION in that case (the GUI pins
    it there and disables the O2/N2 fields)."""
    o2_v = o2_valve or DEFAULT_O2_VALVE
    n2_v = n2_valve or DEFAULT_N2_VALVE
    if phi <= 0:
        raise ValueError("Equivalence ratio must be > 0.")
    if total_pressure_torr <= 0:
        raise ValueError("Total pressure must be > 0.")
    if not (0.0 < x_o2_ox <= 1.0):
        raise ValueError("Oxidizer O2 mole fraction must be in (0, 1].")
    if not (0.0 <= x_h2o_ox < 1.0):
        raise ValueError("Water mole fraction must be in [0, 1).")

    active = _validate_fuels(fuels)
    gamma_x_sum = sum(f.mole_fraction * gamma_table.gamma(f.fuel_name) for f in active)
    if gamma_x_sum <= 0:
        raise ValueError("Selected fuels have zero total O2 demand (all gamma = 0); "
                         "nothing to burn.")

    # relative molar amounts
    amounts = {}          # valve -> amount
    labels = {}
    for f in active:
        amounts[f.valve] = f.mole_fraction * phi
        labels[f.valve] = f.fuel_name

    a_o2 = gamma_x_sum
    a_n2 = (1.0 / x_o2_ox - 1.0) * gamma_x_sum
    a_h2o = (gamma_x_sum * (1.0 / x_o2_ox) * x_h2o_ox / (1.0 - x_h2o_ox)
             if x_h2o_ox > 0 else 0.0)

    if air_valve:
        amounts[air_valve] = amounts.get(air_valve, 0.0) + a_o2 + a_n2
        labels[air_valve] = "Air"
    else:
        amounts[o2_v] = amounts.get(o2_v, 0.0) + a_o2
        labels[o2_v] = "O2"
        amounts[n2_v] = amounts.get(n2_v, 0.0) + a_n2
        labels[n2_v] = "N2"

    total = sum(amounts.values()) + a_h2o
    scale = total_pressure_torr / total

    valve_pressures = {v: a * scale for v, a in amounts.items()}
    return GridPoint(
        phi=phi,
        total_pressure_torr=total_pressure_torr,
        valve_pressures=valve_pressures,
        water_pressure_torr=a_h2o * scale,
        labels=labels,
    )


def linspace(lo: float, hi: float, steps: int) -> list:
    """Inclusive evenly-spaced values. steps<=1 (or lo==hi) yields a single point."""
    if steps <= 1 or lo == hi:
        return [float(lo)]
    return [lo + (hi - lo) * i / (steps - 1) for i in range(steps)]


def build_grid(*, phi_range, pressure_range, fuels, x_o2_ox, x_h2o_ox,
               gamma_table: GammaTable, o2_valve=None, n2_valve=None,
               air_valve=None) -> list:
    """Full 2D sweep. phi_range / pressure_range are (lo, hi, steps) tuples;
    a single value is just steps=1. Returns GridPoints ordered by phi then pressure."""
    points = []
    for phi in linspace(*phi_range):
        for p in linspace(*pressure_range):
            points.append(compute_grid_point(
                phi=phi, total_pressure_torr=p, fuels=fuels,
                x_o2_ox=x_o2_ox, x_h2o_ox=x_h2o_ox, gamma_table=gamma_table,
                o2_valve=o2_valve, n2_valve=n2_valve, air_valve=air_valve))
    return points
