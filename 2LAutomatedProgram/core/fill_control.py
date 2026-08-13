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

SIX SCHEMES, from naive to increasingly overshoot-aware:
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
  * SmithPredictorController  -- PID driven by a dead-time-compensated model
                                 prediction instead of the raw reading, for
                                 plants (like SPT) with a known, significant
                                 sensor/reporting delay -- see its own
                                 docstring for why plain PID struggles there.
  * PredictiveSmithController -- SmithPredictor plus a feed-forward gas-flow
                                 cap: predicts the pressure rise EACH PERIOD's
                                 own open time would cause and shrinks duty
                                 rather than commit to a period that would
                                 overshoot target -- see its own docstring for
                                 why Smith predictor alone still overshoots.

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
class SmithPredictorController(FillController):
    """PID, but driven by a dead-time-compensated PREDICTION of pressure
    instead of the raw sensor reading.

    WHY PLAIN PID STRUGGLES HERE. SPT's reading is delayed by roughly
    model_dead_time_sec behind the true pressure -- by the time a change
    shows up in `pressure`, it already happened that long ago. A control
    period of the same order as that delay (2s period vs. ~2s dead time,
    the case that motivated this scheme) means PID is essentially always
    reacting to what the plant was doing a FULL PERIOD AGO, not what it's
    doing now. Its derivative term makes this worse, not better -- it's
    estimating the slope of already-stale data, which is a large part of
    why OverdampedPIDController looks twitchy/oscillatory here rather than
    smoothly converging: see core.fill_control's PID vs. this class for a
    direct comparison, and try kd=0 on the plain PID first if you just want
    a quick sanity check that dead time -- not gain tuning -- is the cause.

    THE FIX (Smith predictor, a standard dead-time compensation technique).
    Keep an internal model of the plant driven by the SAME commanded duties
    this controller has been issuing (model_gain_torr_per_sec /
    model_tau_sec mirror fill_plant_sim.py's fill_gain/lag_tau -- set them to
    match the real system, or the Simulated plant box's values when tuning
    in --simulate). That model gives two numbers every period:
      * p_model      -- the model's estimate of TRUE pressure right now,
                        with no delay, built by integrating the model
                        forward using the duties actually commanded.
      * p_model_delayed -- what that same model predicted model_dead_time_sec
                        ago (looked up from its own short history), i.e. what
                        the model expects THIS period's real sensor reading
                        to say, when it eventually arrives delayed.
    The gap between the just-arrived (delayed) reading and p_model_delayed is
    the model's error -- how wrong the model's own dynamics are, independent
    of the delay itself. Adding that gap to p_model gives a dead-time-
    compensated estimate of pressure RIGHT NOW:

        p_hat = p_model + (pressure_measured - p_model_delayed)

    PID then runs on `target - p_hat` instead of `target - pressure`, so it's
    reacting to an undelayed (model-corrected) estimate rather than a stale
    reading. A perfect model with zero mismatch reduces the correction term
    to zero and this becomes pure model-following, which is why the model
    parameters matter: a badly mismatched model reintroduces the same lag
    problem it's meant to remove.
    """

    name = "smith_predictor"
    description = ("Smith predictor -- PID driven by a dead-time-compensated model "
                    "prediction, for a plant with significant sensor delay.")
    PARAMS = (
        ControllerParam("kp", "Kp", default=0.015, minimum=0.0, maximum=10.0,
                        decimals=5, step=0.001, suffix=" duty/Torr"),
        ControllerParam("ki", "Ki", default=0.0008, minimum=0.0, maximum=5.0,
                        decimals=6, step=0.0005, suffix=" duty/(Torr·s)"),
        ControllerParam("kd", "Kd", default=0.0, minimum=0.0, maximum=10.0,
                        decimals=5, step=0.001, suffix=" duty·s/Torr",
                        tooltip="Derivative is on the dead-time-compensated "
                                "estimate here, not the raw reading, so it's "
                                "safer than on plain PID -- but 0 is still "
                                "the sane default to start tuning from."),
        ControllerParam("duty_max", "Max duty", default=0.5, minimum=0.01,
                        maximum=1.0, decimals=2, step=0.05,
                        tooltip="With dead time compensated, this can likely "
                                "go higher than OverdampedPID's default "
                                "safely -- it's kept matched to that baseline "
                                "here specifically so the two are comparable "
                                "on the SAME gains (see the module's overshoot "
                                "test in tests_manual/check_fill_control.py)."),
        ControllerParam("integral_limit", "Integral clamp", default=200.0,
                        minimum=0.0, maximum=1e6, decimals=1, step=10.0,
                        suffix=" Torr·s"),
        ControllerParam("model_gain_torr_per_sec", "Model fill gain", default=8.0,
                        minimum=0.01, maximum=1000.0, decimals=2, step=0.5,
                        suffix=" Torr/s", tooltip="Estimated dP/dt at duty=1 -- "
                                "match the real system, or the Simulated plant "
                                "box's Fill gain when tuning in --simulate."),
        ControllerParam("model_tau_sec", "Model response lag", default=1.5,
                        minimum=0.0, maximum=60.0, decimals=2, step=0.1,
                        suffix=" s", tooltip="Estimated valve/gas-transport lag "
                                "-- NOT the dead time. Matches the Simulated "
                                "plant box's Response lag (tau)."),
        ControllerParam("model_dead_time_sec", "Model sensor dead time", default=2.0,
                        minimum=0.0, maximum=60.0, decimals=2, step=0.1,
                        suffix=" s", tooltip="Estimated pure reporting delay "
                                "between a real pressure change and SPT "
                                "reflecting it -- what this scheme exists to "
                                "cancel out."),
    )

    def reset(self):
        self._integral = 0.0
        self._prev_error = None
        self._duty_eff_model = 0.0
        self._p_model = 0.0
        self._history: list[tuple[float, float]] = []
        self._last_duty = 0.0
        self._seeded = False

    def compute(self, *, pressure, target, dt, elapsed):
        v = self.values

        if not self._seeded:
            seed = pressure if pressure is not None else target
            self._p_model = seed
            self._history = [(elapsed, seed)]
            self._seeded = True

        # advance the model using the duty actually commanded last period --
        # that's what produced the real pressure change now being read.
        if v["model_tau_sec"] > 0 and dt > 0:
            alpha = dt / (v["model_tau_sec"] + dt)
            self._duty_eff_model += (self._last_duty - self._duty_eff_model) * alpha
        else:
            self._duty_eff_model = self._last_duty
        self._p_model += v["model_gain_torr_per_sec"] * self._duty_eff_model * dt

        now = elapsed + dt
        self._history.append((now, self._p_model))
        p_model_delayed = self._model_at(now - v["model_dead_time_sec"])

        bias = 0.0 if pressure is None else (pressure - p_model_delayed)
        p_hat = self._p_model + bias

        error = target - p_hat
        if error <= 0:
            self._integral = 0.0
            self._prev_error = 0.0
            duty = 0.0
        else:
            self._integral = _clamp(self._integral + error * dt,
                                    -v["integral_limit"], v["integral_limit"])
            derivative = 0.0 if (self._prev_error is None or dt <= 0) \
                else (error - self._prev_error) / dt
            self._prev_error = error
            duty = v["kp"] * error + v["ki"] * self._integral + v["kd"] * derivative
            duty = _clamp(duty, 0.0, v["duty_max"])

        duty = self._apply_flow_cap(duty, p_hat=p_hat, target=target, dt=dt)
        self._last_duty = duty
        return duty

    def _apply_flow_cap(self, duty, *, p_hat, target, dt):
        """Hook for subclasses: given the duty PID would otherwise commit to,
        optionally shrink it. No-op here -- see PredictiveSmithController."""
        return duty

    def _model_at(self, t: float) -> float:
        """Interpolate the model's own pressure history at time t (used to
        find what the model predicted model_dead_time_sec ago)."""
        hist = self._history
        while len(hist) > 2 and hist[1][0] <= t:
            hist.pop(0)
        t0, p0 = hist[0]
        if t <= t0:
            return p0
        for t1, p1 in hist[1:]:
            if t1 >= t:
                return p0 if t1 == t0 else p0 + (p1 - p0) * (t - t0) / (t1 - t0)
            t0, p0 = t1, p1
        return hist[-1][1]


