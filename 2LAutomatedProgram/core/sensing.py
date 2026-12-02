"""Sensor-driven waits and the dosing (fill-to-pressure) hook.

All helpers take the RunContext so they poll interruptibly (operator abort).
Virtual walkthroughs keep fixed measurement windows but skip reading pressure
or waiting for thresholds; terms such as a dose timeout are limits, not delays.
Real runs poll every `global.sensor_poll_sec` (overridable per call).

dose_to_pressure() is the metering step every appendix that fills goes through.
It is no longer a naive open/poll/close fill: it runs the ACTIVE FILL SCHEME the
operator selected on the Fill Testing tab (core/fill_scheme_prefs.py) through
the same closed loop that tab uses (core/fill_test_runner.py). Appendix F and G
call it unchanged, as always -- what changed is what it does inside.
"""

from __future__ import annotations

import logging
import time

from core import fill_scheme_prefs
from core.context import AbortedProcedure  # noqa: F401  (re-exported for callers)
from core.fill_test_runner import (
    FillTestCeilingBreach,
    FillTestConfig,
    FillTestRunner,
)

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
    if ctx.paced_walkthrough:
        ctx.check_abort()
        ctx.narrate(f"[VIRTUAL] Skipping pressure threshold check ({desc}); no pressure model.")
        return None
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
    if ctx.paced_walkthrough:
        # A real check takes at least one sample interval; without a pressure
        # model there is no basis for waiting for additional samples.
        duration = min(log_interval, timeout) if timeout is not None else log_interval
        ctx.narrate(f"[VIRTUAL] Waiting {duration:g}s (one stabilization interval); "
                    "no pressure check will be made.")
        ctx.sleep(duration)
        return None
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
    if ctx.paced_walkthrough:
        ctx.narrate(f"[VIRTUAL] Waiting {duration_sec:g}s for the leak-check window; "
                    "no leak rate will be measured.")
        ctx.sleep(duration_sec)
        return None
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
# Dosing -- runs the operator's ACTIVE FILL SCHEME
# ---------------------------------------------------------------------------
# Fallback dose timeout when the caller passes none. Matches the Fill Testing
# tab's own default and add_gas_reactants/add_liquid_reactants'
# dose_timeout_sec, so an appendix that forgets the key still gets a bounded
# dose rather than an open-ended one.
DEFAULT_DOSE_TIMEOUT_SEC = 300.0


