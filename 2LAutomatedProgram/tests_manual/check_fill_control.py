"""Check the Fill Testing machinery: controllers, the simulated plant, the
runner's hardware sequence/safety, and mutual exclusion with ProcedureEngine.

No Qt, no real hardware. Runs against SimulatedRelayBackend + a synthetic plant,
with skip_waits=True so a 300s timeout completes in milliseconds.

Run:  python -m tests_manual.check_fill_control
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core.fill_control import CONTROLLERS, build_controller          # noqa: E402
from core.fill_plant_sim import SimulatedFillPlant                    # noqa: E402
from core.fill_test_runner import FillTestConfig, FillTestRunner      # noqa: E402
from hardware.registry import Hardware                                # noqa: E402
from hardware.relay_link import SimulatedRelayBackend                  # noqa: E402
from hardware.sensors import SensorHub                                 # noqa: E402
from procedures.engine import ProcedureEngine                          # noqa: E402
from procedures.jobs import Job, appendix_step                         # noqa: E402


def _fresh_hw():
    return Hardware(SimulatedRelayBackend())


def _plant(**overrides):
    defaults = dict(fill_gain_torr_per_sec=8.0, lag_tau_sec=1.5, noise_std_torr=0.0, seed=1)
    defaults.update(overrides)
    return SimulatedFillPlant(**defaults)


def main():
    hw = _fresh_hw()
    cfg = FillTestConfig(supply_valve="V6", target_pressure_torr=100.0, period_sec=1.0,
                        tolerance_torr=0.5, settle_periods=3, manifold_fill_wait_sec=0.0,
                        timeout_sec=180.0)

    # -- every controller runs, and always leaves every valve closed ---------
    for name in CONTROLLERS:
        runner = FillTestRunner(hw, cfg, build_controller(name), plant=_plant(),
                                skip_waits=True)
        result = runner.run()
        assert result.final_pressure_torr is not None, f"{name}: no final reading"
        assert result.stopped_reason in ("settled", "plateaued", "timeout"), \
            f"{name}: unexpected stop reason {result.stopped_reason}"
        for label in ("GCV", "GIV", "V6", "SPTV"):
            assert not hw[label].is_elevated, f"{name}: {label} left open"
    print(f"OK  all {len(CONTROLLERS)} controllers run and leave every valve closed")

    # -- lag increases overshoot; the lag-free floor is fill_rate*period ------
    lagged = FillTestRunner(hw, cfg, build_controller("bang_bang"),
                            plant=_plant(lag_tau_sec=1.5), skip_waits=True).run()
    no_lag = FillTestRunner(hw, cfg, build_controller("bang_bang"),
                           plant=_plant(lag_tau_sec=0.0), skip_waits=True).run()
    assert no_lag.overshoot_torr < lagged.overshoot_torr, \
        "removing lag should reduce overshoot"
    fine_cfg = FillTestConfig(supply_valve="V6", target_pressure_torr=100.0,
                             period_sec=0.1, tolerance_torr=0.5, settle_periods=3,
                             manifold_fill_wait_sec=0.0, timeout_sec=180.0)
    fine = FillTestRunner(hw, fine_cfg, build_controller("bang_bang"),
                         plant=_plant(lag_tau_sec=0.0), skip_waits=True).run()
    assert fine.overshoot_torr < no_lag.overshoot_torr, \
        "a 10x shorter period should shrink the on/off quantization floor"
    print(f"OK  lag mechanism: overshoot lag={lagged.overshoot_torr:.2f} > "
          f"no-lag={no_lag.overshoot_torr:.2f} > fine-period={fine.overshoot_torr:.2f}")

    # -- fractional-duty schemes beat pure on/off on the same laggy plant -----
    bb = FillTestRunner(hw, cfg, build_controller("bang_bang"), plant=_plant(),
                        skip_waits=True).run()
    pid = FillTestRunner(hw, cfg, build_controller("overdamped_pid"), plant=_plant(),
                         skip_waits=True).run()
    staged = FillTestRunner(hw, cfg, build_controller("staged"), plant=_plant(),
                           skip_waits=True).run()
    assert pid.overshoot_torr < bb.overshoot_torr
    assert staged.overshoot_torr < bb.overshoot_torr
    print(f"OK  fractional-duty schemes overshoot less than bang-bang: "
          f"bang-bang={bb.overshoot_torr:.2f}, PID={pid.overshoot_torr:.2f}, "
          f"staged={staged.overshoot_torr:.2f}")

    # -- Smith predictor cancels dead time; plain PID doesn't -----------------
    # Same PID gains on both, only the error signal differs (raw reading vs.
    # dead-time-compensated prediction). With zero dead time they must agree
    # exactly; as dead time grows, plain PID's overshoot should grow with it
    # while Smith predictor's should stay pinned near the zero-dead-time floor.
    same_gains = dict(kp=0.015, ki=0.0008, kd=0.0, duty_max=0.5, integral_limit=200.0)
    zero_delay_plant = _plant(dead_time_sec=0.0)
    pid_zero = FillTestRunner(hw, cfg, build_controller("overdamped_pid", **same_gains),
                              plant=zero_delay_plant, skip_waits=True).run()
    smith_zero = FillTestRunner(hw, cfg, build_controller(
        "smith_predictor", model_gain_torr_per_sec=8.0, model_tau_sec=1.5,
        model_dead_time_sec=0.0, **same_gains),
        plant=_plant(dead_time_sec=0.0), skip_waits=True).run()
    assert abs(pid_zero.overshoot_torr - smith_zero.overshoot_torr) < 0.05, \
        "with zero dead time, Smith predictor should match plain PID almost exactly"

    pid_delayed = FillTestRunner(hw, cfg, build_controller("overdamped_pid", **same_gains),
                                 plant=_plant(dead_time_sec=2.0), skip_waits=True).run()
    smith_delayed = FillTestRunner(hw, cfg, build_controller(
        "smith_predictor", model_gain_torr_per_sec=8.0, model_tau_sec=1.5,
        model_dead_time_sec=2.0, **same_gains),
        plant=_plant(dead_time_sec=2.0), skip_waits=True).run()
    assert smith_delayed.overshoot_torr < pid_delayed.overshoot_torr, \
        "Smith predictor should overshoot less than plain PID once there's real dead time"
    assert smith_delayed.overshoot_torr < smith_zero.overshoot_torr + 0.5, \
        "Smith predictor's overshoot should stay near the zero-dead-time floor"
    print(f"OK  Smith predictor cancels dead time: at 2s dead time, plain PID "
          f"overshoot={pid_delayed.overshoot_torr:.2f} Torr vs. "
          f"Smith={smith_delayed.overshoot_torr:.2f} Torr "
          f"(zero-dead-time floor={smith_zero.overshoot_torr:.2f} Torr)")

    # -- gas-flow cap: PredictiveSmith overshoots less than plain Smith -------
    smith_no_cap = FillTestRunner(hw, cfg, build_controller(
        "smith_predictor", model_gain_torr_per_sec=8.0, model_tau_sec=1.5,
        model_dead_time_sec=2.0, duty_max=1.0, kp=0.05, ki=0.0008, kd=0.0,
        integral_limit=200.0), plant=_plant(dead_time_sec=2.0), skip_waits=True).run()
    predictive = FillTestRunner(hw, cfg, build_controller(
        "predictive_smith", model_gain_torr_per_sec=8.0, model_tau_sec=1.5,
        model_dead_time_sec=2.0, duty_max=1.0, kp=0.05, ki=0.0008, kd=0.0,
        integral_limit=200.0, safety_margin_torr=0.2),
        plant=_plant(dead_time_sec=2.0), skip_waits=True).run()
    assert predictive.overshoot_torr < smith_no_cap.overshoot_torr, \
        "the gas-flow cap should overshoot less than Smith predictor alone " \
        f"(got predictive={predictive.overshoot_torr:.2f}, " \
        f"smith={smith_no_cap.overshoot_torr:.2f})"
    assert predictive.overshoot_torr < 0.5, \
        "the gas-flow cap should land at/near target, not merely improve on " \
        f"a bad baseline (got predictive={predictive.overshoot_torr:.2f} Torr)"
    print(f"OK  gas-flow cap reduces overshoot vs. Smith predictor alone: "
          f"Smith={smith_no_cap.overshoot_torr:.2f} Torr vs. "
          f"PredictiveSmith={predictive.overshoot_torr:.2f} Torr")

    # -- plateau auto-stop: an overshoot past tolerance can never re-enter the
    # band through GCV alone (it only adds gas), so it must not just run out
    # the clock waiting for a "settled" that can't happen -----------------
    plateau_cfg = FillTestConfig(supply_valve="V6", target_pressure_torr=100.0,
                                 period_sec=1.0, tolerance_torr=0.01, settle_periods=3,
                                 manifold_fill_wait_sec=0.0, timeout_sec=60.0)
    overshot = FillTestRunner(hw, plateau_cfg, build_controller("bang_bang"),
                              plant=_plant(), skip_waits=True).run()
    assert overshot.overshoot_torr > plateau_cfg.tolerance_torr, \
        "test setup: expected bang-bang to overshoot past this tight tolerance"
    assert overshot.stopped_reason == "plateaued", \
        f"expected plateau auto-stop once the reading levels off, got {overshot.stopped_reason!r}"
    assert overshot.samples[-1].t < plateau_cfg.timeout_sec, \
        "plateau detection should stop well before the timeout"
    print(f"OK  plateau auto-stop fires at t={overshot.samples[-1].t:.1f}s "
          f"(timeout was {plateau_cfg.timeout_sec:g}s), overshoot="
          f"{overshot.overshoot_torr:.2f} Torr outside {plateau_cfg.tolerance_torr:g} Torr tolerance")

    # -- absolute pressure ceiling: trips regardless of controller/target,
    # even a wildly unsafe one, and closes GCV -------------------------------
    from core.fill_test_runner import ABSOLUTE_PRESSURE_CEILING_TORR
    unsafe_cfg = FillTestConfig(supply_valve="V6", target_pressure_torr=10000.0,
                                period_sec=0.5, pwm_switch_sec=0.1, timeout_sec=5.0)
    unsafe_ctrl = build_controller("predictive_smith", kp=5.0, ki=0.0, kd=0.0,
                                   duty_max=1.0, closing_fraction=1.0,
                                   safety_margin_torr=0.0)
    hot_plant = _plant(fill_gain_torr_per_sec=200.0, lag_tau_sec=0.0, dead_time_sec=0.0)
    breached = FillTestRunner(hw, unsafe_cfg, unsafe_ctrl, plant=hot_plant,
                              skip_waits=True).run()
    assert breached.stopped_reason == "ceiling_breach", \
        f"expected the ceiling watchdog to fire, got {breached.stopped_reason!r}"
    assert not hw["GCV"].is_elevated, "GCV must be forced closed on a ceiling breach"
    print(f"OK  absolute pressure ceiling ({ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr) "
          f"trips independent of controller/target and force-closes GCV")

    # -- timeout path: stops exactly at the configured limit ------------------
    strict = FillTestConfig(supply_valve="V6", target_pressure_torr=100.0, period_sec=1.0,
                           tolerance_torr=0.001, settle_periods=1000,
                           manifold_fill_wait_sec=0.0, timeout_sec=5.0)
    t = FillTestRunner(hw, strict, build_controller("staged"), plant=_plant(),
                       skip_waits=True).run()
    assert t.stopped_reason == "timeout"
    assert abs(t.samples[-1].t - strict.timeout_sec) < 1e-6
    print("OK  timeout path stops at the configured limit")

    # -- abort mid-run leaves everything closed -------------------------------
    runner = FillTestRunner(hw, cfg, build_controller("bang_bang"), plant=_plant(),
                            skip_waits=True)
    runner._sample_fn = lambda s: runner.request_abort() if s.t >= 3.0 else None
    result = runner.run()
    assert result.stopped_reason == "aborted"
    for label in ("GCV", "GIV", "V6", "SPTV"):
        assert not hw[label].is_elevated, f"{label} left open after abort"
    print("OK  abort mid-run stops cleanly and closes every valve")

    # -- pre-flight default-state check refuses to start ----------------------
    hw["V6"].elevate()
    bad = FillTestRunner(hw, cfg, build_controller("bang_bang"), skip_waits=True).run()
    assert bad.stopped_reason == "error" and "Default-state" in bad.error_message
    hw["V6"].default()
    print("OK  a dirty default state refuses to start, with a clear error")

    # -- real-hardware path (no plant) reads hw[\"SPT\"] directly --------------
    hub = SensorHub(simulate=True)
    hub.set_simulated_value("mensor", 42.0)
    hw2 = Hardware(SimulatedRelayBackend(), sensor_hub=hub)
    # Pin which physical gauge hw2["SPT"] reads instead of trusting whatever
    # config/spt_gauge.yaml happens to hold on this machine (it's a bench
    # preference, e.g. "baritron", not a test default) -- see
    # core/sensor_prefs.py. Without this the test's simulated "mensor" value
    # is silently ignored whenever the committed file names a different gauge.
    hw2.set_spt_gauge("mensor")
    cfg2 = FillTestConfig(supply_valve="V6", target_pressure_torr=42.0, period_sec=1.0,
                         tolerance_torr=0.5, settle_periods=2, manifold_fill_wait_sec=0.0,
                         timeout_sec=10.0)
    r2 = FillTestRunner(hw2, cfg2, build_controller("bang_bang"), skip_waits=True).run()
    assert r2.stopped_reason == "settled"
    print("OK  with no plant, the runner reads hw['SPT'] directly")

    # -- time_scale is forced to 1.0 without a plant (never fast-forward real gas)
    r3 = FillTestRunner(hw2, cfg2, build_controller("bang_bang"), time_scale=50.0,
                        skip_waits=True)
    assert r3.time_scale == 1.0
    print("OK  time_scale is ignored on the real-hardware path")

    # -- mutual exclusion with ProcedureEngine --------------------------------
    hw3 = Hardware(SimulatedRelayBackend())
    hw3.actuation_lock.acquire()
    blocked = FillTestRunner(hw3, cfg, build_controller("bang_bang"), skip_waits=True).run()
    assert blocked.stopped_reason == "error" and "in use elsewhere" in blocked.error_message
    assert not hw3["GCV"].is_elevated
    hw3.actuation_lock.release()
    print("OK  a fill test refuses to start while something else holds the hardware")

    # The real timings.yaml, not a hand-rolled stub -- Appendix H needs its own
    # section, and a minimal dict would fail for a reason unrelated to what
    # this check is actually testing (the lock, not appendix config).
    timings = yaml.safe_load(open(_ROOT / "config" / "timings.yaml"))
    engine = ProcedureEngine(hw3, timings, simulate=True, skip_waits=True)
    hw3.actuation_lock.acquire()
    progress = []
    engine.on_progress.append(progress.append)
    engine.start()
    engine.enqueue_job(Job(name="probe", steps=[appendix_step("H")]))
    # give the worker a moment to try, find the lock held, and log the defer
    threading.Event().wait(0.3)
    assert not engine.is_running, "engine must not run while the lock is held elsewhere"
    assert any("hardware is in use" in m for m in progress), \
        "engine should log why it's deferring"
    hw3.actuation_lock.release()
    for _ in range(50):
        if not engine.is_running and not engine.queued_jobs():
            break
        threading.Event().wait(0.05)
    assert not engine.queued_jobs(), "queued job never ran after the lock was released"
    engine.shutdown()
    print("OK  ProcedureEngine defers while the lock is held, then runs once released")

    print("\nOK -- fill-control model, plant, runner safety and mutual exclusion verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