# ---------------------------------------------------------------------------
class PredictiveSmithController(SmithPredictorController):
    """Smith predictor PLUS a feed-forward gas-flow cap: before committing to
    a duty, predict the pressure rise THIS PERIOD's open time would itself
    cause -- solenoid-open -> expected dP, from the same fill-rate model the
    Smith predictor already keeps -- and refuse any duty that would carry the
    dead-time-compensated estimate past target by the end of the period.

    WHY SMITH PREDICTOR ALONE STILL OVERSHOOTS. Smith predictor fixes what the
    controller BELIEVES the pressure is RIGHT NOW (p_hat) -- it cancels the
    sensor's dead time out of the current estimate. It does nothing about GAS
    ALREADY IN MOTION that hasn't shown up as pressure yet: GCV's commanded
    duty doesn't take effect instantly -- model_tau_sec's lag means the
    EFFECTIVE duty driving the plant right now is still relaxing toward
    whatever was last commanded, and even a fresh command of duty=0 doesn't
    stop that -- it just starts the effective duty decaying back toward 0
    over roughly model_tau_sec more. Every bit of that decaying tail is more
    gas still coming, on top of THIS period's own admission. p_hat correctly
    says "not there yet, so open a bit," the valve opens, and by the time the
    momentum already spinning up (from this period AND the decay tail left
    over after it) has fully landed, it overshoots -- which is exactly the
    "pauses just before threshold, then opens and overshoots" failure mode:
    the controller was right about where things stood right then, but had no
    model of how much MORE was still going to arrive from what it was about
    to command. Shrinking gains only trades this off against how long the
    approach takes; it does not remove it, because plain Smith predictor never
    predicts the EVENTUAL settled pressure, only corrects the current one.

    THE FIX: a gas-flow predictor. Reuse the same duty_eff/tau lag model
    SmithPredictorController's internal plant already keeps (self._duty_eff_
    model), and predict the EVENTUAL settled pressure -- p_hat plus this
    period's own admission plus the full decay tail of momentum left after
    it -- if duty `d` were commanded now and 0 forever after:

        u1(d)     = u0 + (d - u0) * alpha          # duty_eff at period's end
        eventual  = p_hat + gain*dt*(u0+u1)/2       # this period's admission
                          + gain*tau*u1              # decay tail after it

    (u0 is the effective duty already in motion; alpha is the same one-step
    blend factor the internal model uses. The two integral terms are: a
    trapezoidal estimate of gas admitted while duty_eff blends from u0 toward
    d across the period, plus gain*tau*u1 -- the standard total area under an
    exponential decay from u1 back to 0, i.e. everything still to land after
    the valve shuts.) Solving eventual(d) = target - safety_margin for d gives
    a closed-form cap, clamped to [0, PID's own duty] (this only ever SHRINKS
    what PID asked for) and to [0, duty_max]. safety_margin_torr biases the
    cap to land slightly short of target: landing short costs one more
    period of dosing, landing over cannot be undone through GCV alone, so
    ties go to short. With model_tau_sec == 0 (no lag to carry momentum) this
    collapses to the simple one-period cap gain*d*dt == headroom.
    """

    name = "predictive_smith"
    description = ("Smith predictor + gas-flow cap -- predicts each period's own "
                    "pressure rise from solenoid-open time and shrinks duty rather "
                    "than let it overshoot target by period's end.")
    PARAMS = SmithPredictorController.PARAMS + (
        ControllerParam("safety_margin_torr", "Safety margin", default=0.2,
                        minimum=0.0, maximum=100.0, decimals=3, step=0.05,
                        suffix=" Torr", tooltip="The flow cap targets this far "
                                "below target rather than exactly at it -- "
                                "landing short just costs one more period; "
                                "landing over cannot be undone through GCV alone."),
        ControllerParam("closing_fraction", "Closing fraction", default=1.0,
                        minimum=0.05, maximum=1.0, decimals=2, step=0.05,
                        tooltip="Scales the cap's solved duty down by this "
                                "much AFTER solving for the duty that would "
                                "land at target - safety_margin. Unlike the "
                                "margin (which only shifts the target the cap "
                                "solves for), this hedges against the model "
                                "itself being wrong -- e.g. 0.8 means 'only "
                                "commit to 80% of what the model says is "
                                "needed,' leaving the rest for another period's "
                                "reassessment even if model_gain/model_tau_sec "
                                "turn out to be off. 1.0 (default) reproduces "
                                "the old plain safety-margin behavior."),
    )

    def _apply_flow_cap(self, duty, *, p_hat, target, dt):
        v = self.values
        if duty <= 0.0 or dt <= 0:
            return duty
        gain = v["model_gain_torr_per_sec"]
        tau = v["model_tau_sec"]
        if gain <= 0:
            return duty
        target_hat = target - v["safety_margin_torr"]
        u0 = self._duty_eff_model

        closing_fraction = v["closing_fraction"]

        if tau <= 0:
            # No lag to carry momentum -- this period's admission is the
            # whole story, same as the plain one-period cap.
            headroom = target_hat - p_hat
            duty_cap = headroom / (gain * dt) if headroom > 0 else 0.0
            duty_cap *= closing_fraction
            return _clamp(min(duty, duty_cap), 0.0, v["duty_max"])

        alpha = dt / (tau + dt)
        # eventual(d) = p_hat + gain*dt*(u0 + u1)/2 + gain*tau*u1, u1 = u0 + (d-u0)*alpha
        # Solve eventual(d) = target_hat for d.
        coeff_this_period = gain * dt / 2.0
        coeff_tail = gain * tau
        eventual_at_u0 = p_hat + coeff_this_period * u0 + (coeff_this_period + coeff_tail) * u0
        slope = (coeff_this_period + coeff_tail) * alpha
        if slope <= 0:
            return duty
        duty_cap = (target_hat - eventual_at_u0) / slope + u0
        duty_cap *= closing_fraction
        return _clamp(min(duty, duty_cap), 0.0, v["duty_max"])


# ---------------------------------------------------------------------------
CONTROLLERS: dict[str, type[FillController]] = {
    c.name: c for c in
    (BangBangController, OverdampedPIDController, StagedApproachController,
     HysteresisBandController, SmithPredictorController, PredictiveSmithController)
}


def build_controller(name: str, **overrides) -> FillController:
    try:
        cls = CONTROLLERS[name]
    except KeyError:
        raise ValueError(f"Unknown fill controller {name!r}. "
                         f"Known: {sorted(CONTROLLERS)}")
    return cls(**overrides)
