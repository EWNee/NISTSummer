"""Runs one fill-to-pressure test: the hardware sequence from Appendix G ("Add
Gas Reactants"), with the dosing step driven by a swappable FillController
instead of the naive dose_to_pressure fill.

WHAT GETS ACTUATED, AND WHY. Appendix G's sequence (procedures/appendix/
add_gas_reactants.py) is: open SPTV, open the supply valve, wait for the
manifold to fill, open GIV, dose through MFGV, close GIV, close the supply
valve, close SPTV. Everything except the dosing step is a fixed,
uncontested part of getting the gas from its bottle to the chamber -- only the
dosing step is what this tab exists to compare control schemes for. So this
runner reproduces that whole sequence, but the closed loop it tunes is scoped
to one gas-flow valve: the controller only ever emits that valve's duty
cycle, nothing else.

NOT reproduced here: Appendix G's trailing evacuate_manifold.run(), and its
leak-rate measurement. Running a full manifold evacuation after every single
tuning iteration would make rapid A/B comparison between controllers
impractical, and it's an orthogonal operation the operator can already trigger
from the Procedures tab whenever they're actually done testing. The chamber is
left holding gas near the target pressure when a test finishes; only the
VALVES are returned to default state (which is all core.safety.check_default_
state actually verifies), matching the model check_default_state already uses.

PWM REALIZATION. The selected solenoid is open/closed only, so a
controller's duty cycle is realized as on/off switching within each control
period rather than one long pulse. `period_sec` is only how often the
controller recomputes duty; `pwm_switch_sec` is the (much shorter) interval
the valve actually toggles at inside that period -- e.g. a 2s period with a 0.1s
switch interval gives ~20 short pulses, not one 2s-wide one. This is what
makes a fractional duty (PID, Staged) look like a proportional flow rate to
the manifold: the solenoid's switching time is fast enough that the limit
on how fine this can go is the manifold's pneumatic response and the
operator's tolerance for relay wear, not the valve. Bang-bang/Hysteresis are
unaffected -- they only ever command duty 0 or 1, so there is nothing for
finer switching to smooth out. Both the timing bookkeeping (dt, elapsed) and
the pass/fail criteria are computed in units of whole periods, never
wall-clock time, which is what makes this runner fully deterministic and
unit-testable without sleeping in real time (skip_waits=True below);
wall-clock pacing is a separate, optional concern -- see `time_scale`.

PULSE REALIZATION (schemes with output_mode == "pulse"). PWM assumes duty
metering flow; measurement on the real valve showed fill rate is essentially
independent of duty, so core.fill_control also carries schemes whose output is
an OPEN TIME. For those the runner takes a different path entirely (`_pulse_
dose`): one contiguous wide-open hold for the commanded `open_sec`, then a
valve-closed `settle_sec` wait, then one reading -- and the CYCLE LENGTH is
open_sec + settle_sec, decided by the controller each cycle, not cfg.period_sec.
So `period_sec` and `pwm_switch_sec` do not apply to those schemes (the latter
is reused only as the mid-hold safety re-read cadence), and `elapsed` advances
by variable amounts. Everything downstream is already time-stamped rather than
period-indexed, so timeout, settle/plateau detection and the chart all work
unchanged; FillSample carries `open_sec`/`cycle_sec` for the trace.

SIMULATED PLANT. On real hardware, the pressure feedback is always
hw["SPT"].read(). Optionally, a core.fill_plant_sim.SimulatedFillPlant can be
substituted for that read -- ONLY the reading changes; the valves are
still actuated for real (or against the SimulatedRelayBackend, if the whole
app was launched with --simulate), exactly as everywhere else in this codebase.
This is what makes control-scheme tuning meaningful when --simulate has no real
gas dynamics to react to (see core/fill_plant_sim.py for why).

TWO ENTRY POINTS, ONE CONTROL LOOP. run() is the Fill Testing tab's scratchpad
test: it takes the hardware lock, checks default state, and drives Appendix G's
whole valve sequence around the dosing loop. dose_only() is what
core.sensing.dose_to_pressure calls during a REAL procedure, where the appendix
has already opened SPTV/GIV/the supply valve and the ProcedureEngine already
holds the actuation lock -- so it does none of that and only drives the dosing
loop against the valve and sensor it is handed. Both share _dose_loop() and
therefore share every safety invariant that matters (the raw-reading pressure
ceiling and abort responsiveness), and the PWM/pulse actuation math exists
exactly once. See dose_only()'s docstring for why it must NOT touch the lock.

ABORT MEANS STOP, NOT STOP-AND-TIDY-UP. On every OTHER exit path (settled,
plateaued, timeout, a ceiling breach, a genuine error) the valves this run
opened get closed -- that is ordinary cleanup, and the operator is not
standing over the controls waiting on it. An operator-initiated abort is
different: they hit that button because they want the automation to let go of
the hardware RIGHT NOW, and closing several motor-ball valves first (each a
real ~15s travel-time wait -- see config/timings.yaml's motor_valve_close_sec)
would mean "abort" quietly cost them 15-45+ seconds before they actually got
manual control back, which defeats the entire point of the button. So an
abort (FillTestAborted from this runner's own request_abort(), or
AbortedProcedure from the operator's ctx-level abort) skips ALL of it --
valves are left exactly as they were commanded, whatever that state is -- and
the exception is left to propagate immediately. The operator gets the
hardware back instantly and decides for themselves, from the Manual Control
Panel, what (if anything) needs closing.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from core.context import AbortedProcedure
from core.gas_flow import (DEFAULT_GAS_FLOW_VALVE, GAS_FLOW_VALVES,
                           unclosed_branches, valve_unavailable_reason)
from core.safety import check_default_state

logger = logging.getLogger(__name__)


class FillTestAborted(Exception):
    """Raised internally when the operator stops a running fill test."""


class FillTestError(RuntimeError):
    """Raised for a condition the test cannot safely continue past (a failed
    pre-flight default-state check, a dead sensor). Hardware is always closed
    before this propagates -- see FillTestRunner.run()'s finally block."""


