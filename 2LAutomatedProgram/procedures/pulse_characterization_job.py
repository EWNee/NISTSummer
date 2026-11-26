"""The pulse characterization test, expressed as a QUEUED JOB -- mirrors
procedures/fill_test_job.py exactly, for the same reason: this actuates the
same relays as everything else, so it has to queue behind (or ahead of)
automation instead of taking hw.actuation_lock on its own thread.

WHY THIS EXISTS SEPARATELY FROM THE FILL TEST JOB. A fill test drives a
CONTROLLER (compute_pulse/compute) toward a target; pulse characterization
drives a fixed, caller-given LIST of open times with no controller and no
target -- it exists to measure the thing a pulse-dose controller's Kp assumes
(that pressure rise per pulse scales with commanded open time), not to tune
one. Same three-phase shape as the fill test job (open valves / do the thing /
close valves + verify), plus chamber evacuation whenever it's needed.

WHY IT LOGS TO CSV. One run's samples belong in a growing table across every
run on this valve, not a one-off PNG -- see core/pulse_characterization_log.py.

WHY IT SOMETIMES EVACUATES, AND WHY MID-SWEEP NOT JUST AT THE END. This test
does not need to empty the chamber after every run -- gas left at a moderate
pressure is harmless and re-running another sweep on top of it is fine. But
repeated pulses stack up gas, and if the chamber gets left above
EVACUATE_ABOVE_TORR the NEXT thing run on this rig -- including the very next
trial of THIS sweep -- could start from an unexpectedly high pressure. A pulse
fired into an already-pressurized chamber does not measure the same thing this
sweep exists to characterize (delta-P from a consistent, low starting
baseline), so the threshold is checked at every point pressure could have
drifted above it: once before trial 1 ever fires (in case a previous run left
the chamber hot), and again after every single pulse for the rest of the
sweep -- not just once at the very end. Whenever it fires, it runs the real
Appendix D (evacuate_chamber_with_mixing_pump) -- the same procedure a human
would reach for -- rather than inventing a bespoke vent sequence, then keeps
going: crossing the trigger stops nothing, it just clears the chamber before
the next pulse.
"""

from __future__ import annotations

from core.context import AbortedProcedure
from core.fill_test_runner import (
    FillTestAborted,
    FillTestCeilingBreach,
    FillTestError,
    PulseCharacterizationResult,
    PulseCharacterizationRunner,
    require_test_valve,
)
from core.pulse_characterization_log import append_rows, csv_path, utc_timestamp
from procedures.appendix import evacuate_chamber_with_mixing_pump
from procedures.jobs import Job, StepSpec

# Above this, the NEXT pulse (or the next thing run on this rig) could start
# from an unexpectedly high pressure -- see the module docstring's WHY IT
# SOMETIMES EVACUATES.
EVACUATE_ABOVE_TORR = 200.0


