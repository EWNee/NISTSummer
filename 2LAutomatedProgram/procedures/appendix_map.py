"""The appendix letter -> function lookup table.

THIS FILE (plus the ordering lists inside master_phases/*.py) is the ENTIRE
relettering/reordering seam for a future procedure revision. Appendix modules
are named for what they do, never for their current letter; if V3 reletters or
reorders the appendices, edit the `letter` keys / master-phase sequences here
and nowhere else -- no files get renamed, no procedure bodies change.

Each entry:
    letter    - current appendix letter in the procedure doc (for display/lookup)
    name      - human-readable title
    run       - the run(hw, ctx, **params) callable
    skip_default_state_check_on_failure - True only where a non-default state is
                expected/allowed (Appendix O, which intentionally leaves valves
                exercised). ProcedureV2 also granted this to Appendix C; V3
                dropped that exemption, so C now halts like everything else.
    estimate_sec - rough duration estimate from timings, for the Job Queue ETA.

V3 NOTE: Appendix J ("Additional Fuel Reactants") is GONE. It existed only to
drive the manual MV1/MV2 flips that shared the CO2 and CH4 lines with R1/R2;
V3 gives R1/R2 their own valves (V7/V8), so there is nothing to swap. The
letters K-R are unchanged -- V3 leaves the gap rather than reletter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from procedures.appendix import (
    add_gas_reactants,
    add_liquid_reactants,
    air_flush_chamber,
    change_capacitor_bank,
    check_solenoid_actuation,
    check_vp_mp_function,
    clean_system,
    evacuate_and_fill_reactant_lines,
    evacuate_chamber_with_mixing_pump,
    evacuate_manifold,
    hand_clean_chamber,
    post_ignition_purge_chamber,
    purge_liquid_line,
    request_user_inputs,
    run_mixing_line,
    vacuum_test,
    vacuum_vent_chamber,
)


@dataclass
class AppendixEntry:
    letter: str
    name: str
    module: object
    skip_default_state_check_on_failure: bool = False
    estimate_fn: Callable[[dict], float] = None   # (timings) -> seconds
    param_hint: str = ""   # e.g. "gas_valve=V6,target_pressure_torr=50" -- "" means no params needed

    @property
    def run(self):
        return self.module.run

    @property
    def requires_params(self) -> bool:
        return bool(self.param_hint)

    def estimate_sec(self, timings) -> float:
        if self.estimate_fn is None:
            return 0.0
        try:
            return float(self.estimate_fn(timings))
        except Exception:
            return 0.0


def _sum(*keys):
    """Build an estimate_fn that sums the named timing values from a section."""
    section, fields = keys[0], keys[1:]

    def fn(timings):
        sec = timings.get(section, {})
        return sum(sec.get(f, 0) for f in fields)

    return fn


# Keyed by CURRENT appendix letter. Reletter here for V3.
APPENDIX_MAP: dict[str, AppendixEntry] = {
    "A": AppendixEntry("A", "Air Flush Chamber", air_flush_chamber,
                       estimate_fn=_sum("air_flush_chamber", "flush_duration_sec",
                                        "vrv_relief_duration_sec")),
    "B": AppendixEntry("B", "Vacuum Test", vacuum_test,
                       estimate_fn=_sum("vacuum_test", "leak_check_duration_sec",
                                        "vrv_relief_duration_sec")),
    # V3 removed V2's "DO NOT HALT PROGRAM IF DEFAULT STATE CHECK FAILS" note
    # from this appendix, so it no longer gets the exemption.
    "C": AppendixEntry("C", "Post-Ignition Purge Chamber", post_ignition_purge_chamber,
                       estimate_fn=_sum("post_ignition_purge_chamber", "pvv_settle_sec",
                                        "n2_purge_sec", "air_purge_sec")),
    "D": AppendixEntry("D", "Evacuate Chamber with Mixing Pump Lines",
                       evacuate_chamber_with_mixing_pump,
                       estimate_fn=_sum("evacuate_chamber_with_mixing_pump",
                                        "mp32_settle_sec", "vrv_relief_duration_sec")),
    "E": AppendixEntry("E", "Run Mixing Line", run_mixing_line,
                       estimate_fn=_sum("run_mixing_line", "mix_duration_sec")),
    "F": AppendixEntry("F", "Add Liquid Reactants", add_liquid_reactants,
                       param_hint="target_pressure_torr=<Torr>"),
    "G": AppendixEntry("G", "Add Gas Reactants", add_gas_reactants,
                       estimate_fn=_sum("add_gas_reactants", "manifold_fill_wait_sec"),
                       param_hint="gas_valve=V1..V8,target_pressure_torr=<Torr>,flow_valve=MFGV"),
    "H": AppendixEntry("H", "Evacuate Manifold", evacuate_manifold,
                       estimate_fn=_sum("evacuate_manifold", "mvv_evac_sec",
                                        "vrv_relief_duration_sec")),
    "I": AppendixEntry("I", "Change Capacitor Bank", change_capacitor_bank),
    # No "J" -- removed in V3, see the module docstring.
    "K": AppendixEntry("K", "Request User Inputs", request_user_inputs),
    "L": AppendixEntry("L", "Evacuate and Fill Reactant Lines",
                       evacuate_and_fill_reactant_lines,
                       estimate_fn=_sum("evacuate_and_fill_reactant_lines",
                                        "evac_settle_sec", "vrv_relief_duration_sec"),
                       param_hint="gas_valve=V1..V8"),
    "M": AppendixEntry("M", "Purge Liquid Line", purge_liquid_line,
                       estimate_fn=_sum("purge_liquid_line", "purge_settle_sec",
                                        "vrv_relief_duration_sec")),
    "N": AppendixEntry("N", "Check VP/MP Function", check_vp_mp_function),
    "O": AppendixEntry("O", "Check Solenoid Actuation", check_solenoid_actuation,
                       skip_default_state_check_on_failure=True),
    "P": AppendixEntry("P", "Clean System", clean_system,
                       estimate_fn=_sum("clean_system", "deep_pumpdown_sec")),
    "Q": AppendixEntry("Q", "Hand Clean Chamber", hand_clean_chamber),
    "R": AppendixEntry("R", "Vacuum Vent Chamber", vacuum_vent_chamber,
                       estimate_fn=_sum("vacuum_vent_chamber", "evac_duration_sec",
                                        "vrv_relief_duration_sec")),
}


def by_letter(letter: str) -> AppendixEntry:
    return APPENDIX_MAP[letter.upper()]


def by_name(name: str) -> AppendixEntry:
    """Look up by module name (e.g. 'vacuum_test') -- used by the CLI runner."""
    for entry in APPENDIX_MAP.values():
        if entry.module.__name__.rsplit(".", 1)[-1] == name:
            return entry
    raise KeyError(f"No appendix module named {name!r}.")
