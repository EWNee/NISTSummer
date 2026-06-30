import logging

from procedures.appendix import (
    d_vacuum_chamber,
    e_run_mixing_line,
    f_add_liquid_reactants,
    g_add_gas_reactants,
)

logger = logging.getLogger(__name__)


def run(hw, cfg, *, liquid_target_pressure_torr, gas_targets):
    """Master Procedure: Filling Chamber.

    gas_targets: ordered list of (valve_label, target_pressure_torr) tuples,
    smallest partial pressure first.
    """
    logger.info("Running Master Procedure: Filling Chamber")

    d_vacuum_chamber.run(hw, cfg)
    logger.info(f"Initial conditions: SPT1={hw['SPT1'].read()} SPT2={hw['SPT2'].read()}")

    f_add_liquid_reactants.run(hw, cfg, liquid_target_pressure_torr)
    g_add_gas_reactants.run(hw, cfg, gas_targets)
    e_run_mixing_line.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg, liquid_target_pressure_torr=10.0, gas_targets=[("V1", 50.0)])
