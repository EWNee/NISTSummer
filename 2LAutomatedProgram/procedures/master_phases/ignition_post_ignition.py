import logging

from procedures.appendix import b_n2_purge_mixing_lines, c_post_ignition_purge_chamber

logger = logging.getLogger(__name__)


def run(hw, cfg):
    """Master Procedure: Ignition/Post-Ignition.

    Only the spark procedure is in scope (a platinum-wire setup needs its
    own procedure/script). HV PSU, DAS/DAQ, and the ignition trigger aren't
    wired to hardware yet - this phase is a placeholder for that driver.
    """
    logger.info("Running Master Procedure: Ignition/Post-Ignition")

    # TODO: wire HV PSU on/off, DAS on, PSU voltage check, current-draw
    # check, and the ignition trigger (with 15ms DAQ head start, see
    # config/timings.yaml: ignition.daq_head_start_ms) to real hardware.
    logger.info("Turning HV PSU on (TODO: hardware)")
    logger.info("DAS on (TODO: hardware)")
    logger.info("Checking PSU voltage (TODO: hardware)")
    logger.info("Checking current draw is small and nonzero (TODO: hardware)")
    logger.info("Triggering ignition with DAQ head start (TODO: hardware)")
    logger.info("Turning HV PSU off (TODO: hardware)")

    c_post_ignition_purge_chamber.run(hw, cfg)
    b_n2_purge_mixing_lines.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