class PulseCharacterizationJobRunner:
    """Holds one characterization run across the job's steps, same reason as
    FillTestJobRunner: the valves opened in step 1 must still be open for
    step 2 and are closed in step 3, so the phases share state. Also carries
    the CSV path and evacuation outcome back to the panel once the engine is
    done, so the GUI's end-of-run message can report both."""

    def __init__(self, config, *, plant=None, log_fn=None, sample_fn=None,
                 valve_state_fn=None, csv_path=None, skip_waits=False,
                 time_scale=1.0):
        self.config = config
        self.plant = plant
        self.result = None
        self.csv_path = None
        # How many times Appendix D actually ran this sweep -- 0 or more,
        # since the threshold is checked before trial 1 and after every pulse
        # after that (see the module docstring). Superseded the old boolean
        # `evacuated` now that more than one evacuation is possible in a
        # single run.
        self.evacuation_count = 0
        self.evacuation_error = None
        self._log = log_fn or (lambda m: None)
        self._sample_fn = sample_fn or (lambda p: None)
        self._valve_state_fn = valve_state_fn or (lambda t, on: None)
        # None -> core.pulse_characterization_log's real, on-disk default;
        # only ever overridden by tests, so a check run never touches the
        # operator's actual accumulated log.
        self._csv_path_override = csv_path
        # Real queued runs always pace against wall-clock time (defaults
        # match FillTestJobRunner, which doesn't expose these at all); tests
        # pass skip_waits=True / a time_scale the same way check_fill_control
        # already does for FillTestRunner directly.
        self._skip_waits = skip_waits
        self._time_scale = time_scale
        self._runner = None
        self._opened = False
        self._run_stamp = None

    # -- the steps -------------------------------------------------------------
    def prepare(self, hw, ctx):
        """Same opening moves as FillTestJobRunner.prepare(), plus a genuine
        pre-sweep pressure check: SPTV is opened first and nothing else has
        been touched yet, so hw["SPT"] reads whatever the chamber was
        actually left at (e.g. by a previous sweep) rather than a stale or
        assumed value. If that's already above EVACUATE_ABOVE_TORR, Appendix D
        clears it before trial 1 ever fires -- see the module docstring's WHY
        IT SOMETIMES EVACUATES. See its own docstring for why each step that
        can leave a valve open closes up on its own failure instead of
        relying on a later step."""
        cfg = self.config
        if cfg.supply_valve not in hw:
            raise FillTestError(f"No such supply valve: {cfg.supply_valve!r}")
        if not cfg.open_secs:
            raise FillTestError("No pulse durations to test.")
        require_test_valve(hw, cfg.flow_valve, cfg.supply_valve)

        self._runner = PulseCharacterizationRunner(
            hw, cfg, plant=self.plant, time_scale=self._time_scale,
            skip_waits=self._skip_waits, log_fn=self._log, narrate_fn=ctx.narrate,
            sample_fn=self._sample_fn, valve_state_fn=self._valve_state_fn,
            abort_check_fn=ctx.check_abort)
        self._run_stamp = utc_timestamp()

        n = len(cfg.open_secs) * max(1, cfg.repeats)
        ctx.narrate(f"Pulse characterization: {cfg.supply_valve} -> {cfg.flow_valve}, "
                    f"{n} pulse(s).")
        try:
            hw["SPTV"].open()
            self._opened = True
            ctx.check_abort()
            evacuated = self._evacuate_if_above_threshold(
                hw, ctx, self._runner.current_pressure(hw["SPT"]),
                phase="before trial 1")
            # _evacuate_if_above_threshold already leaves the system fully
            # ready to dose (SPTV/supply/GIV reopened, manifold refilled) when
            # it fires -- only do this normal open-sequence when it didn't.
            if not evacuated:
                ctx.check_abort()
                hw[cfg.supply_valve].open()
                ctx.sleep(cfg.manifold_fill_wait_sec)
                hw["GIV"].open()
        except AbortedProcedure:
            # Operator abort: stop touching hardware, full stop -- no
            # cleanup, no wait. See core.fill_test_runner's ABORT MEANS STOP.
            raise
        except BaseException:
            self._close_all(hw)
            raise

    def characterize(self, hw, ctx):
        """The part being measured: a fixed sequence of open-loop pulses
        through one selected branch only, driven ONE PULSE AT A TIME (via the runner's
        characterize_one_pulse(), not a single characterize_only() call for
        the whole sweep) so that a chamber pressure crossing
        EVACUATE_ABOVE_TORR gets handled by Appendix D BEFORE the next pulse
        fires -- see the module docstring's WHY IT SOMETIMES EVACUATES.
        Aborting or crossing the absolute ceiling still stop the sweep early,
        same as before; crossing the (much lower) evacuation trigger does not
        -- it just clears the chamber and the sweep keeps going.

        The CSV row(s) are written here, UNCONDITIONALLY, for every exit
        path without exception -- a run that ceiling-breached, was aborted,
        or even hit a completely unexpected failure (most notably Appendix D
        itself raising VacuumNotReachedError, or anything else, out of a
        mid-sweep evacuation) still measured whatever pulses it got to
        (across however many evacuations happened along the way), and that
        data is worth keeping regardless of how the sweep ended. Same
        cleanup rule as FillTestJobRunner.dose()."""
        valve, spt = hw[self.config.flow_valve], hw["SPT"]
        points = []
        elapsed = 0.0
        stopped_reason = "completed"
        error_message = ""
        # Set only for an exception none of the named cases below expect --
        # re-raised AS-IS after logging/cleanup, rather than being folded
        # into stopped_reason="error"'s generic FillTestError, so the engine
        # and the operator still see exactly what actually failed (e.g.
        # VacuumNotReachedError's own message, not a paraphrase of it).
        hard_failure = None
        try:
            for open_sec in self._runner.sequence():
                point = self._runner.characterize_one_pulse(valve, spt, open_sec, elapsed)
                points.append(point)
                self._sample_fn(point)
                elapsed += self._runner.cycle_sec(open_sec)
                # _evacuate_if_above_threshold is fully self-contained --
                # whenever it fires, it leaves the system ready to dose
                # again on its own, so there is nothing further to do here
                # either way.
                self._evacuate_if_above_threshold(
                    hw, ctx, point.pressure_after, phase="before the next pulse")
        except FillTestAborted:
            stopped_reason = "aborted"
        except AbortedProcedure:
            # The operator's real abort path (ctx.check_abort/ctx.sleep raise
            # this, not FillTestAborted -- that one only comes from the
            # runner's own request_abort(), which nothing in a queued job
            # calls). Handled the same as FillTestAborted: log what was
            # measured, then re-raise a fresh AbortedProcedure below.
            stopped_reason = "aborted"
        except FillTestCeilingBreach as e:
            stopped_reason = "ceiling_breach"
            error_message = str(e)
            self._log(f"PULSE CHARACTERIZATION HARD FAULT: {e}")
        except FillTestError as e:
            stopped_reason = "error"
            error_message = str(e)
            self._log(f"Pulse characterization stopped: {e}")
        except BaseException as e:
            # Most notably: Appendix D itself failing mid-evacuation
            # (VacuumNotReachedError) -- a real hardware/procedure fault,
            # not a normal stop. Whatever pulses were measured before this
            # are still real data -- logged below like every other exit
            # path -- and the original exception propagates unchanged after
            # that, so this is a hard fault to the engine either way.
            stopped_reason = "error"
            error_message = str(e) or type(e).__name__
            hard_failure = e
            self._log(f"Pulse characterization: unexpected failure mid-sweep "
                      f"({type(e).__name__}: {e}) -- logging the "
                      f"{len(points)} pulse(s) measured before it, then "
                      f"closing up.")

        self.result = PulseCharacterizationResult(
            points=points, stopped_reason=stopped_reason, error_message=error_message)
        r = self.result
        self._log_csv(r)
        self._log(
            f"Pulse characterization finished: {r.stopped_reason}, "
            f"{len(r.points)} pulse(s) measured, {self.evacuation_count} "
            f"evacuation(s). CSV: {self.csv_path}")

        if hard_failure is not None:
            self._close_all(hw)
            raise hard_failure
        if r.stopped_reason == "ceiling_breach":
            self._close_all(hw)
            raise FillTestError(r.error_message or "Absolute pressure ceiling breached.")
        if r.stopped_reason == "aborted":
            # Operator abort: stop touching hardware, full stop -- no
            # cleanup, no wait. See core.fill_test_runner's ABORT MEANS STOP.
            raise AbortedProcedure()

    def finish(self, hw, ctx):
        self._close_all(hw)

    def verify(self, hw, ctx):
        ctx.log("Pulse characterization: valves returned to default state.")

    # -- helpers ----------------------------------------------------------
    def _evacuate_if_above_threshold(self, hw, ctx, pressure, *, phase) -> bool:
        """Threshold-compare-and-evacuate, shared by the pre-sweep check (run
        once, in prepare(), before trial 1) and the per-trial check (run in
        characterize(), after every pulse) -- see the module docstring's WHY
        IT SOMETIMES EVACUATES. Runs the real Appendix D
        (procedures/appendix/evacuate_chamber_with_mixing_pump.py) exactly
        the way an operator would from the Procedures tab -- same module,
        same run(hw, ctx) call add_gas_reactants.py uses to reach Appendix H
        at the end of its own sequence. Returns whether it actually ran.

        EVERY RELAY THIS RUN HAS ACTIVATED MUST BE DE-ENERGIZED FIRST --
        the selected flow valve, GIV, the supply valve, and SPTV, no exceptions, not just the supply
        valve. This is the same discipline add_gas_reactants.py (Appendix G)
        follows before it reaches Appendix H at the end of its own sequence:
        it explicitly closes GIV, the supply valve and SPTV first, THEN calls
        evacuate_manifold.run(hw, ctx) -- an appendix subprocess is meant to
        take over from a known, fully de-energized baseline it establishes
        itself, not from whatever configuration the calling code happened to
        be mid-sequence in. Concretely here: Appendix D pulls vacuum on the
        chamber/manifold but never touches the supply valve -- it isn't one
        of the valves it manages -- so leaving it open means VP spends the
        whole hold fighting a live gas feed and the reading can never
        actually settle (in the worst case `wait_until_below` just times out
        and Appendix D raises VacuumNotReachedError). The flow valve is normally already
        closed by the time this is called (characterize_one_pulse's own
        _pulse_dose leaves it that way), but it's included anyway rather than
        assumed -- closing an already-closed relay is a no-op. Uses
        hw.close_many() for a concurrent close (see its own docstring): these
        are motor-ball valves with a real travel-time wait each, and there's
        no reason to stack four of them serially before an evacuation can
        even start.

        FULLY SELF-CONTAINED. Appendix D closes every valve it touches
        (including GIV and SPTV) as part of its own cleanup, so once it
        returns this reopens SPTV, then the supply valve, waits
        manifold_fill_wait_sec the same way prepare() does, then opens GIV --
        restoring exactly the "ready to dose" state prepare() establishes.
        Callers therefore don't need to do anything extra when this returns
        True; prepare() only needs its OWN open-sequence when this returns
        False, i.e. nothing was touched.

        Raises straight through on failure (VacuumNotReachedError or
        anything else) -- with every relay already de-energized at that
        point; callers still close up on their way out, which is a no-op
        given that, and let it propagate to the engine like any other failed
        step."""
        if pressure is None or pressure <= EVACUATE_ABOVE_TORR:
            return False
        cfg = self.config
        ctx.narrate(
            f"Pulse characterization: chamber at {pressure:.1f} Torr, above "
            f"{EVACUATE_ABOVE_TORR:g} Torr -- de-energizing every relay this "
            f"run activated and running Appendix D {phase}.")
        hw.close_many((cfg.flow_valve, "GIV", cfg.supply_valve, "SPTV"),
                      log_fn=lambda m: self._log(f"{m} before evacuation {phase}"))
        try:
            outcome = evacuate_chamber_with_mixing_pump.run(hw, ctx)
        except Exception as e:
            self.evacuation_error = str(e)
            self._log(f"Pulse characterization: Appendix D evacuation FAILED: {e}")
            raise
        self.evacuation_count += 1
        self._log(f"Pulse characterization: chamber evacuated to "
                  f"{outcome.get('vacuum_torr')} Torr via Appendix D "
                  f"(evacuation #{self.evacuation_count}, {phase}).")
        hw["SPTV"].open()
        hw[cfg.supply_valve].open()
        ctx.sleep(cfg.manifold_fill_wait_sec)
        hw["GIV"].open()
        return True

    def _log_csv(self, result):
        cfg = self.config
        n_durations = len(cfg.open_secs) or 1
        rows = [
            {
                "timestamp": self._run_stamp,
                "run_label": f"{cfg.supply_valve} via {cfg.flow_valve}",
                "supply_valve": cfg.supply_valve,
                "flow_valve": cfg.flow_valve,
                "trial_index": i,
                "repeat_index": i // n_durations,
                "open_sec": p.open_sec,
                "settle_sec": cfg.settle_sec,
                "pressure_before_torr": p.pressure_before,
                "pressure_after_torr": p.pressure_after,
                "delta_torr": p.delta_torr,
            }
            for i, p in enumerate(result.points)
        ]
        if not rows:
            return
        try:
            self.csv_path = append_rows(rows, path=self._csv_path_override)
        except OSError as e:
            self._log(f"Pulse characterization: could not write CSV log: {e}")

    def _close_all(self, hw):
        """CONCURRENT close (see Hardware.close_many) -- SPTV/GIV/the supply
        valve are all motor-ball valves with a real travel-time wait each;
        closing them one at a time would stack that wait, which is exactly
        what made aborting mid-run feel like it wasn't working (the manual
        panel doesn't unlock until this returns)."""
        if not self._opened:
            return
        hw.close_many((self.config.flow_valve, "GIV", self.config.supply_valve, "SPTV"),
                     log_fn=lambda m: self._log(f"{m} after pulse characterization"))


