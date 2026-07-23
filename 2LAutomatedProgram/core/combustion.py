"""Combustion stoichiometry for the equivalence-ratio x total-pressure sweep.

Turns a sweep spec -- fuel blend, oxidizer/diluent mix, water mole fraction,
and target (phi, total pressure) -- into the per-valve partial pressures the
recipe system fills the chamber to (RecipeParams.gas_targets +
liquid_target_pressure_torr). All chemistry data is read from config/gases.yaml
(see GasesConfig), never hardcoded, so re-plumbing a bottle or fixing an R1/R2/R3
formula is a config edit.

Model
-----
Equivalence ratio is defined relative to O2:
    phi = (fuel/O2)_actual / (fuel/O2)_stoich = D * (n_fuel / n_O2)
where D is the fuel blend's stoichiometric O2 demand (mol O2 per mol fuel).

The mixture is fuel + an "oxidizer/diluent stream" + water. The stream is any
configured combination of valves (pure O2, air, O2+N2, O2+CO2, ...) with an
overall O2 mole fraction y_O2; scaling the stream so it supplies exactly n_O2
pins every diluent along with it. With water as a fixed mole fraction w of the
total, and working in partial pressures (Torr, ideal gas so P ~ moles):

    P_water  = w * P_total
    P_rest   = P_total - P_water                       # fuel + stream
    P_O2     = P_rest / (phi/D + 1/y_O2)                # solve fuel+stream = P_rest
    P_fuel   = (phi/D) * P_O2
    P_stream = P_O2 / y_O2

Each fuel valve gets P_fuel split by its blend proportion; each stream valve
gets P_stream split by its proportion. Sanity check baked into the tests:
CH4 + air at phi=1 -> 9.5% fuel, the textbook stoichiometric methane-air value.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "gases.yaml"


def o2_demand(formula: dict) -> float:
    """Stoichiometric O2 per mole of a species, complete combustion to CO2+H2O:
    demand = C + H/4 - O/2. Non-fuels come out <= 0."""
    return formula.get("C", 0) + formula.get("H", 0) / 4.0 - formula.get("O", 0) / 2.0


@dataclass
class GasesConfig:
    species: dict            # name -> {element: count}
    supply_valves: dict      # valve -> {species: mole_fraction}
    liquid: dict             # {species: mole_fraction}
    display_names: dict      # valve -> friendly label (optional; falls back to species list)

    @classmethod
    def load(cls, path=_CONFIG_PATH) -> "GasesConfig":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        return cls(
            species=data.get("species", {}),
            supply_valves=data.get("supply_valves", {}),
            liquid=data.get("liquid", {}),
            display_names=data.get("display_names", {}),
        )

    def valve_display(self, valve: str) -> str:
        """Friendly label for a valve's contents -- the configured display_name
        if set, else the species list (e.g. 'O2/N2')."""
        if valve in self.display_names:
            return str(self.display_names[valve])
        comp = self.supply_valves.get(valve, {})
        return "/".join(comp.keys()) if comp else valve

    # -- per-valve properties ------------------------------------------------
    def valve_o2_demand(self, valve: str) -> float:
        """O2 demand of what `valve` delivers (mole-fraction-weighted over its
        species). > 0 means it carries fuel."""
        comp = self.supply_valves[valve]
        return sum(frac * o2_demand(self.species.get(sp, {}))
                   for sp, frac in comp.items())

    def valve_o2_fraction(self, valve: str) -> float:
        """Mole fraction of O2 in what `valve` delivers."""
        return self.supply_valves[valve].get("O2", 0.0)

    def is_fuel_valve(self, valve: str) -> bool:
        return self.valve_o2_demand(valve) > 1e-9

    def fuel_valves(self) -> list:
        return [v for v in self.supply_valves if self.is_fuel_valve(v)]

    def oxidizer_valves(self) -> list:
        """Valves that carry no fuel (pure oxidizer and/or diluent)."""
        return [v for v in self.supply_valves if not self.is_fuel_valve(v)]

    def species_formula_str(self, name: str) -> str:
        f = self.species.get(name, {})
        return "".join(f"{el}{n if n != 1 else ''}" for el, n in f.items()) or name


def _normalize(components: dict) -> dict:
    """Proportions -> mole fractions summing to 1. Ignores non-positive entries."""
    clean = {k: float(v) for k, v in components.items() if float(v) > 0}
    total = sum(clean.values())
    if total <= 0:
        raise ValueError("At least one component must have a positive proportion.")
    return {k: v / total for k, v in clean.items()}


def blended_fuel_demand(fuel_components: dict, gases: GasesConfig) -> float:
    """O2 demand of a (possibly blended) fuel. fuel_components: valve -> proportion."""
    fractions = _normalize(fuel_components)
    demand = sum(frac * gases.valve_o2_demand(v) for v, frac in fractions.items())
    if demand <= 0:
        raise ValueError("Selected fuel valves carry no fuel (O2 demand <= 0). "
                         "Check config/gases.yaml formulas / valve compositions.")
    return demand


def blended_o2_fraction(ox_components: dict, gases: GasesConfig) -> float:
    """Overall O2 mole fraction of the oxidizer/diluent stream.
    ox_components: valve -> proportion."""
    fractions = _normalize(ox_components)
    y_o2 = sum(frac * gases.valve_o2_fraction(v) for v, frac in fractions.items())
    if y_o2 <= 0:
        raise ValueError("Oxidizer/diluent mix contains no O2 -- nothing to burn "
                         "against. Include an O2-bearing valve (O2 or air).")
    return y_o2


@dataclass
class GridPoint:
    phi: float
    total_pressure_torr: float
    valve_pressures: dict     # valve -> partial pressure (Torr), fuel + stream
    water_pressure_torr: float

    def gas_targets(self) -> list:
        """RecipeParams.gas_targets form, smallest partial pressure first
        (ProcedureV2 fills gases smallest -> largest partial pressure)."""
        items = sorted(self.valve_pressures.items(), key=lambda kv: kv[1])
        return [{"gas_valve": v, "target_pressure_torr": round(p, 4)}
                for v, p in items if p > 0]


def compute_grid_point(*, phi, total_pressure_torr, fuel_components, ox_components,
                       water_mole_fraction, gases: GasesConfig) -> GridPoint:
    """Partial pressures for one (phi, total pressure) point. See module docstring
    for the derivation."""
    if phi <= 0:
        raise ValueError("Equivalence ratio must be > 0.")
    if total_pressure_torr <= 0:
        raise ValueError("Total pressure must be > 0.")
    if not (0.0 <= water_mole_fraction < 1.0):
        raise ValueError("Water mole fraction must be in [0, 1).")

    fuel_fracs = _normalize(fuel_components)
    ox_fracs = _normalize(ox_components)
    overlap = set(fuel_fracs) & set(ox_fracs)
    if overlap:
        raise ValueError(f"Valve(s) {sorted(overlap)} used as both fuel and "
                         f"oxidizer/diluent -- pick one role each.")

    D = blended_fuel_demand(fuel_components, gases)
    y_o2 = blended_o2_fraction(ox_components, gases)

    p_water = water_mole_fraction * total_pressure_torr
    p_rest = total_pressure_torr - p_water
    p_o2 = p_rest / (phi / D + 1.0 / y_o2)
    p_fuel_total = (phi / D) * p_o2
    p_stream_total = p_o2 / y_o2

    valve_pressures = {}
    for v, frac in fuel_fracs.items():
        valve_pressures[v] = p_fuel_total * frac
    for v, frac in ox_fracs.items():
        valve_pressures[v] = p_stream_total * frac

    return GridPoint(
        phi=phi,
        total_pressure_torr=total_pressure_torr,
        valve_pressures=valve_pressures,
        water_pressure_torr=p_water,
    )


def linspace(lo: float, hi: float, steps: int) -> list:
    """Inclusive evenly-spaced values. steps<=1 (or lo==hi) yields a single point."""
    if steps <= 1 or lo == hi:
        return [float(lo)]
    return [lo + (hi - lo) * i / (steps - 1) for i in range(steps)]


def build_grid(*, phi_range, pressure_range, fuel_components, ox_components,
               water_mole_fraction, gases: GasesConfig) -> list:
    """Full 2D sweep. phi_range / pressure_range are (lo, hi, steps) tuples.
    Returns GridPoints ordered by phi then pressure."""
    phis = linspace(*phi_range)
    pressures = linspace(*pressure_range)
    points = []
    for phi in phis:
        for p in pressures:
            points.append(compute_grid_point(
                phi=phi, total_pressure_torr=p,
                fuel_components=fuel_components, ox_components=ox_components,
                water_mole_fraction=water_mole_fraction, gases=gases))
    return points
