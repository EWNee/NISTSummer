import logging

from core.sensing import (
    fill_to_pressure_pid,
    pressure_within_tolerance,
    wait_until_normalized,
    wait_until_steady,
)

logger = logging.getLogger(__name__)


def run(hw, cfg, target_pressure_torr, *, max_retries=None):
    """Appendix F. Add Liquid Reactants.

    If pressure has deviated significantly from desired after settling, the
    procedure says to repeat the dose/settle steps - hence the retry loop.
    """
    logger.info("Running Appendix F: Add Liquid Reactants (target=%s Torr)", target_pressure_torr)
    c = cfg["add_liquid_reactants"]
    retries = max_retries if max_retries is not None else c["max_retries"]

    hw["SPTV"].open()
    wait_until_normalized([hw["SPT1"], hw["SPT2"]])

    for attempt in range(retries + 1):
        hw["LIPV"].open()
        fill_to_pressure_pid([hw["SPT1"], hw["SPT2"]], target_pressure_torr)
        hw["LIPV"].close()
        wait_until_steady(
            [hw["SPT1"], hw["SPT2"]],
            c["pressure_steady_threshold_torr_per_min"],
            c["pressure_log_interval"],
        )
        if pressure_within_tolerance(
            [hw["SPT1"], hw["SPT2"]], target_pressure_torr, c["fill_tolerance_torr"]
        ):
            break
        logger.warning("Liquid fill pressure deviated from target, attempt %d/%d", attempt + 1, retries + 1)

    hw["SPTV"].close()


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg, target_pressure_torr=10.0)
