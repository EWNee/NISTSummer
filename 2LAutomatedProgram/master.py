import argparse
import logging
from pathlib import Path

import yaml

_HERE = Path(__file__).parent

from core import context
from core.logging_setup import setup_logging
from core.safety import DefaultStateCheckError
from hardware.registry import Hardware
from procedures.master_phases import (
    end_sequence,
    filling_chamber,
    ignition_post_ignition,
    startup_sequence,
)

logger = logging.getLogger(__name__)


def _select_mode(args):
    """Return (simulate, soft_test). Prompts interactively when no mode flag is given."""
    if args.soft_test:
        return True, True
    if args.simulate:
        return True, False

    print("\n=== 2L Combustion Chamber Automated Procedure ===\n")
    print("Select run mode:")
    print("  [1] Hard Mode  — real hardware, real prompts")
    print("  [2] Soft Test  — simulated hardware, auto-skip prompts and waits")
    print()
    while True:
        choice = input("Enter choice (1/2): ").strip()
        if choice == "1":
            return False, False
        if choice == "2":
            return True, True
        print("  Invalid choice — enter 1 or 2.")


def main():
    parser = argparse.ArgumentParser(description="2L Combustion Chamber Automated Procedure")
    parser.add_argument("--simulate", action="store_true", help="Simulate hardware only (real prompts/waits)")
    parser.add_argument("--soft-test", action="store_true", help="Full soft test: simulate hardware + skip prompts and waits")
    parser.add_argument("--skip-startup", action="store_true", help="Skip startup sequence for sequential trials")
    parser.add_argument("--components-config", default=str(_HERE / "config/components.yaml"))
    parser.add_argument("--timings-config", default=str(_HERE / "config/timings.yaml"))
    args = parser.parse_args()

    simulate, soft_test = _select_mode(args)
    context.set_soft_test(soft_test)

    setup_logging()
    mode_label = "soft-test" if soft_test else ("simulate" if simulate else "hard")
    logger.info("Starting 2L chamber automated procedure (mode=%s)", mode_label)

    hw = Hardware(args.components_config, simulate=simulate)
    with open(args.timings_config) as f:
        cfg = yaml.safe_load(f)

    try:
        run_inputs = startup_sequence.run(hw, cfg, skip=args.skip_startup)

        filling_chamber.run(
            hw,
            cfg,
            liquid_target_pressure_torr=run_inputs.get("liquid_target_pressure_torr"),
            gas_targets=run_inputs.get("gas_targets", []),
        )

        num_trials = run_inputs.get("num_trials", 1)
        for trial in range(num_trials):
            logger.info("Running trial %d/%d", trial + 1, num_trials)
            ignition_post_ignition.run(hw, cfg)
    except DefaultStateCheckError:
        logger.exception("Default-state check failed - halting procedure.")
        raise
    finally:
        end_sequence.run(hw, cfg)


if __name__ == "__main__":
    main()
