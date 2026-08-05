"""A synthetic chamber-pressure response, for tuning fill controllers with no
gas hardware attached.

WHY THIS EXISTS. In --simulate mode, hw["SPT"].read() returns a static injected
value (see hardware/sensors.py) -- it has no dynamics at all, so every
controller in core/fill_control.py would look identical against it: duty
changes, the reading never moves. That is fine for exercising the rest of the
app, but it makes --simulate useless for the one thing this tab exists to do,
which is compare how differently the four control schemes approach a setpoint.

This model is deliberately simple and clearly labeled as synthetic everywhere
it surfaces (the GUI, log lines): a first-order lag on the commanded duty (the
valve and the gas transport between it and the sensor don't respond instantly)
feeding a linear fill rate, plus a small leak term, optional sensor noise, and
an optional pure dead time on the reading only.

    tau * d(duty_eff)/dt = duty_commanded - duty_eff
    dP/dt = fill_gain_torr_per_sec * duty_eff - leak_torr_per_sec
    reading(t) = pressure_torr(t - dead_time_sec) + noise

THE LAG IS THE POINT: it is what makes a naive bang-bang controller overshoot
here, exactly as its docstring warns it will on real hardware. Zero the lag
(lag_tau_sec = 0) and bang-bang stops overshooting, because there is no
detection delay for the "past target, close now" logic to be late reacting to.
That is a feature, not a bug -- it demonstrates that overshoot comes from the
lag existing at all, not from any one gain choice.

LAG VS. DEAD TIME -- NOT THE SAME THING. `lag_tau_sec` is an exponential
response (the true pressure itself rises smoothly toward where duty is
pushing it); `dead_time_sec` is a pure time-shift on the READING only -- the
true pressure state (`pressure_torr`) moves in real time, but what a
controller sees is what the state was `dead_time_sec` ago. This is what
SPT's actual reporting delay looks like, and it is what motivates
core.fill_control.SmithPredictorController: an ordinary PID reacting to a
reading that lags reality by nearly a full control period behaves very
differently than one reacting to an undelayed reading, no matter how it's
tuned -- see that controller's docstring.

This is NEVER used against real hardware. It exists purely so a controller can
be shaped up before the first real test, at which point core.sensing.SPT
readings (through hw["SPT"]) take over entirely.
"""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass
class SimulatedFillPlant:
    fill_gain_torr_per_sec: float = 8.0     # dP/dt at duty_eff = 1
    leak_torr_per_sec: float = 0.0
    lag_tau_sec: float = 1.5                # valve/transport response lag
    dead_time_sec: float = 0.0              # pure delay on the READING only
    noise_std_torr: float = 0.05
    pressure_torr: float = 0.0
    seed: int | None = None

    def __post_init__(self):
        self._duty_eff = 0.0
        self._rng = random.Random(self.seed)
        self._t = 0.0
        self._history = [(0.0, self.pressure_torr)]   # (t, true pressure), oldest first

    def reset(self, start_pressure_torr: float = 0.0):
        self.pressure_torr = start_pressure_torr
        self._duty_eff = 0.0
        self._t = 0.0
        self._history = [(0.0, start_pressure_torr)]

    def step(self, duty_commanded: float, dt: float) -> float:
        """Advance the plant by dt seconds under the given commanded duty
        (0..1) and return the (possibly delayed, possibly noisy) reading.
        `pressure_torr` always holds the true, undelayed, noise-free state --
        the delay/noise only affect what a controller is told the state is."""
        duty_commanded = max(0.0, min(1.0, duty_commanded))
        if self.lag_tau_sec > 0 and dt > 0:
            alpha = dt / (self.lag_tau_sec + dt)
            self._duty_eff += (duty_commanded - self._duty_eff) * alpha
        else:
            self._duty_eff = duty_commanded

        dp = (self.fill_gain_torr_per_sec * self._duty_eff - self.leak_torr_per_sec) * dt
        self.pressure_torr = max(0.0, self.pressure_torr + dp)
        self._t += dt
        self._history.append((self._t, self.pressure_torr))

        reading = self._delayed_reading()
        if self.noise_std_torr > 0:
            return reading + self._rng.gauss(0.0, self.noise_std_torr)
        return reading

    def _delayed_reading(self) -> float:
        if self.dead_time_sec <= 0:
            return self.pressure_torr
        target_t = self._t - self.dead_time_sec
        hist = self._history
        # drop old samples, but always keep one at/before target_t to interpolate from
        while len(hist) > 2 and hist[1][0] <= target_t:
            hist.pop(0)
        t0, p0 = hist[0]
        if target_t <= t0:
            return p0
        for t1, p1 in hist[1:]:
            if t1 >= target_t:
                return p0 if t1 == t0 else p0 + (p1 - p0) * (target_t - t0) / (t1 - t0)
            t0, p0 = t1, p1
        return hist[-1][1]
