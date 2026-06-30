import logging

from core.context import sleep
from core.safety import check_default_state

logger = logging.getLogger(__name__)


def run(hw, cfg, *, halt_on_failure=True):
    """Appendix H. Purge Manifold."""
    logger.info("Running Appendix H: Purge Manifold")
    check_default_state(hw, halt_on_failure=halt_on_failure)
    c = cfg["purge_manifold"]

    hw["VP"].on()
    hw["MVV"].open()
    sleep(c["vacuum_wait"])
    hw["MVV"].close()
    hw["VP"].off()


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
