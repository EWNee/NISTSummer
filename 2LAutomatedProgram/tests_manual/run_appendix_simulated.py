"""Run a single appendix directly (no engine, no GUI) for quick checking.

    python -m tests_manual.run_appendix_simulated vacuum_test --simulate
    python -m tests_manual.run_appendix_simulated add_gas_reactants --simulate \
        --param gas_valve=V6 --param target_pressure_torr=50

--simulate uses fake hardware and short-circuits sensor waits; without it the
run drives REAL relays/sensors (only do that at the rig).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core.context import RunContext                       # noqa: E402
from hardware.dpt import DptSensor                         # noqa: E402
from hardware.hvps_ignition_stub import IgnitionSystem     # noqa: E402
from hardware.registry import Hardware                     # noqa: E402
from hardware.sensors import SensorHub                     # noqa: E402
from procedures.appendix_map import by_name                # noqa: E402


def _coerce(v):
    for cast in (int, float):
        try:
            return cast(v)
        except ValueError:
            pass
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("appendix", help="appendix module name, e.g. vacuum_test")
    ap.add_argument("--simulate", action="store_true")
    ap.add_argument("--param", action="append", default=[], help="key=value")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    timings = yaml.safe_load(open(_ROOT / "config" / "timings.yaml"))
    params = dict(kv.split("=", 1) for kv in args.param)
    params = {k: _coerce(v) for k, v in params.items()}

    if args.simulate:
        from hardware.relay_link import SimulatedRelayBackend
        backend = SimulatedRelayBackend()
        hub = SensorHub(simulate=True)
        hub.set_simulated_value("mensor", 50.0)
    else:
        from hardware.relay_link import RelayBackend
        backend = RelayBackend()
        hub = SensorHub(simulate=False)

    hw = Hardware(backend, sensor_hub=hub,
                  dpt_sensor=DptSensor(simulate=args.simulate))
    ctx = RunContext(timings, simulate=args.simulate, skip_waits=args.simulate,
                     ignition=IgnitionSystem(hw["HVPS"], simulate=args.simulate))
    hw.bind_context(ctx)

    entry = by_name(args.appendix)
    print(f"=== Running Appendix {entry.letter}: {entry.name} "
          f"({'simulate' if args.simulate else 'LIVE'}) ===")
    result = entry.run(hw, ctx, **params)
    print(f"=== Done. Result: {result} ===")


if __name__ == "__main__":
    main()
