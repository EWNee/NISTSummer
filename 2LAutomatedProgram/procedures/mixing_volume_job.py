"""The mixing-line volume measurement, expressed as a QUEUED JOB.

WHY THIS IS A JOB AND NOT ITS OWN THREAD. The measurement drives the same
relays as everything else in the app. When it ran on its own thread it had to
take hw.actuation_lock itself and REFUSE to start whenever automation held it
-- so the operator's only options were "run it now" or "come back later". As a
Job it goes into the same queue as an experiment: the engine runs it when the
hardware is free, one job at a time, and it can be lined up behind a running
recipe instead of babysat. There is now exactly one thing in the app that
actuates relays on a schedule (ProcedureEngine) and exactly one lock holder.

WHY IT EXPANDS INTO ITS APPENDICES. Job.steps is a flat, inspectable list
precisely so the Job Queue panel can show a job's sub-processes with their own
status and ETA (see procedures/jobs.py). Building the measurement out of real
appendix steps -- rather than one opaque "run the measurement" step -- means a
3-cycle run shows up in the queue as the fifteen-odd sub-processes it actually
is, each with a real time estimate, and the operator can watch which one is
running. It also means the sequence is defined ONCE, here, in the same terms
the rest of the app uses.

    per cycle:  D (evacuate chamber + line)
                H (purge manifold)            [FIRST CYCLE ONLY]
                G (fill to this cycle's target)
                E (run mixing line, then settle)
    at the end: an inline step that stores the factor and appends the CSV

HOW A MEASUREMENT COMES OUT OF STEPS THAT RETURN NOTHING TO EACH OTHER. The
appendices already return their numbers (D its achieved vacuum, G its settled
fill pressure, E its settled post-mix pressure), and ProcedureEngine now keeps
those on the RunContext (ctx.step_results, keyed by step id). So the inline
recorder steps below read the value the appendix actually measured instead of
re-reading SPT -- which matters: a re-read after Appendix G would be a later,
differently-settled number, and P_before/P_after is a ratio where both halves
have to be the settled readings the procedure itself took.

STEP NAMES MUST BE UNIQUE WITHIN A JOB. gui/job_queue_panel.py keys its live
step rows by step NAME, so three cycles' worth of "Evacuate Chamber with Mixing
Pump Lines" would collide and light up the wrong row. Every step here is named
with its cycle (and target, in a sweep), which is also what an operator wants
to read in the queue.
"""

from __future__ import annotations

from core import mixing_volume
from core.fill_test_runner import ABSOLUTE_PRESSURE_CEILING_TORR
from core.mixing_volume_runner import (
    MixingCycle,
    MixingVolumeCeilingBreach,
    MixingVolumeError,
    MixingVolumeResult,
    VacuumNotReached,
    record_result,
    resolve_active_fill_scheme,
)
from procedures.jobs import Job, StepSpec, appendix_step


class MixingVolumeRecorder:
    """Carries the measurement across the job's steps.

    The appendix steps do the physical work and know nothing about this; these
    methods are the inline steps between them, and they are the only place the
    numbers are interpreted. One recorder per job -- it accumulates that job's
    cycles and, at the end, writes the CSV and the persisted factor.
    """

    def __init__(self, config, *, cycle_fn=None, log_fn=None, csv_path=None,
                 store_path=None, persist=True, simulate=False):
        self.config = config
        self.result = MixingVolumeResult()
        self._cycle_fn = cycle_fn or (lambda c: None)
        self._log = log_fn or (lambda m: None)
        self._csv_path = csv_path
        self._store_path = store_path
        self._persist = persist
        self._simulate = simulate
        self._pending = {}          # cycle index -> readings gathered so far

    # -- inline steps --------------------------------------------------------
    def check_vacuum(self, hw, ctx, *, index, evac_step, threshold):
        """Gate on the vacuum Appendix D ACHIEVED, not the one it aimed at.

        Appendix D raises on its own if it misses the global threshold; this is
        for the operator's (possibly stricter) requirement, and for simulate
        mode where D short-circuits its wait and cannot fail. A partially-full
        line yields a plausible but wrong ratio -- the failure this whole
        measurement is built to make impossible -- so it stops the job."""
        out = ctx.step_results.get(evac_step.id) or {}
        vacuum = out.get("vacuum_torr")
        self._check_ceiling(vacuum)
        self._pending.setdefault(index, {})["vacuum"] = vacuum
        if index == 1:
            self.result.start_vacuum_torr = vacuum
        if self._simulate:
            ctx.log(f"[SIM] starting vacuum reported as {vacuum} Torr "
                    "(not gated -- simulate short-circuits the pumpdown wait).")
            return
        if vacuum is None:
            raise VacuumNotReached(
                "No SPT reading after the pumpdown -- cannot confirm the mixing "
                "line started empty, so the ratio would be meaningless.")
        if vacuum >= threshold:
            raise VacuumNotReached(
                f"Mixing line only reached {vacuum:g} Torr, at or above the "
                f"{threshold:g} Torr starting-vacuum limit. Gas left in the line "
                "makes the measured drop smaller than the true dead volume, so "
                "this run would report a plausible but wrong ratio.")
        ctx.log(f"Starting vacuum: {vacuum:g} Torr (limit {threshold:g} Torr).")

    def record_cycle(self, hw, ctx, *, index, at_target, target, fill_step,
                     mix_step, label):
        """Turn one cycle's fill/mix pair into a MixingCycle."""
        fill_out = ctx.step_results.get(fill_step.id) or {}
        mix_out = ctx.step_results.get(mix_step.id) or {}
        p_before = fill_out.get("final_pressure_torr")
        p_after = mix_out.get("settled_pressure_torr")
        self._check_ceiling(p_before)
        self._check_ceiling(p_after)
        if p_before is None:
            raise MixingVolumeError(
                "The fill step returned no chamber pressure -- without P_before "
                "there is nothing to compare P_after against.")

        cycle = MixingCycle(
            index=index, timestamp=mixing_volume.utc_timestamp(),
            target_torr=target, cycle_at_target=at_target,
            p_before_torr=p_before, p_after_torr=p_after,
            fill_scheme=self.result.fill_scheme,
            start_vacuum_torr=self._pending.get(index, {}).get("vacuum"))
        self.result.cycles.append(cycle)
        ratio = cycle.volume_ratio
        if ratio is None:
            self._log(f"{label}: P_before={p_before}, P_after={p_after} -- "
                      "no usable ratio from this pair (see core/mixing_volume.py).")
        else:
            self._log(
                f"{label}: P_before={p_before:.4g} Torr, "
                f"P_after={p_after:.4g} Torr, drop={cycle.delta_torr:.4g} Torr, "
                f"ratio={cycle.pressure_ratio:.4f}, "
                f"V_line/V_chamber={ratio:.4f}")
        self._cycle_fn(cycle)

    def identify_fill_scheme(self, hw, ctx):
        """First step of the job: record WHICH fill scheme the appendix-G steps
        will meter with. Reporting only -- Appendix G calls dose_to_pressure
        either way, so a wrong answer mislabels a row and cannot misfill."""
        scheme = resolve_active_fill_scheme()
        self.result.fill_scheme = scheme.name
        self.result.fill_scheme_source = scheme.source
        self._log(f"Fill path: {scheme.name} ({scheme.source}).")

    def finish(self, hw, ctx):
        """Last step: CSV, then the persisted factor."""
        self.result.stopped_reason = "complete"
        record_result(self.result, self.config, csv_path=self._csv_path,
                      store_path=self._store_path, persist=self._persist,
                      simulate=self._simulate, log_fn=self._log)

    # -- safety --------------------------------------------------------------
    def _check_ceiling(self, reading):
        """RAW reading only -- never a ratio, never a prediction."""
        if reading is not None and reading > ABSOLUTE_PRESSURE_CEILING_TORR:
            raise MixingVolumeCeilingBreach(
                f"SPT read {reading:g} Torr, above the "
                f"{ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr absolute ceiling. "
                "This is a hard fault, not a normal stop.")


