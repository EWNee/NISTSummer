"""Factory that assembles the full hardware + engine stack.

Kept separate from MainWindow so the same wiring is reusable (headless runner,
tests) and so MainWindow stays about layout, not construction.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

from core.ignition import IgnitionEnergyTable
from core.logging_setup import setup_logging
from core import relay_map
from hardware.dpt import DptRecorder, DptSensor, load_config as load_dpt_config
from hardware.hvps_ignition_stub import IgnitionSystem, load_config as load_ignition_config
from hardware.registry import Hardware
from hardware.sensors import SensorHub
from hardware.watchdog import WATCHDOG_RELAY_NUM, WatchdogPulser
from procedures.engine import ProcedureEngine

_ROOT = Path(__file__).resolve().parent.parent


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
    virtual_settings: object = None  # owns the temporary configuration copy


def build_engine_stack(*, simulate=False, skip_waits=None) -> EngineStack:
    if skip_waits is None:
        # Standalone virtual tools keep their existing timing policy. Queued
        # GUI sweeps enable paced waits for the duration of each walkthrough.
        skip_waits = simulate

    setup_logging()
    virtual_settings = None
    config_dir = _ROOT / "config"
    if simulate:
        virtual_settings = tempfile.TemporaryDirectory(prefix="2l-virtual-")
        config_dir = Path(virtual_settings.name) / "config"
        shutil.copytree(_ROOT / "config", config_dir)
    timings_path = config_dir / "timings.yaml"
    gamma_path = config_dir / "fuels_gamma.csv"
    with open(timings_path) as f:
        timings = yaml.safe_load(f)
    ignition_table = IgnitionEnergyTable.load(config_dir / "ignition_energy.json")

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
    dpt_recorder = DptRecorder(
        config=dpt_config, simulate=simulate,
        data_dir=_ROOT / "data" / "dpt" / "virtual" if simulate else None)
    hw = Hardware(backend, sensor_hub=hub, dpt_sensor=dpt, timings=timings,
                  overrides_path=config_dir / "relay_map.yaml",
                  spt_gauge_path=config_dir / "spt_gauge.yaml")
    if simulate and hw["LFGV"].relay_num is None:
        # Make all three branches usable in the virtual GUI. The assignment
        # is made only in the disposable settings copy, never on live hardware.
        used = set(hw.relay_assignments().values()) | {WATCHDOG_RELAY_NUM}
        free = next((r for r in range(relay_map.MIN_RELAY, relay_map.MAX_RELAY + 1)
                     if r not in used), None)
        if free is not None:
            overrides = relay_map.load(hw.overrides_path)
            overrides["relays"]["LFGV"] = free
            relay_map.save(overrides["relays"], overrides["roles"], hw.overrides_path,
                           overrides["valve_types"])
            hw.apply_map({"LFGV": free}, {})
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
    # The table classifies a derived fuel as hydrocarbon vs fluorinated from
    # numF in the gamma table, to pick which reference space it scales off.
    try:
        from core.combustion import GammaTable
        ignition_table.gamma_table = GammaTable.load(gamma_path)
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
        timings_path=timings_path,
        fuels_gamma_path=gamma_path,
        ignition_table=ignition_table,
        dpt=dpt,
        dpt_recorder=dpt_recorder,
        virtual_settings=virtual_settings,
    )
