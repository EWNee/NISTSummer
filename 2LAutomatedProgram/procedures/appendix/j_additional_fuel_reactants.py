import logging

from core.context import sleep
from core.prompts import confirm
from procedures.appendix import h_purge_manifold

logger = logging.getLogger(__name__)

# Supply valve for each additional reactant line.
_SUPPLY_VALVE = {
    "R1": "V4",   # CO2 line swaps to R1 via manual valve MV1
    "R2": "V5",   # CH4 line swaps to R2 via manual valve MV2
}

# Human-readable descriptions for the manual valves (MV1, MV2) used per line.
_MANUAL_VALVE_DESC = {
    "R1": ("MV1", "R1 in, manifold out"),
    "R2": ("MV2", "R2 in, manifold out"),
}


def run(hw, cfg, line):
    """Appendix J. Additional Fuel Reactants.

    line: 'R1' (swaps CO2/MV1/V4) or 'R2' (swaps CH4/MV2/V5).
    """
    logger.info("Running Appendix J: Additional Fuel Reactants (line=%s)", line)
    c = cfg["additional_fuel_reactants"]
    supply_valve_label = _SUPPLY_VALVE[line]
    mv_label, mv_desc = _MANUAL_VALVE_DESC[line]

    confirm(f"Ensure fuel reactant tanks are closed before swapping to {line}.")
    hw["VP"].on()
    hw["MVV"].open()
    hw[supply_valve_label].open()
    sleep(c["wait"])
    confirm(f"Manually set {mv_label} to {line} position ({mv_desc}). Confirm when done.")
    confirm(f"Open the {line} reactant tank.")
    sleep(c["wait"])
    hw[supply_valve_label].close()
    hw["MVV"].close()
    hw["VP"].off()

    h_purge_manifold.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg, line="R1")
