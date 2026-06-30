import logging

from core.context import sleep
from core.prompts import confirm, pause_for_user

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Appendix N. Check VP/MP Function."""
    logger.info("Running Appendix N: Check VP/MP Function")
    c = cfg["check_vp_mp_function"]

    confirm("Listen for the vacuum pump (VP) and mixing pump (MP) to audibly turn on/off during this check.")
    hw["VP"].on()
    sleep(c["run_wait"])
    hw["VP"].off()
    hw["MP"].on()
    sleep(c["run_wait"])
    hw["MP"].off()
    pause_for_user("Confirm VP and MP both ran correctly.")


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