# Absolute physical ceiling: SPT must never read above ~500 Torr. This is
# checked against the RAW reading only -- never p_hat, never a model
# prediction, never anything a FillController or its params can influence --
# and it is intentionally NOT part of FillTestConfig, so no caller (automated
# or manual) can raise it at call time. The only way to change this number is
# to edit this constant directly. 450 leaves margin below the sensor's ~500
# Torr limit for the gap between a reading and the runner reacting to it.
ABSOLUTE_PRESSURE_CEILING_TORR = 450.0

# Floor on a pulse scheme's settle wait. A cycle of length 0 would spin the
# loop against a reading that cannot have changed; the controller's own
# settle_sec param is clamped to this before the cycle is timed.
MIN_SETTLE_SEC = 0.1


def require_test_valve(hw, label, supply_label=None):
    """Validate the branch before any part of a test opens the gas path."""
    if reason := valve_unavailable_reason(hw, label):
        raise FillTestError(reason)
    if supply_label in GAS_FLOW_VALVES:
        raise FillTestError(f"{supply_label} is a gas flow valve, not a supply valve.")
    if not_closed := unclosed_branches(hw):
        raise FillTestError("Close these gas flow valves before starting: " +
                            ", ".join(not_closed) + ".")
    return hw[label]


class FillTestCeilingBreach(FillTestError):
    """The one fault a FillTestRunner can never be configured around. Distinct
    from FillTestError so callers (see automation code) can latch on this
    specifically and refuse to start another run until a human clears it --
    ordinary FillTestError conditions (bad config, dead sensor) don't need
    that, this one does."""


@dataclass
class FillTestConfig:
    supply_valve: str                       # e.g. "V6" -- which gas
    target_pressure_torr: float
    period_sec: float = 2.0                 # controller recompute cadence
    pwm_switch_sec: float = 0.1             # valve on/off switching interval within a period
    tolerance_torr: float = 0.5             # "at target" band
    settle_periods: int = 3                 # consecutive in-band periods to call it settled
    manifold_fill_wait_sec: float = 5.0     # matches add_gas_reactants' manifold_fill_wait_sec
    timeout_sec: float = 300.0
    flow_valve: str = DEFAULT_GAS_FLOW_VALVE


@dataclass
class FillSample:
    t: float           # seconds since dosing began (whole periods, not wall clock)
    pressure: float
    target: float
    duty: float
    # Pulse schemes only (see PULSE REALIZATION): the open time this cycle
    # commanded and the cycle it consumed. None for duty schemes, whose cycle is
    # always cfg.period_sec and whose `duty` is the whole story.
    open_sec: float = None
    cycle_sec: float = None


@dataclass
class FillTestResult:
    samples: list = field(default_factory=list)
    stopped_reason: str = "error"           # settled | plateaued | timeout | aborted | error | ceiling_breach
    reached_target: bool = False
    time_to_target_sec: float = None
    settle_time_sec: float = None
    peak_pressure_torr: float = None
    overshoot_torr: float = None
    overshoot_pct: float = None
    final_pressure_torr: float = None
    error_message: str = ""

    @property
    def ok(self) -> bool:
        return self.stopped_reason == "settled"


