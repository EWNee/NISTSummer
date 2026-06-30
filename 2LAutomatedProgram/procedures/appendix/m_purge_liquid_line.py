import logging

from core.context import sleep

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Appendix M. Purge Liquid Line."""
    logger.info("Running Appendix M: Purge Liquid Line")
    c = cfg["purge_liquid_line"]

    hw["VP"].on()
    hw["MP32"].elevate()
    hw["MPIV"].open()
    hw["LIPV"].open()
    sleep(c["purge_wait"])
    hw["LIPV"].close()
    hw["MPIV"].close()
    hw["MP32"].default()
    hw["VP"].off()


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
