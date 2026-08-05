"""Drive the full ProcedureEngine on a simulated rig, no GUI.

    python -m tests_manual.run_master_phase_simulated

Builds a representative experiment recipe, enqueues it, and prints the engine's
narration / step transitions as they happen. Verifies the engine, master
phases, appendix map, and default-state gating all work together headlessly.
"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from hardware.dpt import (                                 # noqa: E402
    DptRecorder,
    DptSensor,
    load_config as load_dpt_config,
)
from hardware.hvps_ignition_stub import IgnitionSystem     # noqa: E402
from hardware.registry import Hardware                     # noqa: E402
from hardware.relay_link import SimulatedRelayBackend      # noqa: E402
from hardware.sensors import SensorHub                     # noqa: E402
from procedures.engine import ProcedureEngine              # noqa: E402
from procedures.jobs import RecipeParams, build_experiment_job  # noqa: E402


def main():
    logging.disable(logging.CRITICAL)   # keep output to engine narration only
    timings = yaml.safe_load(open(_ROOT / "config" / "timings.yaml"))

    backend = SimulatedRelayBackend()
    hub = SensorHub(simulate=True)
    hub.set_simulated_value("mensor", 50.0)
    dpt_config = load_dpt_config(timings)
    hw = Hardware(backend, sensor_hub=hub,
                  dpt_sensor=DptSensor(config=dpt_config, simulate=True))
    # The ignition phase records a (simulated) DPT trace per trial. Bound to
    # the ignition system itself (not just ctx.dpt_recorder) so trigger()
    # arms/reads it directly -- see hardware/hvps_ignition_stub.py.
    dpt_recorder = DptRecorder(config=dpt_config, simulate=True)
    ig = IgnitionSystem(hw["HVPS"], simulate=True, dpt_recorder=dpt_recorder)

    engine = ProcedureEngine(hw, timings, simulate=True, skip_waits=True, ignition=ig)
    engine.ctx.dpt_recorder = dpt_recorder

    engine.on_step_started.append(lambda job, step: print(f"[STEP ] {step}"))
    engine.on_progress.append(lambda m: print(f"        {m}"))
    engine.on_error.append(lambda m: print(f"[ERROR] {m}"))
    engine.on_default_state_violation.append(lambda v: print(f"[STATE] violation: {v}"))
    engine.on_automation_running_changed.append(
        lambda r: print(f"[RUN  ] running={r}"))

    # prompts auto-ack in headless so the run completes unattended
    engine.on_prompt.append(lambda msg, ack: ack.set())

    params = RecipeParams(
        gas_targets=[
            {"gas_valve": "V6", "target_pressure_torr": 20.0},
            {"gas_valve": "V5", "target_pressure_torr": 100.0},
        ],
        liquid_target_pressure_torr=5.0,
        capacitor_voltage_kv=10.0,
        capacitor_capacitance_uf=2.0,
        num_trials=1,
    )

    # Startup Sequence is now its own standalone subprocess (not bundled into
    # the experiment job) -- queue it first, same as the Subprocess Library does.
    from procedures.master_phases import startup_sequence
    from procedures.jobs import Job
    startup_job = Job(name="Startup Sequence", steps=startup_sequence.build_steps(params))

    job = build_experiment_job(params, name="Smoke Experiment")
    print(f"Built '{startup_job.name}' ({len(startup_job.steps)} steps) + "
          f"'{job.name}' ({len(job.steps)} steps), "
          f"spark energy = {params.spark_energy_j:.3g} J\n")

    engine.start()
    engine.enqueue_job(startup_job)
    engine.enqueue_job(job)

    # wait for the queue to drain
    deadline = time.time() + 30
    while time.time() < deadline:
        if not engine.is_running and not engine.queued_jobs():
            time.sleep(0.3)
            if not engine.is_running and not engine.queued_jobs():
                break
        time.sleep(0.1)

    engine.shutdown()
    print("\n=== Headless engine run complete. ===")


if __name__ == "__main__":
    main()
