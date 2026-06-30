import logging

from core.context import is_soft_test

logger = logging.getLogger(__name__)

_SOFT_TEST_DEFAULTS = {
    "spark_energy_j": 1.0,
    "num_trials": 1,
    "liquid_target_pressure_torr": 10.0,
    "gas_targets": [("V1", 50.0)],
}


def run(cfg):
    """Appendix K. Request User Inputs.

    TODO: the procedure doc doesn't define a parsing format for partial
    pressures/concentrations - this stub collects raw values and should be
    extended once that format (and gas-to-valve mapping) is decided. The
    returned dict's liquid_target_pressure_torr / gas_targets keys are what
    procedures/master_phases/filling_chamber.py expects.
    """
    logger.info("Running Appendix K: Request User Inputs")

    if is_soft_test():
        logger.info("[SOFT TEST] Using default run inputs: %s", _SOFT_TEST_DEFAULTS)
        return {**_SOFT_TEST_DEFAULTS, "timings": cfg}

    spark_energy_j = float(input("Spark energy (estimated from stored energy, J): "))
    num_trials = int(input("Number of trials: "))
    liquid_target_pressure_torr = float(input("Liquid reactant target partial pressure (Torr): "))

    gas_targets = []
    print("Enter gas reactants smallest to largest partial pressure. Blank valve label to finish.")
    while True:
        valve_label = input("  Valve label (e.g. V1) [blank to finish]: ").strip()
        if not valve_label:
            break
        target = float(input(f"  Target partial pressure for {valve_label} (Torr): "))
        gas_targets.append((valve_label, target))

    use_defaults = input("Use pre-tested default wait times? [y/n]: ").strip().lower() != "n"
    timings = cfg if use_defaults else cfg  # TODO: prompt for per-step overrides

    return {
        "spark_energy_j": spark_energy_j,
        "num_trials": num_trials,
        "liquid_target_pressure_torr": liquid_target_pressure_torr,
        "gas_targets": gas_targets,
        "timings": timings,
    }


if __name__ == "__main__":
    import yaml

    cfg = yaml.safe_load(open("config/timings.yaml"))
    print(run(cfg))
