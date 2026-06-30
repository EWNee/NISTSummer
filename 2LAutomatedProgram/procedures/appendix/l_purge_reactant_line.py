import logging

from core.context import sleep
from core.prompts import confirm
from procedures.appendix import h_purge_manifold

logger = logging.getLogger(__name__)


def run(hw, cfg, valve_label):
    """Appendix L. Purge Reactant Line."""
    logger.info("Running Appendix L: Purge Reactant Line (%s)", valve_label)
    c = cfg["purge_reactant_line"]

    confirm("Ensure the new gas tank is closed.")
    hw["VP"].on()
    hw["MVV"].open()
    hw[valve_label].open()
    sleep(c["purge_wait"])
    hw[valve_label].close()
    hw["MVV"].close()
    hw["VP"].off()
    confirm("Open the new gas tank valve.")

    h_purge_manifold.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg, valve_label="V1")
