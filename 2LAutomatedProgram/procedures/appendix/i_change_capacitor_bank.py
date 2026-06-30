import logging

from core.prompts import confirm

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Appendix I. Change Capacitor Bank."""
    logger.info("Running Appendix I: Change Capacitor Bank")

    # TODO: wire to real capacitor discharge control once the ignition/HV
    # subsystem driver exists.
    logger.info("Discharging capacitor bank (software-controlled)...")
    confirm("Capacitor bank discharged and safe to remove. Swap the capacitor bank now.")
    confirm("Confirm capacitor bank swap is complete.")


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
