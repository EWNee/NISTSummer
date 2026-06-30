import logging

from core.context import sleep

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Appendix B. N2 Purge Mixing Lines."""
    logger.info("Running Appendix B: N2 Purge Mixing Lines")
    c = cfg["n2_purge_mixing_lines"]

    hw["MP31"].elevate()
    hw["GIV"].open()
    hw["MPIV"].open()
    hw["MP"].on()
    hw["N2IV"].open()
    sleep(c["n2_fill_wait"])
    hw["N2IV"].close()
    sleep(c["settle_wait"])
    hw["PVV"].open()
    sleep(c["vent_wait"])
    hw["MP"].off()
    hw["MPIV"].close()
    hw["GIV"].close()
    hw["MP31"].default()
    hw["PVV"].close()


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
