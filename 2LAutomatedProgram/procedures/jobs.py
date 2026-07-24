"""Job / step model and recipe -> job construction.

A Job is a named sequence of Steps that the engine runs in order. A Step is
either:
  - an appendix step   (kind="appendix", ref=<letter>, params=...)
  - a master-phase step (kind="phase",   ref=<phase module name>, params=...)

master_phases/*.py expand into appendix steps at build time, so the engine only
ever executes appendix entries plus a few inline phase actions. Keeping the Job
as a flat, inspectable list is what lets the Job Queue panel show every
subprocess with its own status and ETA.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from procedures.appendix_map import APPENDIX_MAP

_job_ids = itertools.count(1)
_step_ids = itertools.count(1)


@dataclass
class StepSpec:
    kind: str                       # "appendix" | "phase" | "inline"
    ref: str                        # appendix letter, phase name, or inline label
    name: str = ""
    params: dict = field(default_factory=dict)
    skip_default_state_check_on_failure: bool = False
    run: object = None              # callable(hw, ctx, **params); set for inline/phase
    id: int = field(default_factory=lambda: next(_step_ids))

    def estimate_sec(self, timings) -> float:
        if self.kind == "appendix":
            return APPENDIX_MAP[self.ref].estimate_sec(timings)
        return 0.0


@dataclass
class Job:
    name: str
    steps: list = field(default_factory=list)
    id: int = field(default_factory=lambda: next(_job_ids))
    params: dict = field(default_factory=dict)
    timing_overrides: dict = field(default_factory=dict)   # flat "section.key" -> value;
                                                              # see core.context.merge_timings

    def estimate_sec(self, timings) -> float:
        return sum(s.estimate_sec(timings) for s in self.steps)


def appendix_step(letter, name=None, **params) -> StepSpec:
    entry = APPENDIX_MAP[letter]
    return StepSpec(
        kind="appendix",
        ref=letter,
        name=name or entry.name,
        params=params,
        skip_default_state_check_on_failure=entry.skip_default_state_check_on_failure,
    )


@dataclass
class RecipeParams:
    """User-configured experiment parameters (from the Recipe Builder)."""
    gas_targets: list = field(default_factory=list)   # [{"gas_valve": "V6", "target_pressure_torr": 50.0}, ...]
    liquid_target_pressure_torr: float = None
    capacitor_voltage_kv: float = None
    capacitor_capacitance_uf: float = None
    num_trials: int = 1
    fuel_line_swaps: list = field(default_factory=list)   # e.g. ["R1", "R2"] -> Appendix J
    timing_overrides: dict = field(default_factory=dict)
    # Ignition energy the run targets, and where it came from (set by the
    # Equivalence Sweep from the ignition-energy lookup table; None for
    # manually-energy'd Recipe Builder runs). capacitor_voltage_kv /
    # capacitor_capacitance_uf are the setpoint that delivers >= this energy.
    target_ignition_energy_mj: float = None
    ignition_energy_source: str = ""   # provenance string, e.g. "empirical (interpolated)"

    @property
    def spark_energy_j(self):
        """Stored energy 1/2 C V^2, in joules (C in Farads, V in volts)."""
        if self.capacitor_voltage_kv is None or self.capacitor_capacitance_uf is None:
            return None
        c_farad = self.capacitor_capacitance_uf * 1e-6
        v_volt = self.capacitor_voltage_kv * 1e3
        return 0.5 * c_farad * v_volt ** 2

    def as_recipe_dict(self):
        return {
            "gas_targets": self.gas_targets,
            "liquid_target_pressure_torr": self.liquid_target_pressure_torr,
            "capacitor_voltage_kv": self.capacitor_voltage_kv,
            "capacitor_capacitance_uf": self.capacitor_capacitance_uf,
            "spark_energy_j": self.spark_energy_j,
            "target_ignition_energy_mj": self.target_ignition_energy_mj,
            "ignition_energy_source": self.ignition_energy_source,
            "num_trials": self.num_trials,
        }


def build_experiment_job(params: RecipeParams, *, name=None) -> Job:
    """Compose Filling Chamber -> Ignition/Post-Ignition (xN trials) into a flat
    Job. Startup Sequence, Clean System (Appendix P), and Hand Clean Chamber
    (Appendix Q) are each their own standalone subprocess (see
    gui/subprocess_library_panel.py) -- queue them separately, in whatever
    order the run needs, instead of bundling them here. There's little enough
    to an "end sequence" (just a default-state check the engine already runs
    after every step, plus Clean System) that it isn't worth keeping as its
    own master phase -- Appendix P covers it directly.

    Master phases are imported here (not at module top) to avoid a circular
    import (phases build StepSpecs from this module)."""
    from procedures.master_phases import filling_chamber, ignition_post_ignition

    steps: list[StepSpec] = []
    steps += filling_chamber.build_steps(params)

    # One ignition/post-ignition block per trial.
    for trial in range(max(1, params.num_trials)):
        steps += ignition_post_ignition.build_steps(params, trial=trial)

    job = Job(name=name or "Experiment", steps=steps, params=params.as_recipe_dict(),
             timing_overrides=params.timing_overrides)
    return job
