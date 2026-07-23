"""Headless CLI runner: drive the engine with no GUI.

    python run_headless.py --simulate                       # run a demo experiment
    python run_headless.py --appendix vacuum_test --simulate
    python run_headless.py --phase startup_sequence --simulate
    python run_headless.py --simulate --gas V6=20 --gas V5=100 --liquid 5 --trials 1

Without --simulate it drives REAL hardware (and takes the hardware lock). Prompts
auto-acknowledge in headless mode so a run completes unattended; use the GUI for
interactive runs.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gui.main_window_support import build_engine_stack   # noqa: E402
from procedures.jobs import Job, RecipeParams, appendix_step, build_experiment_job  # noqa: E402


def _wire_console(engine):
    engine.on_step_started.append(lambda job, step: print(f"[STEP ] {step}"))
    engine.on_progress.append(lambda m: print(f"        {m}"))
    engine.on_error.append(lambda m: print(f"[ERROR] {m}"))
    engine.on_default_state_violation.append(lambda v: print(f"[STATE] {v}"))
    engine.on_automation_running_changed.append(lambda r: print(f"[RUN  ] running={r}"))
    engine.on_prompt.append(lambda msg, ack: ack.set())   # auto-ack


def _drain(engine, timeout=120):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not engine.is_running and not engine.queued_jobs():
            time.sleep(0.3)
            if not engine.is_running and not engine.queued_jobs():
                return
        time.sleep(0.1)


def _acquire_lock_if_live(simulate):
    if simulate:
        return None
    from hardware.instance_lock import HardwareLock, HardwareBusyError
    try:
        return HardwareLock().acquire()
    except HardwareBusyError as e:
        print(f"ERROR: {e}")
        raise SystemExit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--simulate", action="store_true")
    ap.add_argument("--appendix", help="run a single appendix by module name")
    ap.add_argument("--phase", help="run one master phase by name")
    ap.add_argument("--gas", action="append", default=[], help="VALVE=PRESSURE, e.g. V6=20")
    ap.add_argument("--liquid", type=float, default=None, help="liquid target pressure (Torr)")
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--param", action="append", default=[], help="appendix param key=value")
    args = ap.parse_args()

    lock = _acquire_lock_if_live(args.simulate)
    try:
        stack = build_engine_stack(simulate=args.simulate)
        engine = stack.engine
        _wire_console(engine)
        engine.start()
        stack.watchdog.start()

        job = _build_job(args, stack)
        engine.enqueue_job(job)
        _drain(engine)

        engine.shutdown()
        stack.watchdog.stop()
        stack.relay_backend.close()
        print("\n=== Headless run complete. ===")
    finally:
        if lock is not None:
            lock.release()


def _build_job(args, stack):
    from procedures.appendix_map import by_name

    def coerce(v):
        for cast in (int, float):
            try:
                return cast(v)
            except ValueError:
                pass
        return v

    if args.appendix:
        params = {k: coerce(v) for k, v in (p.split("=", 1) for p in args.param)}
        entry = by_name(args.appendix)
        step = appendix_step(entry.letter, **params)
        return Job(name=f"Appendix {entry.letter}", steps=[step])

    if args.phase:
        from procedures import master_phases
        phase_mod = getattr(master_phases, args.phase, None)
        if phase_mod is None:
            import importlib
            phase_mod = importlib.import_module(f"procedures.master_phases.{args.phase}")
        recipe = _recipe_from_args(args)
        return Job(name=args.phase, steps=phase_mod.build_steps(recipe))

    # default: full experiment
    return build_experiment_job(_recipe_from_args(args), name="Headless Experiment")


def _recipe_from_args(args):
    gas_targets = []
    for g in args.gas:
        valve, pressure = g.split("=", 1)
        gas_targets.append({"gas_valve": valve, "target_pressure_torr": float(pressure)})
    return RecipeParams(
        gas_targets=gas_targets or [{"gas_valve": "V6", "target_pressure_torr": 20.0}],
        liquid_target_pressure_torr=args.liquid,
        num_trials=args.trials,
    )


if __name__ == "__main__":
    main()
