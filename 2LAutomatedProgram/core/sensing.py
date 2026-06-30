import logging
import time

from core.context import is_soft_test, sleep

logger = logging.getLogger(__name__)


def _read_all(sensors):
    return [s.read() for s in sensors]


def wait_until_below(sensors, threshold, poll_interval=1.0, timeout=None):
    if is_soft_test():
        readings = _read_all(sensors)
        logger.debug("[SOFT TEST] wait_until_below skipped → %s", readings)
        return readings
    elapsed = 0.0
    while True:
        readings = _read_all(sensors)
        if all(r < threshold for r in readings):
            return readings
        if timeout is not None and elapsed >= timeout:
            raise TimeoutError(f"Timed out waiting for {[s.label for s in sensors]} to read below {threshold}")
        time.sleep(poll_interval)
        elapsed += poll_interval


def wait_until_above(sensors, threshold, poll_interval=1.0, timeout=None):
    if is_soft_test():
        readings = _read_all(sensors)
        logger.debug("[SOFT TEST] wait_until_above skipped → %s", readings)
        return readings
    elapsed = 0.0
    while True:
        readings = _read_all(sensors)
        if all(r > threshold for r in readings):
            return readings
        if timeout is not None and elapsed >= timeout:
            raise TimeoutError(f"Timed out waiting for {[s.label for s in sensors]} to read above {threshold}")
        time.sleep(poll_interval)
        elapsed += poll_interval


def wait_until_near(sensors, target, tolerance, poll_interval=1.0, timeout=None):
    if is_soft_test():
        readings = _read_all(sensors)
        logger.debug("[SOFT TEST] wait_until_near skipped → %s", readings)
        return readings
    elapsed = 0.0
    while True:
        readings = _read_all(sensors)
        if all(abs(r - target) <= tolerance for r in readings):
            return readings
        if timeout is not None and elapsed >= timeout:
            raise TimeoutError(
                f"Timed out waiting for {[s.label for s in sensors]} to read near {target}+/-{tolerance}"
            )
        time.sleep(poll_interval)
        elapsed += poll_interval


def wait_until_normalized(sensors, agreement_tolerance=0.05, stable_checks=3, poll_interval=1.0):
    """Wait until readings across sensors agree with each other.

    TODO: "normalize" is not precisely defined in the procedure doc - tune
    agreement_tolerance/stable_checks once real sensor behavior is known.
    """
    if is_soft_test():
        readings = _read_all(sensors)
        logger.debug("[SOFT TEST] wait_until_normalized skipped → %s", readings)
        return readings
    consistent = 0
    while consistent < stable_checks:
        readings = _read_all(sensors)
        if max(readings) - min(readings) <= agreement_tolerance:
            consistent += 1
        else:
            consistent = 0
        time.sleep(poll_interval)
    return _read_all(sensors)


def wait_until_steady(sensors, rate_threshold_per_min, log_interval, poll_interval=1.0):
    """Wait until the rate of pressure change is below threshold (Torr/min),
    logging readings each interval (procedure requires logging every minute).
    """
    if is_soft_test():
        readings = _read_all(sensors)
        logger.debug("[SOFT TEST] wait_until_steady skipped → %s", readings)
        return readings
    last_readings = _read_all(sensors)
    last_time = time.time()
    while True:
        sleep(log_interval)
        readings = _read_all(sensors)
        now = time.time()
        dt_min = (now - last_time) / 60.0
        rates = [abs(r - lr) / dt_min for r, lr in zip(readings, last_readings)]
        logger.info(f"Pressure readings: {readings}, rates (Torr/min): {rates}")
        if all(r <= rate_threshold_per_min for r in rates):
            return readings
        last_readings = readings
        last_time = now


def pressure_within_tolerance(sensors, target, tolerance=0.5):
    readings = _read_all(sensors)
    return all(abs(r - target) <= tolerance for r in readings)


def fill_to_pressure_pid(sensors, target, **kwargs):
    """TODO: implement real partial-pressure dosing with PID control of the
    relevant inlet valve. Steps F and G both call this to dose gas/liquid up
    to a target partial pressure.
    """
    if is_soft_test():
        logger.debug("[SOFT TEST] fill_to_pressure_pid skipped (target=%s Torr)", target)
        return
    raise NotImplementedError("PID dosing control not yet implemented")
