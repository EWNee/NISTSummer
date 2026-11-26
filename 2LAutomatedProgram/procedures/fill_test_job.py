"""The Fill Testing tab's control-scheme test, expressed as a QUEUED JOB.

WHY THIS IS A JOB. Same reason as procedures/mixing_volume_job.py: the fill
test actuates the same relays as everything else, so when it ran on its own
thread it had to take hw.actuation_lock and REFUSE whenever automation held it
-- and, symmetrically, ProcedureEngine had to refuse to start a job whenever
the Fill Testing tab held the hardware. Two schedulers, two lock holders, and
an operator arbitrating between them by hand. As a Job it simply queues: the
engine runs it when the hardware is free.

WHY ITS STEPS ARE INLINE, NOT APPENDICES. The mixing-volume job expands into
real appendix steps because it IS a sequence of appendices. This one is not:
it deliberately reproduces Appendix G's valve sequence around a SWAPPABLE
dosing loop, which is the entire point of the tab (see core/fill_test_runner.py
-- it exists so a scheme can be compared before becoming dose_to_pressure's
body). So the three phases are inline steps, and the queue shows them as the
three things that actually happen:

    1. Open SPTV + the supply valve, wait for the manifold, open GIV
    2. Dose to target through the selected gas-flow valve using the scheme under test
    3. Close everything and report

THE DOSING STEP REUSES THE LOCK-FREE SEAM. Step 2 calls FillTestRunner.
dose_only(), the same entry point core.sensing.dose_to_pressure uses -- which
already exists precisely because the engine holds the non-reentrant actuation
lock for the whole job, so anything running inside a step must not take it
again. That keeps the absolute pressure ceiling (checked against the RAW
reading), valve-closed-on-every-exit-path, and abort responsiveness, with the
PWM/pulse actuation math still existing exactly once.

WHAT THE TAB KEEPS. Live samples still stream to the chart: the runner's
sample_fn/valve_state_fn/pressure_sample_fn callbacks are wired the same way,
they just fire from the engine's worker thread instead of a thread this panel
owned. The Qt side already marshals them.
"""

from __future__ import annotations

from core.context import AbortedProcedure
from core.fill_test_runner import FillTestError, FillTestRunner, require_test_valve
from procedures.jobs import Job, StepSpec


