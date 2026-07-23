"""Sensor-driven waits and the dosing (fill-to-pressure) hook.

All helpers take the RunContext so they poll interruptibly (operator abort) and
short-circuit in simulate mode (where sensor values are static/injected and a
real threshold might never be crossed). Real runs poll the sensor every
`global.sensor_poll_sec` (overridable per call).

dose_to_pressure() is the seam for the FUTURE PID/PWM fill controller. Today it
does a naive open-valve / poll-until-target / close-valve fill. When the PID
work happens, only this function's body changes -- Appendix F and G call it
unchanged.
"""

from __future__ import annotations

import logging
import time

from core.context import AbortedProcedure  # noqa: F401  (re-exported for callers)

logger = logging.getLogger(__name__)


def _poll_interval(ctx, override):
    if override is not None:
        return override
    return ctx.timings.get("global", {}).get("sensor_poll_sec", 1.0)


def _read(sensor):
    return sensor.read()


def wait_until_below(ctx, sensor, threshold, *, poll_interval=None, timeout=None):
    """Block until sensor < threshold. Returns the final reading."""
    return _wait(ctx, sensor, lambda v: v is not None and v < threshold,
                 poll_interval, timeout, f"{sensor.label} < {threshold}")


def wait_until_above(ctx, sensor, threshold, *, poll_interval=None, timeout=None):
    return _wait(ctx, sensor, lambda v: v is not None and v > threshold,
                 poll_interval, timeout, f"{sensor.label} > {threshold}")


def wait_until_near(ctx, sensor, target, tolerance, *, poll_interval=None, timeout=None):
    return _wait(ctx, sensor, lambda v: v is not None and abs(v - target) <= tolerance,
                 poll_interval, timeout, f"{sensor.label} within {tolerance} of {target}")


def _wait(ctx, sensor, predicate, poll_interval, timeout, desc):
    interval = _poll_interval(ctx, poll_interval)
    if ctx.simulate:
        reading = _read(sensor)
        ctx.log(f"[SIM] wait ({desc}) short-circuited -> {reading}")
        return reading

    ctx.narrate(f"Waiting until {desc}...")
    start = time.monotonic()
    while True:
        ctx.check_abort()
        reading = _read(sensor)
        if predicate(reading):
            ctx.narrate(f"Reached: {desc} ({sensor.label}={reading}).")
            return reading
        if timeout is not None and (time.monotonic() - start) >= timeout:
            raise TimeoutError(f"Timed out waiting for {desc} (last={reading}).")
        ctx.sleep(interval)


def wait_until_steady(ctx, sensor, rate_threshold_per_min, log_interval, *, timeout=None):
    """Block until |dP/dt| < rate_threshold_per_min, logging the reading every
    log_interval seconds (procedure requires logging pressure each minute during
    stabilization). Returns the final reading."""
    if ctx.simulate:
        reading = _read(sensor)
        ctx.log(f"[SIM] wait_until_steady short-circuited -> {reading}")
        return reading

    ctx.narrate(f"Waiting for {sensor.label} to stabilize "
                f"(< {rate_threshold_per_min} Torr/min)...")
    last = _read(sensor)
    last_t = time.monotonic()
    start = last_t
    while True:
        ctx.check_abort()
        ctx.sleep(log_interval)
        reading = _read(sensor)
        now = time.monotonic()
        if reading is None or last is None:
            ctx.log(f"{sensor.label}: no reading during stabilization.")
            last, last_t = reading, now
            continue
        dt_min = (now - last_t) / 60.0
        rate = abs(reading - last) / dt_min if dt_min > 0 else 0.0
        ctx.log(f"{sensor.label}={reading:.4g} Torr, rate={rate:.4g} Torr/min")
        if rate <= rate_threshold_per_min:
            return reading
        if timeout is not None and (now - start) >= timeout:
            raise TimeoutError(f"{sensor.label} did not stabilize within {timeout}s.")
        last, last_t = reading, now


def measure_leak_rate(ctx, sensor, duration_sec):
    """Record pressure climb over a fixed window and return Torr/min.
    Used by Vacuum Test (B) and Add Gas Reactants (G)."""
    if ctx.simulate:
        ctx.log(f"[SIM] measure_leak_rate({duration_sec}s) -> 0.0")
        return 0.0
    p0 = _read(sensor)
    t0 = time.monotonic()
    ctx.sleep(duration_sec)
    p1 = _read(sensor)
    t1 = time.monotonic()
    if p0 is None or p1 is None:
        ctx.log("Leak-rate measurement failed (missing reading).")
        return None
    dt_min = (t1 - t0) / 60.0
    rate = (p1 - p0) / dt_min if dt_min > 0 else 0.0
    ctx.log(f"Leak rate: {rate:.4g} Torr/min (dP={p1 - p0:.4g} over {duration_sec}s)")
    return rate


# ---------------------------------------------------------------------------
# Dosing hook -- FUTURE PID/PWM CONTROLLER GOES HERE
# ---------------------------------------------------------------------------
_dose_warned = False


def dose_to_pressure(ctx, valve, sensor, target_pressure, *,
                     tolerance=0.5, timeout=None):
    """Fill the chamber to `target_pressure` (Torr) by admitting through `valve`,
    watching `sensor`. Returns the final pressure reading.

    CURRENT (placeholder) behavior: open the valve, poll until the reading
    reaches target within `tolerance`, close the valve. This is a naive
    bang-bang fill and WILL overshoot on a real system.

    FUTURE: replace this body with an overdamped PID / PWM loop that modulates
    `valve` off `sensor` readings each poll to converge on target without
    overshoot. Callers (Appendix F/G) do not change -- only this function.
    """
    global _dose_warned
    if not _dose_warned:
        ctx.log("[dose_to_pressure] naive threshold fill in use -- PID not yet implemented.")
        _dose_warned = True

    if ctx.simulate:
        ctx.log(f"[SIM] dose_to_pressure({valve.label} -> {target_pressure} Torr) short-circuited.")
        return _read(sensor)

    ctx.narrate(f"Dosing via {valve.label} to {target_pressure} Torr (naive fill)...")
    valve.open()
    try:
        reading = wait_until_above(
            ctx, sensor, target_pressure - tolerance, timeout=timeout
        )
    finally:
        valve.close()
    ctx.narrate(f"Dose complete: {sensor.label}={reading} Torr.")
    return reading
