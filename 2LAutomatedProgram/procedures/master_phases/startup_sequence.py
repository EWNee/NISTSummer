import logging

from core.prompts import ask_yes_no, confirm
from core.safety import check_default_state
from procedures.appendix import (
    a_air_purge_chamber,
    b_n2_purge_mixing_lines,
    i_change_capacitor_bank,
    j_additional_fuel_reactants,
    k_request_user_inputs,
    l_purge_reactant_line,
    m_purge_liquid_line,
    n_check_vp_mp_function,
    o_check_solenoid_actuation,
)

logger = logging.getLogger(__name__)


def run(hw, cfg, *, skip=False):
    """Master Procedure: Startup Sequence (skip on sequential trials)."""
    if skip:
        logger.info("Skipping startup sequence (sequential trial).")
        return {}

    logger.info("Running Master Procedure: Startup Sequence")
    check_default_state(hw)
    confirm("Check all plumbing for leaks, cracks, etc.")

    n_check_vp_mp_function.run(hw, cfg)
    o_check_solenoid_actuation.run(hw, cfg)

    confirm("Open reactant bottles (N2, Air, O2, CO2, CH4, and fuel reactant 3).")

    if ask_yes_no("Are fuel reactants 1-2 required for this run?"):
        for line in ("R1", "R2"):
            j_additional_fuel_reactants.run(hw, cfg, line)

    # TODO: only purge the reactant lines actually in use for this run, once
    # K. Request User Inputs defines which valves map to which gases.
    for valve_label in ["V1", "V2", "V3", "V4", "V5", "V6"]:
        l_purge_reactant_line.run(hw, cfg, valve_label)

    confirm("Open liquid container.")
    m_purge_liquid_line.run(hw, cfg)

    a_air_purge_chamber.run(hw, cfg)
    b_n2_purge_mixing_lines.run(hw, cfg)

    confirm("Check SPT1 and SPT2 are calibrated.")
    hw["SPTV"].open()
    spt1, spt2 = hw["SPT1"].read(), hw["SPT2"].read()
    logger.info(f"SPT1={spt1} SPT2={spt2}")
    # TODO: define an acceptable SPT1/SPT2 agreement threshold and compare
    # automatically instead of just logging.
    hw["SPTV"].close()

    run_inputs = k_request_user_inputs.run(cfg)

    confirm("Prepare ignition system.")
    confirm("Verify 2L chamber electrodes are connected to the spark generator.")
    i_change_capacitor_bank.run(hw, cfg)

    return run_inputs


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