class FillTestJobRunner:
    """Holds one fill test across the job's three steps.

    The valves opened in step 1 must still be open for step 2 and are closed in
    step 3, so the phases share state -- that is what this object is for. It
    also carries the result back to the panel once the engine is done.
    """

    def __init__(self, config, controller, *, plant=None, log_fn=None,
                 sample_fn=None, valve_state_fn=None, pressure_sample_fn=None):
        self.config = config
        self.controller = controller
        self.plant = plant
        self.result = None
        self._log = log_fn or (lambda m: None)
        self._sample_fn = sample_fn or (lambda s: None)
        self._valve_state_fn = valve_state_fn or (lambda t, on: None)
        self._pressure_sample_fn = pressure_sample_fn or (lambda t, p: None)
        self._runner = None
        self._opened = False

    # -- the three steps -----------------------------------------------------
    def prepare(self, hw, ctx):
        """Appendix G's opening moves, reproduced (not called): SPTV, the
        supply valve, wait for the manifold to fill, then GIV.

        On a genuine FAILURE this closes what it opened before re-raising --
        when the runner owned the whole sequence a single `finally` covered
        that; split across steps, a failed step stops the job and the later
        "close valves" step never runs, so each step that can leave a valve
        open is responsible for its own cleanup. An operator ABORT is
        different and deliberately excluded from that cleanup -- see
        core.fill_test_runner's module docstring, ABORT MEANS STOP: closing
        motor-ball valves costs real travel time (config/timings.yaml), and
        the whole point of Abort is the operator gets the hardware back
        instantly, not after automation tidies up first. ctx.check_abort()
        between the two opens below means a still-pending valve open never
        fires once the operator has already hit Abort -- SPTV's own open
        already checked abort going in, and ctx.sleep() checks again before
        GIV, so this is the one gap that needed an explicit check."""
        cfg = self.config
        if cfg.supply_valve not in hw:
            raise FillTestError(f"No such supply valve: {cfg.supply_valve!r}")
        if cfg.target_pressure_torr <= 0:
            raise FillTestError("Target pressure must be > 0.")
        require_test_valve(hw, cfg.flow_valve, cfg.supply_valve)

        self._runner = FillTestRunner(
            hw, cfg, self.controller, plant=self.plant,
            log_fn=self._log, narrate_fn=ctx.narrate,
            sample_fn=self._sample_fn, valve_state_fn=self._valve_state_fn,
            pressure_sample_fn=self._pressure_sample_fn,
            # The engine owns aborting. abort_check_fn's contract is "RAISES if
            # the run should stop", which is exactly ctx.check_abort -- so an
            # abort from the Job Queue panel propagates as the same
            # AbortedProcedure every other step raises.
            abort_check_fn=ctx.check_abort)

        ctx.narrate(f"Fill test: {cfg.supply_valve} -> "
                    f"{cfg.target_pressure_torr:g} Torr via {cfg.flow_valve} "
                    f"({self.controller.name}).")
        try:
            hw["SPTV"].open()
            ctx.check_abort()
            hw[cfg.supply_valve].open()
            self._opened = True
            ctx.sleep(cfg.manifold_fill_wait_sec)
            hw["GIV"].open()
        except AbortedProcedure:
            raise
        except BaseException:
            self._close_all(hw)
            raise

    def dose(self, hw, ctx):
        """The closed loop through one selected branch.

        Same cleanup rule as prepare(): a ceiling breach or a genuine error
        stops the job, so this step must not rely on the close-valves step
        running afterwards. An operator abort (dose_only() returns with
        stopped_reason == "aborted" for both this runner's own abort and the
        engine's ctx-level one -- see core.fill_test_runner) does NOT clean
        up -- see the ABORT MEANS STOP note there."""
        try:
            self.result = self._runner.dose_only(hw[self.config.flow_valve], hw["SPT"])
        except AbortedProcedure:
            raise
        except BaseException:
            self._close_all(hw)
            raise
        r = self.result
        self._log(
            f"Fill test finished: {r.stopped_reason}, final "
            f"{r.final_pressure_torr} Torr, peak {r.peak_pressure_torr}, "
            f"overshoot {r.overshoot_torr}.")
        if r.stopped_reason == "ceiling_breach":
            # Surface it as a step failure so the engine stops the job and the
            # operator has to acknowledge, rather than letting the job report
            # "complete". Hardware is closed first -- a hard fault is the last
            # place to leave a supply valve open waiting on a dialog.
            self._close_all(hw)
            raise FillTestError(r.error_message or "Absolute pressure ceiling breached.")
        if r.stopped_reason == "aborted":
            raise AbortedProcedure()

    def finish(self, hw, ctx):
        """Close what step 1 opened, each independently -- one failure must not
        leave the others open. This is the NORMAL path; the failure paths above
        close up on their own, because a stopped job never reaches this step."""
        self._close_all(hw)

    def verify(self, hw, ctx):
        """Deliberately does nothing. Its value is the default-state check the
        engine runs BEFORE it: this is the step that fails if the fill test
        left a valve open."""
        ctx.log("Fill test: valves returned to default state.")

    def _close_all(self, hw):
        """CONCURRENT close (see Hardware.close_many) -- SPTV/GIV/the supply
        valve are all motor-ball valves with a real travel-time wait each;
        closing them one at a time would stack that wait, which is exactly
        what made aborting mid-run feel like it wasn't working (the manual
        panel doesn't unlock until this returns)."""
        if not self._opened:
            return
        hw.close_many((self.config.flow_valve, "GIV", self.config.supply_valve, "SPTV"),
                     log_fn=lambda m: self._log(f"{m} after fill test"))


def _inline(name, fn, *, leaves_valves_open=False) -> StepSpec:
    """`leaves_valves_open` sets the engine's skip_default_state_check flag.

    ProcedureEngine checks default state before AND after every step and pauses
    for the operator on a violation. Steps 1 and 2 here open SPTV / the supply
    valve / GIV deliberately and hold them open across the step boundary --
    that is the fill sequence, not a fault -- so without this the engine would
    stop and ask about a violation the job itself just created, on every run.
    The FINAL step does not get the flag: after it, default state is a real
    invariant worth checking."""
    return StepSpec(kind="inline", ref=name, name=name, run=fn,
                    skip_default_state_check_on_failure=leaves_valves_open)


def build_fill_test_job(config, controller, job_runner, *, name=None) -> Job:
    """The fill test as a queueable Job. `job_runner` is the FillTestJobRunner
    that carries state between the steps and holds the result afterwards."""
    cfg = config
    steps = [
        _inline(f"Fill test: open {cfg.supply_valve} + SPTV/GIV, fill manifold",
                job_runner.prepare, leaves_valves_open=True),
        _inline(f"Fill test: dose to {cfg.target_pressure_torr:g} Torr "
                f"via {cfg.flow_valve} ({controller.name})", job_runner.dose,
                leaves_valves_open=True),
        # The close step ALSO skips the gate: the flag covers a step's before
        # AND after check, and before this one runs the valves are still
        # legitimately open. The invariant is not dropped, just moved -- the
        # no-op step after it carries no flag, so the engine's own pre-step
        # check is what verifies everything really did return to default.
        _inline("Fill test: close valves", job_runner.finish,
                leaves_valves_open=True),
        _inline("Fill test: verify default state", job_runner.verify),
    ]
    if name is None:
        name = (f"Fill test: {cfg.supply_valve} -> "
                f"{cfg.target_pressure_torr:g} Torr via {cfg.flow_valve} ({controller.name})")
    return Job(name=name, steps=steps,
               params={"supply_valve": cfg.supply_valve,
                       "flow_valve": cfg.flow_valve,
                       "target_pressure_torr": cfg.target_pressure_torr,
                       "scheme": controller.name})
