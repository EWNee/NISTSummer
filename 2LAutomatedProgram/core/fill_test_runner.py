"""Runs one fill-to-pressure test: the hardware sequence from Appendix G ("Add
Gas Reactants"), with the GCV dosing step driven by a swappable FillController
instead of the naive dose_to_pressure fill.

WHAT GETS ACTUATED, AND WHY. Appendix G's sequence (procedures/appendix/
add_gas_reactants.py) is: open SPTV, open the supply valve, wait for the
manifold to fill, open GIV, dose through GCV to target, close GIV, close the
supply valve, close SPTV. Everything except the dosing step is a fixed,
uncontested part of getting the gas from its bottle to the chamber -- only the
dosing step is what this tab exists to compare control schemes for. So this
runner reproduces that whole sequence, but the closed loop it tunes is scoped
to GCV alone, exactly as asked: the controller only ever emits a GCV duty
cycle, nothing else.

NOT reproduced here: Appendix G's trailing evacuate_manifold.run(), and its
leak-rate measurement. Running a full manifold evacuation after every single
tuning iteration would make rapid A/B comparison between controllers
impractical, and it's an orthogonal operation the operator can already trigger
from the Procedures tab whenever they're actually done testing. The chamber is
left holding gas near the target pressure when a test finishes; only the
VALVES are returned to default state (which is all core.safety.check_default_
state actually verifies), matching the model check_default_state already uses.

PWM REALIZATION. GCV is a plain relay-driven solenoid (open/closed only), so a
controller's duty cycle is realized as on/off switching within each control
period rather than one long pulse. `period_sec` is only how often the
controller recomputes duty; `pwm_switch_sec` is the (much shorter) interval
GCV actually toggles at inside that period -- e.g. a 2s period with a 0.1s
switch interval gives ~20 short pulses, not one 2s-wide one. This is what
makes a fractional duty (PID, Staged) look like a proportional flow rate to
the manifold: GCV's own switching time (~20ms) is fast enough that the limit
on how fine this can go is the manifold's pneumatic response and the
operator's tolerance for relay wear, not the valve. Bang-bang/Hysteresis are
unaffected -- they only ever command duty 0 or 1, so there is nothing for
finer switching to smooth out. Both the timing bookkeeping (dt, elapsed) and
the pass/fail criteria are computed in units of whole periods, never
wall-clock time, which is what makes this runner fully deterministic and
unit-testable without sleeping in real time (skip_waits=True below);
wall-clock pacing is a separate, optional concern -- see `time_scale`.

SIMULATED PLANT. On real hardware, the pressure feedback is always
hw["SPT"].read(). Optionally, a core.fill_plant_sim.SimulatedFillPlant can be
substituted for that read -- ONLY the reading changes; GCV/GIV/SPTV/supply are
still actuated for real (or against the SimulatedRelayBackend, if the whole
app was launched with --simulate), exactly as everywhere else in this codebase.
This is what makes control-scheme tuning meaningful when --simulate has no real
gas dynamics to react to (see core/fill_plant_sim.py for why).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field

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
    pwm_switch_sec: float = 0.1             # GCV on/off switching interval within a period
    tolerance_torr: float = 0.5             # "at target" band
    settle_periods: int = 3                 # consecutive in-band periods to call it settled
    manifold_fill_wait_sec: float = 5.0     # matches add_gas_reactants' manifold_fill_wait_sec
    timeout_sec: float = 300.0


@dataclass
class FillSample:
    t: float           # seconds since dosing began (whole periods, not wall clock)
    pressure: float
    target: float
    duty: float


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
                 log_fn=None, narrate_fn=None, sample_fn=None, gcv_state_fn=None):
        """
        :param hw: the shared Hardware registry (same instance the engine uses)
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
        :param gcv_state_fn: callable(t, is_on) -- fired on every actual GCV
                          relay transition (elevate/default), including each
                          on/off chop within a period's PWM realization -- see
                          `_pulse`. This is the real relay chatter, at
                          `pwm_switch_sec` resolution, NOT just once per period
                          like `sample_fn`; a duty of e.g. 0.3 shows up as
                          repeated short on/off pulses rather than one flat
                          "on" span. Same threading note as sample_fn.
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
        self._gcv_state_fn = gcv_state_fn or (lambda t, on: None)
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

            supply = hw[cfg.supply_valve]
            gcv = hw["GCV"]
            giv = hw["GIV"]
            sptv = hw["SPTV"]
            spt = hw["SPT"]

            self._narrate(f"Fill test: {cfg.supply_valve} -> "
                         f"{cfg.target_pressure_torr:g} Torr via GCV "
                         f"({self.controller.name}).")
            sptv.open()
            supply.open()
            opened = True
            self._interruptible_sleep(cfg.manifold_fill_wait_sec)
            self._check_abort()
            giv.open()

            self.controller.reset()
            pressure = self._initial_reading(spt)
            elapsed = 0.0
            settled_count = 0
            none_streak = 0
            # Plateau detection: GCV can only ADD gas, never remove it, so an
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

            while True:
                self._check_abort()
                if pressure is None:
                    none_streak += 1
                    if none_streak >= 5:
                        raise FillTestError("SPT gave no reading 5 periods in a "
                                           "row -- stopping for safety.")
                else:
                    none_streak = 0

                duty = self.controller.compute(
                    pressure=pressure if pressure is not None else 0.0,
                    target=cfg.target_pressure_torr, dt=cfg.period_sec, elapsed=elapsed)
                duty = max(0.0, min(1.0, duty))
                sample = FillSample(t=elapsed, pressure=pressure,
                                    target=cfg.target_pressure_torr, duty=duty)
                samples.append(sample)
                self._sample_fn(sample)

                self._pulse(gcv, duty, cfg.period_sec, cfg.pwm_switch_sec, spt, elapsed)

                pressure = (self.plant.step(duty, cfg.period_sec) if self.plant is not None
                           else self._read(spt))
                self._check_ceiling(pressure, gcv)
                elapsed += cfg.period_sec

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

        except FillTestAborted:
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
            if opened:
                self._safe_close_all(hw, cfg.supply_valve)
            if have_lock:
                hw.actuation_lock.release()

        return self._build_result(samples, stopped_reason, reached_target,
                                  time_to_target, error_message)

    # -- pressure I/O ------------------------------------------------------------
    def _initial_reading(self, spt):
        return self.plant.pressure_torr if self.plant is not None else self._read(spt)

    @staticmethod
    def _read(sensor):
        return sensor.read()

    # -- valve pulsing -------------------------------------------------------
    def _pulse(self, gcv, duty, period_sec, switch_sec, spt, period_start):
        """Realize one period's duty as repeated short on/off cycles at
        `switch_sec` cadence, rather than a single open/close pulse -- see the
        module docstring's PWM REALIZATION note. duty 0 and 1 are handled as a
        single hold each way, since there's nothing to chop up at either
        extreme.

        Every actual relay transition is reported to `_gcv_state_fn` with its
        timestamp (seconds since dosing began, `period_start` + offset within
        this period) -- that's the real on/off chatter a duty of e.g. 0.3
        produces, not just "on for the whole period".

        On real hardware (self.plant is None) this also re-reads SPT and
        checks it against ABSOLUTE_PRESSURE_CEILING_TORR at `switch_sec`
        cadence (~0.1s default) rather than waiting for the once-per-period
        check in run()'s main loop -- period_sec can be several seconds, and
        the ceiling is the one thing here that shouldn't wait that long to be
        noticed. Simulated-plant runs skip this: the plant only advances via
        plant.step() once per period, so an extra mid-period read would just
        return a stale value, and run()'s post-pulse check already covers it.
        """
        if duty <= 0.0:
            gcv.default()
            self._gcv_state_fn(period_start, False)
            self._interruptible_sleep(period_sec / self.time_scale)
            return
        if duty >= 1.0:
            gcv.elevate()
            self._gcv_state_fn(period_start, True)
            self._interruptible_sleep(period_sec / self.time_scale)
            self._mid_pulse_ceiling_check(spt, gcv)
            return

        switch_sec = min(switch_sec, period_sec) if switch_sec > 0 else period_sec
        remaining = period_sec
        t_cursor = period_start
        while remaining > 1e-9:
            this_switch = min(switch_sec, remaining)
            on_t = duty * this_switch
            off_t = this_switch - on_t
            gcv.elevate()
            self._gcv_state_fn(t_cursor, True)
            self._interruptible_sleep(on_t / self.time_scale)
            gcv.default()
            self._gcv_state_fn(t_cursor + on_t, False)
            self._interruptible_sleep(off_t / self.time_scale)
            self._mid_pulse_ceiling_check(spt, gcv)
            remaining -= this_switch
            t_cursor += this_switch

    def _mid_pulse_ceiling_check(self, spt, gcv):
        if self.plant is not None:
            return
        self._check_ceiling(self._read(spt), gcv)

    # -- safety ceiling ------------------------------------------------------
    def _check_ceiling(self, pressure, gcv):
        if pressure is not None and pressure > ABSOLUTE_PRESSURE_CEILING_TORR:
            try:
                gcv.default()
            except Exception as e:
                self._log(f"GCV close FAILED during ceiling breach: {e}")
            raise FillTestCeilingBreach(
                f"SPT read {pressure:g} Torr, above the "
                f"{ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr absolute ceiling -- "
                "GCV forced closed. This is a hard fault, not a normal stop.")

    # -- timing / abort --------------------------------------------------------
    def _check_abort(self):
        if self._abort.is_set():
            raise FillTestAborted()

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

    # -- shutdown --------------------------------------------------------------
    def _safe_close_all(self, hw, supply_label):
        """Close every valve this test opened, independently -- one failure
        must not leave the others open. Mirrors MainWindow._deenergize_all's
        one-failure-doesn't-stop-the-rest pattern."""
        for label in ("GCV", "GIV", supply_label, "SPTV"):
            try:
                hw[label].default()
            except Exception as e:
                self._log(f"{label} close FAILED after fill test: {e}")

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
