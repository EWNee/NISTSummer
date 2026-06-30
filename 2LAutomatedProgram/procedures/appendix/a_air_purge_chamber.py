import logging

from core.context import sleep
from procedures.appendix import h_purge_manifold

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Appendix A. Air Purge Chamber."""
    logger.info("Running Appendix A: Air Purge Chamber")
    c = cfg["air_purge_chamber"]

    hw["VP"].on()
    hw["MP32"].elevate()
    hw["MPIV"].open()
    hw["GIV"].open()
    hw["V2"].open()
    sleep(c["purge_wait"])
    hw["V2"].close()
    hw["GIV"].close()
    hw["MPIV"].close()
    hw["MP32"].default()
    hw["VP"].off()

    h_purge_manifold.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
