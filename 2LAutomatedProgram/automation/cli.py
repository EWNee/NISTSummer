"""Command-line front end for gui_driver.GuiDriver -- this is what a
Claude Code Workflow's agent() calls invoke (via Bash), one subcommand per
allowed action. Each invocation launches/attaches, does exactly one thing,
prints a JSON result line, and exits -- no long-lived state between calls
except whichever GUI process is already running.

    python -m automation.cli set-params --mode simulate --params '{"kp": 0.01}'
    python -m automation.cli start-fill --mode simulate --supply V4 --target 100
    python -m automation.cli evacuate --mode simulate

--mode real attaches to (or launches, if none is running) the real-hardware
instance protected by main.py's HardwareLock. --mode simulate always
launches a fresh simulate instance and closes it when done.
"""

from __future__ import annotations

import argparse
import json
import sys

from automation.gui_driver import GuiDriver, GuiDriverError, CeilingBreachDetected


def _connect(driver, mode):
    if mode == "simulate":
        driver.connect_simulate()
    else:
        driver.connect_real()


def cmd_set_params(args):
    params = json.loads(args.params)
    driver = GuiDriver()
    try:
        _connect(driver, args.mode)
        driver.set_predictive_smith_params(**params)
        print(json.dumps({"ok": True}))
    finally:
        if args.mode == "simulate":
            driver.close()


def cmd_start_fill(args):
    driver = GuiDriver()
    try:
        _connect(driver, args.mode)
        driver.ensure_predictive_smith_scheme()
        result = driver.start_fill_test(args.supply, args.target)
        print(json.dumps({"ok": True, "result": result}))
    except CeilingBreachDetected as e:
        print(json.dumps({"ok": False, "ceiling_breach": True, "error": str(e)}))
        sys.exit(2)
    finally:
        if args.mode == "simulate":
            driver.close()


def cmd_evacuate(args):
    driver = GuiDriver()
    try:
        _connect(driver, args.mode)
        result = driver.evacuate()
        print(json.dumps({"ok": True, "result": result}))
    finally:
        if args.mode == "simulate":
            driver.close()


def main():
    ap = argparse.ArgumentParser(description="GUI automation front end (3 allowed actions only).")
    ap.add_argument("--mode", choices=["simulate", "real"], required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("set-params")
    p1.add_argument("--params", required=True, help="JSON object of Predictive Smith param overrides")
    p1.set_defaults(func=cmd_set_params)

    p2 = sub.add_parser("start-fill")
    p2.add_argument("--supply", required=True)
    p2.add_argument("--target", type=float, required=True)
    p2.set_defaults(func=cmd_start_fill)

    p3 = sub.add_parser("evacuate")
    p3.set_defaults(func=cmd_evacuate)

    args = ap.parse_args()
    try:
        args.func(args)
    except GuiDriverError as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
