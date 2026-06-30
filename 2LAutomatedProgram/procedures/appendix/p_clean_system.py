import logging

from core.context import sleep
from core.sensing import wait_until_above, wait_until_near
from procedures.appendix import h_purge_manifold

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Appendix P. Clean System."""
    logger.info("Running Appendix P: Clean System")
    c = cfg["clean_system"]

    hw["VP"].on()
    hw["GIV"].open()
    hw["MPIV"].open()
    sleep(c["vacuum_wait"])
    hw["VP"].off()

    hw["V2"].open()
    hw["SPTV"].open()
    wait_until_above([hw["SPT1"], hw["SPT2"]], c["fill_pressure_torr"])
    hw["V2"].close()

    hw["VRV"].open()
    wait_until_near([hw["SPT1"], hw["SPT2"]], c["vent_pressure_torr"], c["vent_threshold_torr"])
    hw["SPTV"].close()
    hw["VRV"].close()

    hw["MPIV"].close()
    hw["GIV"].close()

    h_purge_manifold.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
