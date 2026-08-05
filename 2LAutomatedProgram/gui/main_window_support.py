"""Factory that assembles the full hardware + engine stack.

Kept separate from MainWindow so the same wiring is reusable (headless runner,
tests) and so MainWindow stays about layout, not construction.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

from core.ignition import IgnitionEnergyTable
from core.logging_setup import setup_logging
from hardware.dpt import DptRecorder, DptSensor, load_config as load_dpt_config
from hardware.hvps_ignition_stub import IgnitionSystem, load_config as load_ignition_config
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
    # Dynamic pressure transducer: `dpt` is the slow SC used for display (and
    # registered as hw["DPT"]); `dpt_recorder` owns the high-rate capture taken
    # around each ignition. See hardware/dpt.py.
    dpt: object = None
    dpt_recorder: object = None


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

    dpt_config = load_dpt_config(timings)
    dpt = DptSensor(config=dpt_config, simulate=simulate)
    # The recorder is separate from the sensor: it owns a buffered high-rate
    # task for the ignition shot, while the sensor does slow single reads for
    # the display. They never hold the DAQ channel at the same time -- the
    # Sensors panel stops polling DPT while a capture is armed.
    dpt_recorder = DptRecorder(config=dpt_config, simulate=simulate)
    hw = Hardware(backend, sensor_hub=hub, dpt_sensor=dpt, timings=timings)
    ignition_config = load_ignition_config(timings)
    # The recorder is bound here (not just via ctx.dpt_recorder) so a manual
    # energize from the GUI gets the same 15 ms DPT head start as an
    # automated shot -- see hardware/hvps_ignition_stub.py's module docstring.
    ignition = IgnitionSystem(hw["HVPS"], config=ignition_config, simulate=simulate,
                              dpt_recorder=dpt_recorder)

    g = timings.get("global", {})
    watchdog = WatchdogPulser(
        backend,
        on_sec=g.get("watchdog_on_sec", 0.25),
        off_sec=g.get("watchdog_off_sec", 44.75),
    )

    engine = ProcedureEngine(hw, timings, simulate=simulate, skip_waits=skip_waits,
                             ignition=ignition)
    dpt.bind_context(engine.ctx)
    dpt_recorder.bind_context(engine.ctx)
    # The ignition phase reaches the recorder through the context, the same way
    # it reaches the ignition system.
    engine.ctx.dpt_recorder = dpt_recorder

    # ONE table instance, shared three ways: the Equivalence Sweep reads target
    # energies from it, the Ignition Energy tab displays/edits it, and procedure
    # code writes measurements to it via ctx (the future MIE test). Sharing the
    # instance is what makes a measurement visible to the next sweep, and to the
    # GUI, without a reload.
    ignition_table = IgnitionEnergyTable.load(_IGNITION_TABLE)
    # The table classifies a derived fuel as hydrocarbon vs fluorinated from
    # numF in the gamma table, to pick which reference space it scales off.
    try:
        from core.combustion import GammaTable
        ignition_table.gamma_table = GammaTable.load(_FUELS_GAMMA)
    except Exception as e:
        logger.warning("Could not load the gamma table for fuel classification "
                       "(%s); falling back to name-based classification.", e)
    engine.ctx.ignition_table = ignition_table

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
        dpt=dpt,
        dpt_recorder=dpt_recorder,
    )
