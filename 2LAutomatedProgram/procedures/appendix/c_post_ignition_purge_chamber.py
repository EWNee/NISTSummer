import logging

from core.context import sleep
from core.safety import check_default_state
from procedures.appendix import h_purge_manifold

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Appendix C. Post-Ignition Purge Chamber (N2 then air purge).

    Per the procedure doc: do NOT halt the program if the default-state
    check fails here - chamber/sensor state is expected to be non-default
    immediately after ignition.
    """
    logger.info("Running Appendix C: Post-Ignition Purge Chamber")
    check_default_state(hw, halt_on_failure=False)
    c = cfg["post_ignition_purge_chamber"]

    hw["N2IV"].open()
    hw["PVV"].open()
    sleep(c["n2_wait"])
    hw["N2IV"].close()
    hw["V2"].open()
    hw["GIV"].open()
    sleep(c["air_wait"])
    hw["GIV"].close()
    hw["V2"].close()
    hw["PVV"].close()

    h_purge_manifold.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
