"""Factory that assembles the full hardware + engine stack.

Kept separate from MainWindow so the same wiring is reusable (headless runner,
tests) and so MainWindow stays about layout, not construction.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from core.ignition import IgnitionEnergyTable
from core.logging_setup import setup_logging
from hardware.dpt_stub import DptSensor
from hardware.hvps_ignition_stub import IgnitionSystem
from hardware.registry import Hardware
from hardware.sensors import SensorHub
from hardware.watchdog import WatchdogPulser
from procedures.engine import ProcedureEngine

_ROOT = Path(__file__).resolve().parent.parent
_TIMINGS = _ROOT / "config" / "timings.yaml"
_FUELS_GAMMA = _ROOT / "config" / "fuels_gamma.csv"
_IGNITION_TABLE = _ROOT / "config" / "ignition_energy.json"


@dataclass
class EngineStack:
    hardware: Hardware
    sensor_hub: SensorHub
    engine: ProcedureEngine
    watchdog: WatchdogPulser
    ignition: IgnitionSystem
    relay_backend: object
    timings: dict
    timings_path: Path
    fuels_gamma_path: Path
    # Shared ignition-energy lookup table. The Equivalence Sweep reads target
    # energies from it; the FUTURE minimum-ignition test writes measured points
    # back via ignition_table.record_measurement(...). Both should use THIS
    # instance so a measurement is visible to sweeps without a reload.
    ignition_table: IgnitionEnergyTable


def build_engine_stack(*, simulate=False, skip_waits=None) -> EngineStack:
    if skip_waits is None:
        skip_waits = simulate

    setup_logging()
    timings = yaml.safe_load(open(_TIMINGS))

    if simulate:
        from hardware.relay_link import SimulatedRelayBackend
        backend = SimulatedRelayBackend()
        hub = SensorHub(simulate=True)
        # seed a plausible reading so simulate-mode displays aren't blank
        for g in ("mensor", "baritron", "omega"):
            hub.set_simulated_value(g, 760.0)
    else:
        from hardware.relay_link import RelayBackend
        backend = RelayBackend()
        hub = SensorHub(simulate=False)

    dpt = DptSensor()
    hw = Hardware(backend, sensor_hub=hub, dpt_sensor=dpt)
    ignition = IgnitionSystem(hw["HVPS"])

    g = timings.get("global", {})
    watchdog = WatchdogPulser(
        backend,
        on_sec=g.get("watchdog_on_sec", 0.25),
        off_sec=g.get("watchdog_off_sec", 44.75),
    )

    engine = ProcedureEngine(hw, timings, simulate=simulate, skip_waits=skip_waits,
                             ignition=ignition)
    dpt.bind_context(engine.ctx)

    ignition_table = IgnitionEnergyTable.load(_IGNITION_TABLE)

    return EngineStack(
        hardware=hw,
        sensor_hub=hub,
        engine=engine,
        watchdog=watchdog,
        ignition=ignition,
        relay_backend=backend,
        timings=timings,
        timings_path=_TIMINGS,
        fuels_gamma_path=_FUELS_GAMMA,
        ignition_table=ignition_table,
    )
