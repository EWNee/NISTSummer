"""Fill-to-pressure control schemes for the Fill Testing tab.

CONTEXT. Appendix F/G's "wait until SPT matches desired pressure" step is a
single function, core.sensing.dose_to_pressure -- today a naive open/poll/close
fill that WILL overshoot on real hardware (its own docstring says so). This
module is where the replacement control schemes are developed and compared
BEFORE one of them becomes that function's new body.

THE ACTUATOR IS ON/OFF, NOT PROPORTIONAL. GCV is a solenoid valve (relay-driven
elevate()/default()), not a continuous-position valve. So "control" here means
PWM: each control PERIOD, a controller picks a DUTY in [0, 1] -- the fraction of
the period GCV spends open -- and the runner (core/fill_test_runner.py) realizes
that duty as one open/close pulse per period. Every controller in this module
has the same job: given the current error, pick a duty that reaches the target
without overshooting it, because once past target there is no way to remove gas
through GCV alone.

FOUR SCHEMES, from naive to increasingly overshoot-aware:
  * BangBangController        -- today's behaviour, kept as the baseline every
                                 other scheme is judged against.
  * OverdampedPIDController   -- a standard PID whose OUTPUT is the duty cycle,
                                 deliberately capped and integral-clamped so it
                                 approaches slowly rather than ringing.
  * StagedApproachController  -- fast far from target, then a small tapering
                                 duty close to it. The classic "coarse then
                                 fine" answer to overshoot, independent of PID
                                 tuning entirely.
  * HysteresisBandController  -- bang-bang, but the on/off band SHRINKS as the
                                 error shrinks, so it stops chattering at a wide
                                 tolerance and gets progressively more careful.

Every controller exposes its tunable knobs as PARAMS (see ControllerParam) so
the GUI can generate a form for them without per-controller UI code, and every
knob is a plain float on the instance -- nothing here touches Qt or hardware.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ControllerParam:
    """One tunable knob, and everything a GUI needs to build a field for it."""
    key: str
    label: str
    default: float
    minimum: float = 0.0
    maximum: float = 1000.0
    decimals: int = 4
    step: float = 0.01
    suffix: str = ""
    tooltip: str = ""


class FillController:
    """Base class. Subclasses set `name`, `description`, `PARAMS` and implement
    `compute()`. `values` holds the live (possibly GUI-edited) parameter values,
    seeded from PARAMS defaults."""

    name = "base"
    description = ""
    PARAMS: tuple[ControllerParam, ...] = ()

    def __init__(self, **overrides):
        self.values = {p.key: overrides.get(p.key, p.default) for p in self.PARAMS}
        self.reset()

    def reset(self):
        """Clear any integrator/history state. Called once before a run."""

    def compute(self, *, pressure: float, target: float, dt: float, elapsed: float) -> float:
        """Return the duty cycle (0..1) for the upcoming period.

        pressure/target in Torr, dt/elapsed in seconds (dt is this period's
        length, elapsed is time since the fill began). Implementations should
        clamp their own output to [0, 1]; the runner clamps again as a backstop
        but a controller reporting its true intended duty is what makes its
        trace meaningful to read."""
        raise NotImplementedError

    def set_value(self, key, value):
        self.values[key] = value


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


# ---------------------------------------------------------------------------
class BangBangController(FillController):
    """Open flat-out until within `band_torr` of target, then close. This is
    the naive scheme dose_to_pressure uses today -- the baseline every other
    controller here is measured against, not a recommendation."""

    name = "bang_bang"
    description = "Bang-bang (today's baseline) -- full open until in-band, then shut. Expect overshoot."
    PARAMS = (
        ControllerParam("band_torr", "Close-at band", default=0.5, minimum=0.01,
                        maximum=500.0, decimals=3, step=0.1, suffix=" Torr",
                        tooltip="Duty drops to 0 once pressure is within this "
                                "many Torr of target."),
    )

    def compute(self, *, pressure, target, dt, elapsed):
        return 1.0 if (target - pressure) > self.values["band_torr"] else 0.0


# ---------------------------------------------------------------------------
class OverdampedPIDController(FillController):
    """Standard PID whose output IS the duty cycle, tuned defensively:

      * duty_max caps the output well below 1.0, so even a large error can't
        slam the valve open for the whole period -- this is what "overdamped"
        means operationally for an on/off actuator: bound the aggressiveness
        rather than rely on derivative action to catch an overshoot after the
        fact, because by the time the derivative term reacts, the gas already
        admitted during this period cannot be taken back.
      * the integral term is clamped (anti-windup) and FROZEN once pressure
        reaches target, so residual accumulated error can't push one more
        open pulse through after the setpoint is reached.
      * duty is forced to 0 once pressure >= target, unconditionally -- no
        gain combination is allowed to reopen the valve past the setpoint.
    """

    name = "overdamped_pid"
    description = "Overdamped PID -- PWM duty from Kp/Ki/Kd, capped and anti-windup clamped."
    PARAMS = (
        ControllerParam("kp", "Kp", default=0.015, minimum=0.0, maximum=10.0,
                        decimals=5, step=0.001, suffix=" duty/Torr"),
        ControllerParam("ki", "Ki", default=0.0008, minimum=0.0, maximum=5.0,
                        decimals=6, step=0.0005, suffix=" duty/(Torr·s)"),
        ControllerParam("kd", "Kd", default=0.04, minimum=0.0, maximum=10.0,
                        decimals=5, step=0.001, suffix=" duty·s/Torr"),
        ControllerParam("duty_max", "Max duty", default=0.5, minimum=0.01,
                        maximum=1.0, decimals=2, step=0.05,
                        tooltip="Hard cap on output -- the main overshoot guard "
                                "for an on/off actuator with fill lag."),
        ControllerParam("integral_limit", "Integral clamp", default=200.0,
                        minimum=0.0, maximum=1e6, decimals=1, step=10.0,
                        suffix=" Torr·s", tooltip="Anti-windup bound on the "
                                "accumulated (error * dt)."),
    )

    def reset(self):
        self._integral = 0.0
        self._prev_error = None

    def compute(self, *, pressure, target, dt, elapsed):
        error = target - pressure
        if error <= 0:
            # Past target: never reopen, and don't let a stale integral push
            # a pulse through once pressure catches back down to target.
            self._integral = 0.0
            self._prev_error = 0.0
            return 0.0

        v = self.values
        self._integral = _clamp(self._integral + error * dt,
                                -v["integral_limit"], v["integral_limit"])
        derivative = 0.0 if (self._prev_error is None or dt <= 0) \
            else (error - self._prev_error) / dt
        self._prev_error = error

        duty = v["kp"] * error + v["ki"] * self._integral + v["kd"] * derivative
        return _clamp(duty, 0.0, v["duty_max"])


# ---------------------------------------------------------------------------
class StagedApproachController(FillController):
    """Coarse-then-fine, independent of any gain tuning: full-ish duty while far
    from target, a small duty that tapers toward zero as the gap closes. The
    classic answer to overshoot on a system too laggy to trust with a single
    aggressive gain -- get most of the way there fast, then creep."""

    name = "staged"
    description = "Staged: fast duty until close, then a small tapering duty. No PID gains to tune."
    PARAMS = (
        ControllerParam("coarse_threshold_torr", "Switch to fine below", default=20.0,
                        minimum=0.1, maximum=1000.0, decimals=2, step=1.0,
                        suffix=" Torr", tooltip="Error above this uses the coarse "
                                "duty; below it, the fine (tapering) duty."),
        ControllerParam("coarse_duty", "Coarse duty", default=0.9, minimum=0.05,
                        maximum=1.0, decimals=2, step=0.05),
        ControllerParam("fine_duty", "Fine duty (at threshold)", default=0.15,
                        minimum=0.01, maximum=1.0, decimals=2, step=0.01,
                        tooltip="Duty right at the coarse/fine boundary; it "
                                "tapers linearly to 0 as error -> 0."),
    )

    def compute(self, *, pressure, target, dt, elapsed):
        error = target - pressure
        if error <= 0:
            return 0.0
        v = self.values
        if error > v["coarse_threshold_torr"]:
            return v["coarse_duty"]
        return _clamp(v["fine_duty"] * (error / v["coarse_threshold_torr"]), 0.0, v["fine_duty"])


# ---------------------------------------------------------------------------
class HysteresisBandController(FillController):
    """Bang-bang whose band SHRINKS as the error shrinks, rather than staying
    fixed. Far from target it behaves like the naive baseline (open until
    roughly close); near target the band has narrowed, so it shuts off sooner
    and settles tighter instead of chattering across one wide band.

    LIMIT OF ANY ON/OFF SCHEME: this still only ever outputs duty 0 or 1, never
    a fraction. Its overshoot floor is bounded below by
    fill_rate * period_sec -- the gas one full-open PERIOD admits -- no matter
    how narrow the band gets, because the decision is made once per period, not
    continuously within it. Shrinking the band reduces chattering at the
    boundary; it does not by itself beat that floor. If this ends up
    overshooting about as much as BangBang on a given plant/period, that
    ceiling is why -- the fix is a SHORTER control period (Fill Test's
    period_sec), not a narrower band. OverdampedPID and Staged both output
    fractional duty and are not bound by this."""

    name = "hysteresis"
    description = "Shrinking hysteresis band -- bang-bang whose on/off threshold narrows near target."
    PARAMS = (
        ControllerParam("base_band_torr", "Band far from target", default=5.0,
                        minimum=0.05, maximum=500.0, decimals=3, step=0.5,
                        suffix=" Torr"),
        ControllerParam("min_band_torr", "Band at target", default=0.3,
                        minimum=0.01, maximum=100.0, decimals=3, step=0.05,
                        suffix=" Torr", tooltip="Floor the band shrinks to; "
                                "never narrower than this."),
        ControllerParam("full_scale_torr", "Shrink over", default=50.0,
                        minimum=0.1, maximum=2000.0, decimals=2, step=5.0,
                        suffix=" Torr", tooltip="Error span over which the band "
                                "shrinks from the far value to the near one."),
    )

    def compute(self, *, pressure, target, dt, elapsed):
        error = target - pressure
        if error <= 0:
            return 0.0
        v = self.values
        frac = _clamp(error / v["full_scale_torr"], 0.0, 1.0)
        band = max(v["min_band_torr"], v["base_band_torr"] * frac)
        return 1.0 if error > band else 0.0


# ---------------------------------------------------------------------------
CONTROLLERS: dict[str, type[FillController]] = {
    c.name: c for c in
    (BangBangController, OverdampedPIDController, StagedApproachController,
     HysteresisBandController)
}


def build_controller(name: str, **overrides) -> FillController:
    try:
        cls = CONTROLLERS[name]
    except KeyError:
        raise ValueError(f"Unknown fill controller {name!r}. "
                         f"Known: {sorted(CONTROLLERS)}")
    return cls(**overrides)
