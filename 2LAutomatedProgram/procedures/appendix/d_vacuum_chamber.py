import logging

from core.context import sleep
from core.sensing import wait_until_below

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Appendix D. Vacuum Chamber with Mixing Pump Lines."""
    logger.info("Running Appendix D: Vacuum Chamber with Mixing Pump Lines")
    c = cfg["vacuum_chamber"]

    hw["VP"].on()
    hw["MVV"].open()
    hw["GIV"].open()
    hw["MPIV"].open()
    sleep(c["inlet_settle_wait"])
    hw["SPTV"].open()
    wait_until_below([hw["SPT1"], hw["SPT2"]], c["vacuum_threshold_torr"])
    hw["MPIV"].close()
    hw["GIV"].close()
    hw["MVV"].close()
    hw["VP"].off()
    logger.info(f"SPTV reading: SPT1={hw['SPT1'].read()} SPT2={hw['SPT2'].read()}")
    hw["SPTV"].close()


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