class FillTestRunner:
    def __init__(self, hw, config: FillTestConfig, controller, *, plant=None,
                 time_scale: float = 1.0, skip_waits: bool = False,
                 log_fn=None, narrate_fn=None, sample_fn=None, valve_state_fn=None,
                 pressure_sample_fn=None, abort_check_fn=None):
        """
        :param hw: the shared Hardware registry (same instance the engine uses).
                   May be None when only dose_only() will be called -- that path
                   is handed its valve and sensor directly and never looks
                   anything up by label.
        :param controller: a core.fill_control.FillController instance
        :param plant: optional core.fill_plant_sim.SimulatedFillPlant -- if given,
                      REPLACES the SPT reading only (see module docstring)
        :param time_scale: wall-clock speed-up for the plant-only path (e.g. 5.0
                          runs 5x faster than real time). Ignored -- forced to
                          1.0 -- whenever `plant` is None, since real gas and a
                          real sensor cannot be fast-forwarded.
        :param skip_waits: skip all real sleeping (tests only). The control
                          math (dt/elapsed) is already period-based and doesn't
                          depend on wall time, so this only affects pacing.
        :param sample_fn: callable(FillSample) -- fired once per period, safe to
                          call from the runner's own thread (the GUI wraps it to
                          marshal onto the Qt thread).
        :param valve_state_fn: callable(t, is_on) -- fired on every actual valve
                          relay transition (elevate/default), including each
                          on/off chop within a period's PWM realization -- see
                          `_pulse`. This is the real relay chatter, at
                          `pwm_switch_sec` resolution, NOT just once per period
                          like `sample_fn`; a duty of e.g. 0.3 shows up as
                          repeated short on/off pulses rather than one flat
                          "on" span. Same threading note as sample_fn.
        :param pressure_sample_fn: callable(t, pressure) -- fired every time
                          SPT is actually re-read on real hardware, which is
                          much more often than once per control period: see
                          `_hold`/`_mid_read_check`, reused for both the
                          mid-period safety re-reads within a PWM period and
                          the mid-hold re-reads during a pulse scheme's open/
                          settle waits (already happening for the ceiling
                          check; this just also reports the reading). This is
                          what lets a live chart update the pressure trace at
                          `pwm_switch_sec` cadence instead of only when the
                          controller recomputes duty. No-op on a simulated
                          plant, which only advances via plant.step() once per
                          period/cycle -- an extra mid-period read there would
                          just be a stale value, not new information. Same
                          threading note as sample_fn.
        :param abort_check_fn: optional callable that RAISES if the run should
                          stop. This is how a procedure's own abort reaches the
                          dosing loop: core.sensing.dose_to_pressure passes
                          ctx.check_abort, so hitting Abort in the GUI raises
                          AbortedProcedure from inside the loop -- which
                          propagates out through the same finally block that
                          closes the valve, and reaches the engine as the abort
                          signal it already understands, instead of being
                          swallowed and reported as a merely-unsuccessful dose.
                          It is polled between sleep slices, so abort latency is
                          one sleep slice (50ms), not a whole control period.
        """
        self.hw = hw
        self.config = config
        self.controller = controller
        self.plant = plant
        self.time_scale = time_scale if plant is not None else 1.0
        self.skip_waits = skip_waits
        self._log = log_fn or (lambda m: None)
        self._narrate = narrate_fn or (lambda m: None)
        self._sample_fn = sample_fn or (lambda s: None)
        self._valve_state_fn = valve_state_fn or (lambda t, on: None)
        self._pressure_sample_fn = pressure_sample_fn or (lambda t, p: None)
        self._abort_check_fn = abort_check_fn
        self._abort = threading.Event()

    def request_abort(self):
        self._abort.set()

    # -- the run ---------------------------------------------------------------
    def run(self) -> FillTestResult:
        cfg = self.config
        hw = self.hw
        samples: list[FillSample] = []
        stopped_reason = "error"
        reached_target = False
        time_to_target = None
        error_message = ""
        opened = False
        have_lock = False

        try:
            # Refuse outright rather than wait: this runs on its own thread
            # while the GUI is responsive, so if automation holds the hardware
            # the honest answer is "not now", not a silent block. See
            # hardware.registry.Hardware.actuation_lock.
            have_lock = hw.actuation_lock.acquire(blocking=False)
            if not have_lock:
                raise FillTestError(
                    "Hardware is in use elsewhere (automation is running). "
                    "Wait for it to finish, or abort it, before starting a fill test.")

            violations = check_default_state(hw, halt_on_failure=False)
            if violations:
                raise FillTestError(
                    "Default-state check failed for: " + ", ".join(violations) +
                    " -- resolve before starting a fill test.")
            if cfg.supply_valve not in hw:
                raise FillTestError(f"No such supply valve: {cfg.supply_valve!r}")
            if cfg.target_pressure_torr <= 0:
                raise FillTestError("Target pressure must be > 0.")

            valve = require_test_valve(hw, cfg.flow_valve, cfg.supply_valve)
            supply = hw[cfg.supply_valve]
            giv = hw["GIV"]
            sptv = hw["SPTV"]
            spt = hw["SPT"]

            self._narrate(f"Fill test: {cfg.supply_valve} -> "
                         f"{cfg.target_pressure_torr:g} Torr via {cfg.flow_valve} "
                         f"({self.controller.name}).")
            sptv.open()
            supply.open()
            opened = True
            self._interruptible_sleep(cfg.manifold_fill_wait_sec)
            self._check_abort()
            giv.open()

            stopped_reason, reached_target, time_to_target = self._dose_loop(
                valve, spt, samples)

        except (FillTestAborted, AbortedProcedure):
            # Operator abort: stop touching hardware, full stop -- no
            # cleanup, no wait. See the module docstring's ABORT MEANS STOP.
            stopped_reason = "aborted"
        except FillTestCeilingBreach as e:
            stopped_reason = "ceiling_breach"
            error_message = str(e)
            self._log(f"FILL TEST HARD FAULT: {e}")
        except FillTestError as e:
            stopped_reason = "error"
            error_message = str(e)
            self._log(f"Fill test stopped: {e}")
        finally:
            if opened and stopped_reason != "aborted":
                self._safe_close_all(hw, cfg.supply_valve)
            if have_lock:
                hw.actuation_lock.release()

        return self._build_result(samples, stopped_reason, reached_target,
                                  time_to_target, error_message)

    # -- the dose, without the test scaffolding --------------------------------
    def dose_only(self, valve, sensor) -> FillTestResult:
        """Drive ONLY the closed-loop dose, against the valve and sensor given.
        This is what core.sensing.dose_to_pressure calls, so that every real
        fill in every appendix runs the operator's chosen scheme through this
        same, already-audited loop instead of a second copy of it.

        WHAT THIS DELIBERATELY DOES NOT DO, and why:

        * IT DOES NOT TOUCH hw.actuation_lock. Hardware.actuation_lock is a
          plain, NON-reentrant threading.Lock, and ProcedureEngine._run_job
          acquires it for the WHOLE job before any step runs -- so by the time
          an appendix reaches its dose, the calling thread already holds it.
          Acquiring it here would self-deadlock on the very thread that is
          driving the procedure (blocking=True), or refuse to dose at all
          (blocking=False), for a lock the caller already holds on our behalf.
          Mutual exclusion is therefore the caller's job here, and the caller
          already does it.
        * It does not run check_default_state. The appendix has, correctly and
          deliberately, just opened SPTV / GIV / the supply valve (or LIPV) to
          get gas to the dosing valve; "default state" is exactly what that is
          not, so the check would fail every single dose.
        * It does not open or close anything except `valve`. The surrounding
          valves belong to the appendix, which closes them in its own order
          after the dose returns.

        WHAT IT KEEPS, because these are not negotiable: the absolute pressure
        ceiling checked against the RAW sensor reading at pwm_switch_sec
        cadence (never a model estimate, never anything a controller or its
        params can influence), `valve` closed on every exit path including
        exceptions, and abort responsiveness through abort_check_fn.

        Returns a FillTestResult exactly like run() does; the caller decides
        which stopped_reason values are acceptable for a procedure."""
        samples: list[FillSample] = []
        stopped_reason = "error"
        reached_target = False
        time_to_target = None
        error_message = ""

        try:
            if self.config.target_pressure_torr <= 0:
                raise FillTestError("Target pressure must be > 0.")
            stopped_reason, reached_target, time_to_target = self._dose_loop(
                valve, sensor, samples)
        except (FillTestAborted, AbortedProcedure):
            # Operator abort: stop touching hardware, full stop -- no
            # cleanup, no wait. See the module docstring's ABORT MEANS STOP.
            stopped_reason = "aborted"
        except FillTestCeilingBreach as e:
            stopped_reason = "ceiling_breach"
            error_message = str(e)
            self._log(f"DOSE HARD FAULT: {e}")
        except FillTestError as e:
            stopped_reason = "error"
            error_message = str(e)
            self._log(f"Dose stopped: {e}")
        finally:
            # Every NON-aborted exit path, including a genuine exception on
            # its way out to the engine: this valve does not stay open. An
            # abort is deliberately excluded -- see ABORT MEANS STOP above.
            if stopped_reason != "aborted":
                try:
                    valve.default()
                except Exception as e:
                    self._log(f"{getattr(valve, 'label', 'dose valve')} close "
                              f"FAILED after dose: {e}")

        return self._build_result(samples, stopped_reason, reached_target,
                                  time_to_target, error_message)

    # -- the control loop, shared by both entry points ------------------------
    def _dose_loop(self, valve, spt, samples):
        """The closed loop itself: reset the controller, then per cycle compute
        an output, actuate `valve` for it (PWM or one contiguous pulse), read
        `spt`, and decide whether to stop. Appends to `samples` and returns
        (stopped_reason, reached_target, time_to_target_sec).

        Raises rather than returns for the abnormal stops (FillTestAborted,
        FillTestCeilingBreach, FillTestError) so that both callers handle them
        in one place each -- next to their own valve cleanup."""
        cfg = self.config
        reached_target = False
        time_to_target = None

        self._check_abort()
        self.controller.reset()
        is_pulse = getattr(self.controller, "output_mode", "duty") == "pulse"
        if is_pulse:
            self._narrate("Pulse-dose scheme: cycle length is the "
                          "controller's own open+settle time; period_sec / "
                          "pwm_switch_sec do not apply.")
        pressure = self._initial_reading(spt)
        self._check_ceiling(pressure, valve)
        elapsed = 0.0
        settled_count = 0
        none_streak = 0
        # Plateau detection: the dosing valve can only ADD gas, never remove it, so an
        # overshoot past tolerance_torr can never settle by the tight
        # in-band check above -- it would just sit there until timeout_sec
        # (up to 5 minutes) with nothing left to do. Once the valve has
        # been fully closed for settle_periods in a row AND the reading
        # has stopped moving over that same span, there is nothing more
        # this run can accomplish; stop it instead of waiting out the
        # timeout. See core.fill_control's PredictiveSmithController for
        # the companion fix that tries to avoid this overshoot happening
        # in the first place.
        zero_duty_streak = 0
        plateau_window: deque = deque(maxlen=cfg.settle_periods + 1)
        stopped_reason = "error"

        while True:
            self._check_abort()
            if pressure is None:
                none_streak += 1
                if none_streak >= 5:
                    raise FillTestError("SPT gave no reading 5 periods in a "
                                       "row -- stopping for safety.")
            else:
                none_streak = 0

            reading = pressure if pressure is not None else 0.0

            if is_pulse:
                open_sec, settle_sec = self.controller.compute_pulse(
                    pressure=reading, target=cfg.target_pressure_torr,
                    elapsed=elapsed)
                open_sec = max(0.0, open_sec)
                settle_sec = max(MIN_SETTLE_SEC, settle_sec)
                cycle_sec = open_sec + settle_sec
                duty = min(1.0, open_sec / cycle_sec)
                sample = FillSample(t=elapsed, pressure=pressure,
                                    target=cfg.target_pressure_torr, duty=duty,
                                    open_sec=open_sec, cycle_sec=cycle_sec)
                samples.append(sample)
                self._sample_fn(sample)

                self._pulse_dose(valve, open_sec, settle_sec, spt, elapsed)

                if self.plant is not None:
                    # Wide open for the pulse, shut for the settle -- the
                    # plant's own lag then decides how much of that gas has
                    # actually landed by the time we read.
                    if open_sec > 0:
                        self.plant.step(1.0, open_sec)
                    pressure = self.plant.step(0.0, settle_sec)
                else:
                    pressure = self._read(spt)
                elapsed += cycle_sec
            else:
                duty = self.controller.compute(
                    pressure=reading,
                    target=cfg.target_pressure_torr, dt=cfg.period_sec, elapsed=elapsed)
                duty = max(0.0, min(1.0, duty))
                sample = FillSample(t=elapsed, pressure=pressure,
                                    target=cfg.target_pressure_torr, duty=duty)
                samples.append(sample)
                self._sample_fn(sample)

                self._pulse(valve, duty, cfg.period_sec, cfg.pwm_switch_sec, spt, elapsed)

                pressure = (self.plant.step(duty, cfg.period_sec) if self.plant is not None
                           else self._read(spt))
                elapsed += cfg.period_sec
            self._check_ceiling(pressure, valve)

            if pressure is not None:
                error = cfg.target_pressure_torr - pressure
                if not reached_target and error <= cfg.tolerance_torr:
                    reached_target = True
                    time_to_target = elapsed
                settled_count = settled_count + 1 if abs(error) <= cfg.tolerance_torr else 0
            else:
                settled_count = 0

            zero_duty_streak = zero_duty_streak + 1 if duty <= 0.0 else 0
            plateau_window.append(pressure)

            if settled_count >= cfg.settle_periods:
                stopped_reason = "settled"
                break
            if (pressure is not None
                    and zero_duty_streak >= cfg.settle_periods
                    and pressure >= cfg.target_pressure_torr - cfg.tolerance_torr
                    and len(plateau_window) > cfg.settle_periods
                    and plateau_window[0] is not None
                    and abs(pressure - plateau_window[0]) <= cfg.tolerance_torr):
                # Valve's been shut for a full settle window and the
                # reading has stopped moving: this is as settled as it's
                # going to get, whether or not it's inside tolerance.
                stopped_reason = "plateaued"
                break
            if elapsed >= cfg.timeout_sec:
                stopped_reason = "timeout"
                break

        final = FillSample(t=elapsed, pressure=pressure,
                           target=cfg.target_pressure_torr, duty=0.0)
        samples.append(final)
        self._sample_fn(final)
        return stopped_reason, reached_target, time_to_target

    # -- pressure I/O ------------------------------------------------------------
    def _initial_reading(self, spt):
        return self.plant.pressure_torr if self.plant is not None else self._read(spt)

    @staticmethod
    def _read(sensor):
        return sensor.read()

    # -- valve pulsing -------------------------------------------------------
    def _pulse(self, valve, duty, period_sec, switch_sec, spt, period_start):
        """Realize one period's duty as repeated short on/off cycles at
        `switch_sec` cadence, rather than a single open/close pulse -- see the
        module docstring's PWM REALIZATION note. duty 0 and 1 have nothing to
        chop up (the relay just holds), but the period is still slept through
        `_hold` rather than one long sleep, so they get the same mid-period
        re-reads the fractional case does -- see `_hold`.

        Every actual relay transition is reported to `_valve_state_fn` with its
        timestamp (seconds since dosing began, `period_start` + offset within
        this period) -- that's the real on/off chatter a duty of e.g. 0.3
        produces, not just "on for the whole period".
        """
        if duty <= 0.0:
            valve.default()
            self._valve_state_fn(period_start, False)
            self._hold(period_sec, spt, valve, period_start)
            return
        if duty >= 1.0:
            valve.elevate()
            self._valve_state_fn(period_start, True)
            self._hold(period_sec, spt, valve, period_start)
            return

        switch_sec = min(switch_sec, period_sec) if switch_sec > 0 else period_sec
        remaining = period_sec
        t_cursor = period_start
        while remaining > 1e-9:
            this_switch = min(switch_sec, remaining)
            on_t = duty * this_switch
            off_t = this_switch - on_t
            valve.elevate()
            self._valve_state_fn(t_cursor, True)
            self._interruptible_sleep(on_t / self.time_scale)
            valve.default()
            self._valve_state_fn(t_cursor + on_t, False)
            self._interruptible_sleep(off_t / self.time_scale)
            self._mid_read_check(spt, valve, t_cursor + this_switch)
            remaining -= this_switch
            t_cursor += this_switch

    def _pulse_dose(self, valve, open_sec, settle_sec, spt, cycle_start):
        """Realize one PULSE-scheme cycle: valve wide open for `open_sec` in ONE
        contiguous hold, then closed for `settle_sec`.

        The contiguity is the entire point -- see core.fill_control's
        PulseFillController. Chopping this into PWM the way `_pulse` does would
        reintroduce exactly the duty-cycle assumption these schemes exist
        because the valve violates. `pwm_switch_sec` is reused here only as the
        cadence for mid-hold SAFETY re-reads (it has nothing to do with
        switching the valve), so a several-second open pulse is still checked
        against the ceiling at ~0.1s resolution instead of only at cycle end.

        Both the open and the settle edge are reported to `_valve_state_fn`, so a
        pulse scheme's trace shows one wide ON block per cycle rather than the
        relay chatter a fractional duty produces."""
        if open_sec > 0:
            valve.elevate()
            self._valve_state_fn(cycle_start, True)
            self._hold(open_sec, spt, valve, cycle_start)
        valve.default()
        self._valve_state_fn(cycle_start + open_sec, False)
        self._hold(settle_sec, spt, valve, cycle_start + open_sec)

    def _hold(self, seconds, spt, valve, t_start):
        """Sleep `seconds` (time-scaled) without leaving the ceiling unchecked
        -- or the pressure trace un-updated -- for longer than one
        `pwm_switch_sec` slice on real hardware. `t_start` is this hold's own
        start time (seconds since dosing began); each slice's re-read is
        reported at its own timestamp, not just once at the end, which is what
        lets a live chart follow the pressure between solenoid commands
        instead of only when one is issued."""
        check_sec = self.config.pwm_switch_sec
        if check_sec <= 0 or self.plant is not None or self.skip_waits:
            self._interruptible_sleep(seconds / self.time_scale)
            self._mid_read_check(spt, valve, t_start + seconds)
            return
        remaining = seconds
        t = t_start
        while remaining > 1e-9:
            slice_sec = min(check_sec, remaining)
            self._interruptible_sleep(slice_sec / self.time_scale)
            t += slice_sec
            self._mid_read_check(spt, valve, t)
            remaining -= slice_sec

    def _mid_read_check(self, spt, valve, t):
        """Re-read SPT at `t` (seconds since dosing began), report it to
        `_pressure_sample_fn` for the live chart, and check it against the
        absolute ceiling -- all off ONE read, so a faster-updating pressure
        trace doesn't cost the sensor an extra poll on top of the existing
        safety re-read. No-op on a simulated plant: it only advances via
        plant.step() once per period/cycle, so a read here would just return
        a stale value, not new information (see the module docstring's
        SIMULATED PLANT note)."""
        if self.plant is not None:
            return
        pressure = self._read(spt)
        self._pressure_sample_fn(t, pressure)
        self._check_ceiling(pressure, valve)

    # -- safety ceiling ------------------------------------------------------
    def _check_ceiling(self, pressure, valve):
        if pressure is not None and pressure > ABSOLUTE_PRESSURE_CEILING_TORR:
            label = getattr(valve, "label", "dose valve")
            try:
                valve.default()
            except Exception as e:
                self._log(f"{label} close FAILED during ceiling breach: {e}")
            raise FillTestCeilingBreach(
                f"SPT read {pressure:g} Torr, above the "
                f"{ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr absolute ceiling -- "
                f"commanded {label} closed. This is a hard fault, not a normal stop.")

    # -- timing / abort --------------------------------------------------------
    def _check_abort(self):
        """Two independent stop signals, checked in one place: this runner's own
        request_abort() (the Fill Testing tab's Stop button), and the caller's
        abort_check_fn (a procedure's ctx.check_abort, which raises its own
        AbortedProcedure). The latter is allowed to raise straight through --
        see the abort_check_fn note in __init__."""
        if self._abort.is_set():
            raise FillTestAborted()
        if self._abort_check_fn is not None:
            self._abort_check_fn()

    def _interruptible_sleep(self, seconds):
        if self.skip_waits or seconds <= 0:
            self._check_abort()
            return
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if self._abort.wait(min(remaining, 0.05)):
                raise FillTestAborted()
            # The external signal has no event to wait on, so it is polled once
            # per slice -- same 50ms latency as this runner's own abort.
            self._check_abort()

    # -- shutdown --------------------------------------------------------------
    def _safe_close_all(self, hw, supply_label):
        """Close every valve this test opened, CONCURRENTLY -- one failure
        must not leave the others open, and one valve's motor travel time
        must not stack onto another's. See Hardware.close_many."""
        hw.close_many((self.config.flow_valve, "GIV", supply_label, "SPTV"),
                     log_fn=lambda m: self._log(f"{m} after fill test"))

    # -- result ------------------------------------------------------------
    def _build_result(self, samples, stopped_reason, reached_target,
                      time_to_target, error_message) -> FillTestResult:
        readings = [s.pressure for s in samples if s.pressure is not None]
        target = self.config.target_pressure_torr
        peak = max(readings) if readings else None
        overshoot = max(0.0, peak - target) if peak is not None else None
        overshoot_pct = (overshoot / target * 100.0) if overshoot is not None and target > 0 else None
        settle_time = samples[-1].t if stopped_reason == "settled" and samples else None
        final_pressure = readings[-1] if readings else None
        return FillTestResult(
            samples=samples, stopped_reason=stopped_reason,
            reached_target=reached_target, time_to_target_sec=time_to_target,
            settle_time_sec=settle_time, peak_pressure_torr=peak,
            overshoot_torr=overshoot, overshoot_pct=overshoot_pct,
            final_pressure_torr=final_pressure, error_message=error_message)


