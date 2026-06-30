import logging

from core.context import sleep
from core.sensing import wait_until_steady

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Appendix E. Run Mixing Line."""
    logger.info("Running Appendix E: Run Mixing Line")
    c = cfg["run_mixing_line"]

    hw["MP31"].elevate()
    hw["GIV"].open()
    hw["MPIV"].open()
    hw["MP"].on()
    sleep(c["mix_wait"])
    hw["MP"].off()
    hw["MPIV"].close()
    hw["GIV"].close()
    hw["MP31"].default()

    hw["SPTV"].open()
    wait_until_steady(
        [hw["SPT1"], hw["SPT2"]],
        c["pressure_steady_threshold_torr_per_min"],
        c["pressure_log_interval"],
    )
    hw["SPTV"].close()


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
