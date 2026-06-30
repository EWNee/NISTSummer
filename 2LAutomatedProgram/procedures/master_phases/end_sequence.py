import logging

from core.prompts import ask_yes_no
from core.safety import check_default_state
from procedures.appendix import p_clean_system, q_hand_clean_chamber

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Master Procedure: End Sequence."""
    logger.info("Running Master Procedure: End Sequence")

    check_default_state(hw)
    p_clean_system.run(hw, cfg)

    if ask_yes_no("Hand clean the chamber as well?"):
        q_hand_clean_chamber.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