# ---------------------------------------------------------------------------
@dataclass
class PulseCharacterizationConfig:
    """A fixed, caller-given SEQUENCE of valve open times to test open-loop --
    no controller involved. Answers the question a pulse-dose scheme's Kp and
    min_open_sec are tuned against: does the pressure rise per pulse actually
    scale with commanded open time, or does it floor out/go noisy below some
    real minimum meaningful actuation? Measuring it directly, one duration at
    a time, is more trustworthy than inferring it from a closed-loop trace
    where dose size and error are both changing every cycle."""
    supply_valve: str
    open_secs: list                         # commanded pulse durations, in test order
    settle_sec: float = 3.0                 # wait after each pulse before reading (must let the dose arrive)
    repeats: int = 1                        # repeat the whole duration list this many times, interleaved
    manifold_fill_wait_sec: float = 5.0     # matches add_gas_reactants' manifold_fill_wait_sec
    pwm_switch_sec: float = 0.1             # mid-hold ceiling re-check cadence for high/low branches
    flow_valve: str = DEFAULT_GAS_FLOW_VALVE


@dataclass
class PulseCharacterizationPoint:
    t: float                # seconds since characterization began
    open_sec: float         # commanded pulse duration this point measured
    pressure_before: float
    pressure_after: float
    delta_torr: float = None  # None if either reading was None


