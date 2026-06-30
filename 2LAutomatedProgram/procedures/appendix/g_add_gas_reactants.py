import logging

from core.context import sleep
from core.sensing import (
    fill_to_pressure_pid,
    pressure_within_tolerance,
    wait_until_normalized,
    wait_until_steady,
)
from procedures.appendix import h_purge_manifold

logger = logging.getLogger(__name__)


def run(hw, cfg, gas_targets, *, max_retries=None):
    """Appendix G. Add Gas Reactants.

    gas_targets: ordered list of (valve_label, target_pressure_torr) tuples.
    Caller must order these smallest to largest partial pressure, per the
    procedure doc (step 3: "smallest to highest partial pressure").
    """
    logger.info("Running Appendix G: Add Gas Reactants (%s)", gas_targets)
    c = cfg["add_gas_reactants"]
    retries = max_retries if max_retries is not None else c["max_retries"]

    hw["SPTV"].open()
    wait_until_normalized([hw["SPT1"], hw["SPT2"]])

    for valve_label, target_pressure_torr in gas_targets:
        valve = hw[valve_label]
        for attempt in range(retries + 1):
            valve.open()
            sleep(c["manifold_fill_wait"])
            hw["GIV"].open()
            fill_to_pressure_pid([hw["SPT1"], hw["SPT2"]], target_pressure_torr)
            hw["GIV"].close()
            valve.close()
            wait_until_steady(
                [hw["SPT1"], hw["SPT2"]],
                c["pressure_steady_threshold_torr_per_min"],
                c["pressure_log_interval"],
            )
            if pressure_within_tolerance(
                [hw["SPT1"], hw["SPT2"]], target_pressure_torr, c["fill_tolerance_torr"]
            ):
                break
            logger.warning(
                "Gas fill (%s) deviated from target, attempt %d/%d", valve_label, attempt + 1, retries + 1
            )

    hw["SPTV"].close()
    h_purge_manifold.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg, gas_targets=[("V1", 50.0), ("V2", 120.0)])