def dose_to_pressure(ctx, valve, sensor, target_pressure, *,
                     tolerance=0.5, timeout=None, scheme_path=None):
    """Fill the chamber to `target_pressure` (Torr) by admitting through `valve`,
    watching `sensor`. Returns the final pressure reading.

    HOW IT FILLS. Whatever the operator saved as the active fill scheme --
    scheme name plus that scheme's own parameter values, from
    config/fill_scheme.yaml (core/fill_scheme_prefs.py) -- is instantiated and
    driven by core.fill_test_runner.FillTestRunner.dose_only(). That is the same
    control loop, the same PWM realization and the same contiguous-pulse
    realization the Fill Testing tab tunes against, not a second implementation
    of them: a scheme that behaved a certain way on that tab behaves that way
    here. `tolerance` and `timeout` stay the PROCEDURE's requirements on the
    dose (timings.yaml: dose_tolerance_torr / dose_timeout_sec) and override
    anything the scheme file says, because they belong to the appendix, not to
    the control strategy.

    WHAT IT DOES NOT TOUCH. Only `valve`. The appendix opened SPTV / GIV / the
    supply valve (or LIPV) before calling and closes them after; this closes
    `valve` on every exit path, including exceptions and abort, and nothing
    else. It also does not take hw.actuation_lock -- the ProcedureEngine
    already holds it for the whole job on this very thread, and it is not
    reentrant. See FillTestRunner.dose_only() for both invariants in full.

    SAFETY. The absolute pressure ceiling (fill_test_runner's
    ABSOLUTE_PRESSURE_CEILING_TORR, checked against the RAW sensor reading, not
    against any scheme's model estimate) applies here exactly as it does to a
    fill test, and a breach raises FillTestCeilingBreach rather than being
    reported as a merely-unsuccessful dose.

    RAISES: TimeoutError if the dose did not reach target within `timeout`;
    FillTestCeilingBreach on a ceiling breach; RuntimeError if the loop could
    not run at all (e.g. the sensor stopped reading); AbortedProcedure if the
    operator aborts mid-dose. Returns normally for a settled dose and for a
    plateaued one (valve shut, pressure stopped moving) -- the latter is an
    overshoot the appendix's own settle/leak steps will see and report, and
    since the dosing valve cannot remove gas there is nothing further to do
    about it here except say so loudly.

    :param scheme_path: override for config/fill_scheme.yaml. Only the checks
                        pass this (so a test never reads or writes the bench's
                        real selection); procedures leave it None.
    """
    if ctx.paced_walkthrough:
        ctx.check_abort()
        ctx.narrate(f"[VIRTUAL] Skipping pressure-controlled dosing via {valve.label}; "
                    "no pressure model.")
        return None
    if ctx.simulate:
        ctx.log(f"[SIM] dose_to_pressure({valve.label} -> {target_pressure} Torr) short-circuited.")
        return _read(sensor)

    active = fill_scheme_prefs.load(scheme_path, log_fn=ctx.log)
    if active.is_fallback:
        # Loud, on the operator's screen, not just in the log file: the fill
        # about to happen is NOT the one they tuned.
        ctx.error(f"No usable active fill scheme -- dosing with the "
                  f"'{active.scheme}' fallback. Save a scheme from the Fill "
                  f"Testing tab to control this.")
    ctx.narrate(f"Dosing via {valve.label} to {target_pressure:g} Torr using "
                f"{active.headline()}.")
    ctx.log(f"[dose] scheme params: {active.params_text()} | {active.timing_text()} "
            f"| tolerance={tolerance:g} Torr")

    cfg = FillTestConfig(
        supply_valve=getattr(valve, "label", ""),   # unused by dose_only; kept for the record
        target_pressure_torr=target_pressure,
        period_sec=active.period_sec,
        pwm_switch_sec=active.pwm_switch_sec,
        tolerance_torr=tolerance,
        settle_periods=active.settle_periods,
        manifold_fill_wait_sec=0.0,                 # the appendix already waited
        timeout_sec=timeout if timeout is not None else DEFAULT_DOSE_TIMEOUT_SEC,
    )
    runner = FillTestRunner(
        None, cfg, active.build(),
        skip_waits=ctx.skip_waits,
        log_fn=ctx.log, narrate_fn=ctx.narrate,
        abort_check_fn=ctx.check_abort,
    )
    result = runner.dose_only(valve, sensor)

    if result.stopped_reason == "ceiling_breach":
        raise FillTestCeilingBreach(result.error_message)
    if result.stopped_reason == "error":
        raise RuntimeError(f"Dose via {valve.label} failed: {result.error_message}")
    if result.stopped_reason == "aborted":
        # Only reachable if something aborted the runner directly; ctx aborts
        # raise AbortedProcedure out of the loop instead of landing here.
        raise AbortedProcedure(f"Dose via {valve.label} aborted.")
    if result.stopped_reason == "timeout":
        raise TimeoutError(
            f"Dose via {valve.label} did not reach {target_pressure:g} Torr "
            f"within {cfg.timeout_sec:g}s (last={result.final_pressure_torr}).")
    if result.stopped_reason == "plateaued":
        ctx.error(f"Dose via {valve.label} settled OUTSIDE tolerance at "
                  f"{result.final_pressure_torr} Torr (target {target_pressure:g} "
                  f"+/- {tolerance:g}, peak {result.peak_pressure_torr}). The "
                  f"valve is shut and cannot remove gas -- retune the active "
                  f"fill scheme on the Fill Testing tab.")

    ctx.narrate(f"Dose complete: {sensor.label}={result.final_pressure_torr} Torr "
                f"(peak {result.peak_pressure_torr}, {len(result.samples)} cycles).")
    return result.final_pressure_torr