def _inline(name, fn, *, leaves_valves_open=False) -> StepSpec:
    return StepSpec(kind="inline", ref=name, name=name, run=fn,
                    skip_default_state_check_on_failure=leaves_valves_open)


def build_pulse_characterization_job(config, job_runner, *, name=None) -> Job:
    """The pulse characterization as a queueable Job. `job_runner` is the
    PulseCharacterizationJobRunner that carries state between the steps and
    holds the result/CSV path/evacuation outcome afterwards."""
    cfg = config
    n = len(cfg.open_secs) * max(1, cfg.repeats)
    steps = [
        _inline(f"Pulse characterization: open {cfg.supply_valve} + SPTV/GIV, "
                f"fill manifold (evacuating first if the chamber is already "
                f"above {EVACUATE_ABOVE_TORR:g} Torr)",
                job_runner.prepare, leaves_valves_open=True),
        _inline(f"Pulse characterization: {n} pulse(s) via {cfg.flow_valve}, evacuating "
                f"(Appendix D) between trials whenever the chamber goes "
                f"above {EVACUATE_ABOVE_TORR:g} Torr",
                job_runner.characterize, leaves_valves_open=True),
        _inline("Pulse characterization: close valves", job_runner.finish,
                leaves_valves_open=True),
        _inline("Pulse characterization: verify default state", job_runner.verify),
    ]
    if name is None:
        name = f"Pulse characterization: {cfg.supply_valve} via {cfg.flow_valve} ({n} pulses)"
    return Job(name=name, steps=steps,
               params={"supply_valve": cfg.supply_valve, "flow_valve": cfg.flow_valve,
                       "pulses": n})