def _inline(name, fn, **params) -> StepSpec:
    return StepSpec(kind="inline", ref=name, name=name, run=fn, params=params)


def build_mixing_volume_job(config, recorder, *, name=None) -> Job:
    """The measurement as a queueable Job. `recorder` accumulates the result;
    the caller keeps it to read the outcome when the job finishes."""
    cfg = config
    steps: list[StepSpec] = [
        _inline("Identify active fill scheme", recorder.identify_fill_scheme),
    ]

    threshold = cfg.start_vacuum_threshold_torr
    if threshold is None:
        threshold = _DEFAULT_VACUUM_THRESHOLD

    index = 0
    for target in cfg.targets:
        for at_target in range(1, cfg.cycles + 1):
            index += 1
            label = (f"Cycle {index}/{cfg.total_cycles}" if not cfg.is_sweep
                     else f"{target:g} Torr, cycle {at_target}/{cfg.cycles} "
                          f"({index}/{cfg.total_cycles})")

            evac = appendix_step("D", name=f"{label}: Evacuate chamber + mixing line")
            steps.append(evac)
            steps.append(_inline(f"{label}: Check starting vacuum",
                                 recorder.check_vacuum, index=index,
                                 evac_step=evac, threshold=threshold))

            # Appendix G already ends with its own manifold evacuation, so only
            # the first cycle faces a metering leg nothing in this run has
            # emptied. See core/mixing_volume_runner.py's module docstring.
            if index == 1:
                steps.append(appendix_step(
                    "H", name=f"{label}: Purge manifold (first cycle only)"))

            fill = appendix_step("G", name=f"{label}: Fill to {target:g} Torr",
                                 gas_valve=cfg.supply_valve,
                                 target_pressure_torr=target)
            steps.append(fill)

            mix = appendix_step(
                "E", name=f"{label}: Run mixing line "
                          f"({cfg.mix_duration_sec:g}s) + settle")
            steps.append(mix)

            steps.append(_inline(f"{label}: Record P_before / P_after",
                                 recorder.record_cycle, index=index,
                                 at_target=at_target, target=target,
                                 fill_step=fill, mix_step=mix, label=label))

    steps.append(_inline("Store factor + append CSV", recorder.finish))

    if name is None:
        target_text = (", ".join(f"{t:g}" for t in cfg.targets) + " Torr sweep"
                       if cfg.is_sweep else f"{cfg.target_pressure_torr:g} Torr")
        name = (f"Mixing volume: {cfg.supply_valve} @ {target_text}, "
                f"{cfg.total_cycles} cycle(s)")

    return Job(
        name=name, steps=steps,
        params={"supply_valve": cfg.supply_valve,
                "targets": list(cfg.targets),
                "cycles_per_target": cfg.cycles,
                "mix_duration_sec": cfg.mix_duration_sec},
        # The mixing duration is this test's, for this job only -- the engine
        # restores the base timings afterwards. Same mechanism the Recipe
        # Builder uses, rather than mutating the shared timings.
        timing_overrides={"run_mixing_line.mix_duration_sec": cfg.mix_duration_sec})


# Appendix D's own default, used when the operator hasn't demanded stricter.
_DEFAULT_VACUUM_THRESHOLD = 4.6
