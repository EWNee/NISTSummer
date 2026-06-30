import logging

from core.prompts import confirm
from procedures.appendix import p_clean_system

logger = logging.getLogger(__name__)

_STEPS = [
    "Disconnect PCB pressure gage cable and N2 line.",
    "Use torque wrench to remove connector bolts.",
    "Place cardboard near chamber.",
    "Remove and place upper half of chamber on cardboard.",
    "Put on nitrile gloves.",
    "Clean inner chamber walls and threaded ports using kim-wipes and ethanol.",
    "Use shop-vac to remove kim-wipe debris in chamber.",
    "Put upper chamber half back in place.",
    "Replace connector bolts with a torque wrench.",
    "Reconnect PCB pressure gage cable and N2 line.",
]


def run(hw, cfg):
    """Appendix Q. Hand Clean Chamber (optional, fully human-driven)."""
    logger.info("Running Appendix Q: Hand Clean Chamber")

    for step in _STEPS:
        confirm(step)

    p_clean_system.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
