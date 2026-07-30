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
feeding a linear fill rate, plus a small leak term and optional sensor noise.

    tau * d(duty_eff)/dt = duty_commanded - duty_eff
    dP/dt = fill_gain_torr_per_sec * duty_eff - leak_torr_per_sec

THE LAG IS THE POINT: it is what makes a naive bang-bang controller overshoot
here, exactly as its docstring warns it will on real hardware. Zero the lag
(lag_tau_sec = 0) and bang-bang stops overshooting, because there is no
detection delay for the "past target, close now" logic to be late reacting to.
That is a feature, not a bug -- it demonstrates that overshoot comes from the
lag existing at all, not from any one gain choice.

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
    noise_std_torr: float = 0.05
    pressure_torr: float = 0.0
    seed: int | None = None

    def __post_init__(self):
        self._duty_eff = 0.0
        self._rng = random.Random(self.seed)

    def reset(self, start_pressure_torr: float = 0.0):
        self.pressure_torr = start_pressure_torr
        self._duty_eff = 0.0

    def step(self, duty_commanded: float, dt: float) -> float:
        """Advance the plant by dt seconds under the given commanded duty
        (0..1) and return the (possibly noisy) reading. `pressure_torr` holds
        the true, noise-free state for anything that needs it exactly."""
        duty_commanded = max(0.0, min(1.0, duty_commanded))
        if self.lag_tau_sec > 0 and dt > 0:
            alpha = dt / (self.lag_tau_sec + dt)
            self._duty_eff += (duty_commanded - self._duty_eff) * alpha
        else:
            self._duty_eff = duty_commanded

        dp = (self.fill_gain_torr_per_sec * self._duty_eff - self.leak_torr_per_sec) * dt
        self.pressure_torr = max(0.0, self.pressure_torr + dp)

        if self.noise_std_torr > 0:
            return self.pressure_torr + self._rng.gauss(0.0, self.noise_std_torr)
        return self.pressure_torr