@dataclass
class PulseCharacterizationResult:
    points: list = field(default_factory=list)
    stopped_reason: str = "error"    # completed | aborted | error | ceiling_breach
    error_message: str = ""

    @property
    def ok(self) -> bool:
        return self.stopped_reason == "completed"


class PulseCharacterizationRunner(FillTestRunner):
    """Open-loop diagnostic, not a control scheme: hold the selected valve open for each
    duration in config.open_secs in turn (no controller in the loop) and
    record the pressure rise each one causes.

    Subclasses FillTestRunner purely to reuse its hardware-sequencing and
    safety plumbing (_pulse_dose's contiguous open+settle hold, the ceiling
    check against the raw reading, interruptible sleep, valve-closed-on-
    every-exit) -- see PulseCharacterizationConfig's docstring for why this
    needs to exist alongside the closed-loop pulse schemes rather than being
    inferred from one of their traces. `controller` is never touched here
    (this class never calls run()/dose_only()/_dose_loop), so it is passed
    as None to the parent constructor."""

    def __init__(self, hw, config: PulseCharacterizationConfig, *,
                 plant=None, time_scale: float = 1.0, skip_waits: bool = False,
                 log_fn=None, narrate_fn=None, sample_fn=None, valve_state_fn=None,
                 abort_check_fn=None):
        super().__init__(hw, config, None, plant=plant, time_scale=time_scale,
                         skip_waits=skip_waits, log_fn=log_fn, narrate_fn=narrate_fn,
                         sample_fn=sample_fn, valve_state_fn=valve_state_fn,
                         abort_check_fn=abort_check_fn)

    def sequence(self):
        """Every open_sec this sweep will fire, in order (repeats x durations,
        interleaved). Public so a caller driving pulses one at a time (see
        procedures/pulse_characterization_job.py's per-trial evacuation check)
        can iterate the same order _characterize_loop uses, without
        re-deriving it."""
        for _ in range(max(1, self.config.repeats)):
            for open_sec in self.config.open_secs:
                yield max(0.0, open_sec)

    def cycle_sec(self, open_sec) -> float:
        """The elapsed time one pulse's cycle consumes (open + clamped
        settle) -- shared with _characterize_loop so a pulse-at-a-time caller
        advances `elapsed` identically."""
        return open_sec + max(MIN_SETTLE_SEC, self.config.settle_sec)

    def current_pressure(self, spt):
        """The reading this runner would use as a baseline right now --
        respects the simulated-plant substitution exactly like each pulse's
        "before" reading does (see the module docstring's SIMULATED PLANT).
        Public so a caller can take a genuine reading between pulses (e.g. a
        pre-sweep check before trial 1 ever fires) without duplicating the
        plant-or-real-sensor branch."""
        return self._initial_reading(spt)

    def _hold(self, seconds, spt, valve, t_start):
        """Keep legacy boundary-only sampling for MFGV characterization.

        For HFGV and LFGV retain the regular mid-hold ceiling checks; don't
        assume these different flow paths behave like the original valve.
        """
        if self.config.flow_valve == DEFAULT_GAS_FLOW_VALVE:
            self._interruptible_sleep(seconds / self.time_scale)
        else:
            super()._hold(seconds, spt, valve, t_start)

    # -- the run ---------------------------------------------------------------
    def run(self) -> PulseCharacterizationResult:
        cfg = self.config
        hw = self.hw
        points: list[PulseCharacterizationPoint] = []
        stopped_reason = "error"
        error_message = ""
        opened = False
        have_lock = False

        try:
            have_lock = hw.actuation_lock.acquire(blocking=False)
            if not have_lock:
                raise FillTestError(
                    "Hardware is in use elsewhere (automation is running). "
                    "Wait for it to finish, or abort it, before starting a "
                    "pulse characterization.")

            violations = check_default_state(hw, halt_on_failure=False)
            if violations:
                raise FillTestError(
                    "Default-state check failed for: " + ", ".join(violations) +
                    " -- resolve before starting a pulse characterization.")
            if cfg.supply_valve not in hw:
                raise FillTestError(f"No such supply valve: {cfg.supply_valve!r}")
            if not cfg.open_secs:
                raise FillTestError("No pulse durations to test.")

            valve = require_test_valve(hw, cfg.flow_valve, cfg.supply_valve)
            supply = hw[cfg.supply_valve]
            giv = hw["GIV"]
            sptv = hw["SPTV"]
            spt = hw["SPT"]

            n = len(cfg.open_secs) * max(1, cfg.repeats)
            self._narrate(f"Pulse characterization: {cfg.supply_valve} -> {cfg.flow_valve}, "
                         f"{n} pulse(s).")
            sptv.open()
            supply.open()
            opened = True
            self._interruptible_sleep(cfg.manifold_fill_wait_sec)
            self._check_abort()
            giv.open()

            stopped_reason = self._characterize_loop(valve, spt, points)

        except (FillTestAborted, AbortedProcedure):
            # Operator abort: stop touching hardware, full stop -- no
            # cleanup, no wait. See the module docstring's ABORT MEANS STOP.
            stopped_reason = "aborted"
        except FillTestCeilingBreach as e:
            stopped_reason = "ceiling_breach"
            error_message = str(e)
            self._log(f"PULSE CHARACTERIZATION HARD FAULT: {e}")
        except FillTestError as e:
            stopped_reason = "error"
            error_message = str(e)
            self._log(f"Pulse characterization stopped: {e}")
        finally:
            if opened and stopped_reason != "aborted":
                self._safe_close_all(hw, cfg.supply_valve)
            if have_lock:
                hw.actuation_lock.release()

        return PulseCharacterizationResult(
            points=points, stopped_reason=stopped_reason, error_message=error_message)

    # -- the run, without the test scaffolding ---------------------------------
    def characterize_only(self, valve, sensor) -> PulseCharacterizationResult:
        """Lock-free entry point for use inside a queued Job step -- mirrors
        FillTestRunner.dose_only(); see its docstring for why this must not
        touch hw.actuation_lock or open/close anything but `valve`."""
        points: list[PulseCharacterizationPoint] = []
        stopped_reason = "error"
        error_message = ""

        try:
            if not self.config.open_secs:
                raise FillTestError("No pulse durations to test.")
            stopped_reason = self._characterize_loop(valve, sensor, points)
        except (FillTestAborted, AbortedProcedure):
            # Operator abort: stop touching hardware, full stop -- no
            # cleanup, no wait. See the module docstring's ABORT MEANS STOP.
            stopped_reason = "aborted"
        except FillTestCeilingBreach as e:
            stopped_reason = "ceiling_breach"
            error_message = str(e)
            self._log(f"PULSE CHARACTERIZATION HARD FAULT: {e}")
        except FillTestError as e:
            stopped_reason = "error"
            error_message = str(e)
            self._log(f"Pulse characterization stopped: {e}")
        finally:
            if stopped_reason != "aborted":
                try:
                    valve.default()
                except Exception as e:
                    self._log(f"{getattr(valve, 'label', 'dose valve')} close FAILED "
                             f"after pulse characterization: {e}")

        return PulseCharacterizationResult(
            points=points, stopped_reason=stopped_reason, error_message=error_message)

    # -- the loop itself, shared by both entry points --------------------------
    def _characterize_loop(self, valve, spt, points):
        elapsed = 0.0
        for open_sec in self.sequence():
            point = self.characterize_one_pulse(valve, spt, open_sec, elapsed)
            points.append(point)
            self._sample_fn(point)
            elapsed += self.cycle_sec(open_sec)
        return "completed"

    # -- one pulse, extracted so a caller can drive the sweep pulse-at-a-time --
    def characterize_one_pulse(self, valve, spt, open_sec,
                               elapsed) -> PulseCharacterizationPoint:
        """Fire ONE pulse of `open_sec` and measure the resulting delta-P:
        the actuation/measurement guts _characterize_loop's per-pulse body
        also uses, extracted so a caller that needs to act BETWEEN pulses
        (see procedures/pulse_characterization_job.py's per-trial evacuation
        check, which must run Appendix D before the NEXT pulse fires rather
        than only once at the very end) can drive the sweep one pulse at a
        time without duplicating this logic. `elapsed` is the caller's own
        bookkeeping (see cycle_sec()) -- this method does not advance it."""
        self._check_abort()
        settle_sec = max(MIN_SETTLE_SEC, self.config.settle_sec)
        before = self.current_pressure(spt)
        self._check_ceiling(before, valve)

        self._pulse_dose(valve, open_sec, settle_sec, spt, elapsed)

        if self.plant is not None:
            if open_sec > 0:
                self.plant.step(1.0, open_sec)
            after = self.plant.step(0.0, settle_sec)
        else:
            after = self._read(spt)
        self._check_ceiling(after, valve)

        delta = (after - before) if (before is not None and after is not None) else None
        return PulseCharacterizationPoint(
            t=elapsed, open_sec=open_sec, pressure_before=before,
            pressure_after=after, delta_torr=delta)
