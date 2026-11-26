"""Smoke test: validate config/components.yaml without touching hardware or Qt.

This checks the PROCEDURE MIRROR specifically -- the registry is loaded with
apply_overrides=False, so a local config/relay_map.yaml can never make this
pass or fail. Validating the user's overrides is the Relay Map tab's job
(core.relay_map.validate); validating the doc mirror is this file's.

Checks:
  - every relay number is unique
  - relay numbers are in range 1-32
  - each relay/label pairing matches RELAY_LABELS in 2LManualProgram/GUI/control_gui.py
  - default_state/elevated_state are present for actuated components
  - declared roles are known, and the singleton roles have exactly one holder
  - the registry loads cleanly against a fake backend

Run:  python -m tests_manual.smoke_check_components_yaml
(from the 2LAutomatedProgram directory)

EXPECTED WARNINGS after the V3 update: relays 17-21 (MFGV, HFGV, V3, V7, V8) have
no entry in control_gui.RELAY_LABELS yet, and relay 3 now maps to LCV here but
still says "V3 (R3)" there. 2LManualProgram is Michael's -- these warnings are
the prompt to reconcile it, not a failure of this config.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
sys.path.insert(0, str(_ROOT))

from core import relay_map  # noqa: E402  (needs _ROOT on sys.path first)

# control_gui.py lives in the sibling 2LManualProgram tree.
_MANUAL_GUI = _ROOT.parent / "2LManualProgram" / "GUI"
sys.path.insert(0, str(_MANUAL_GUI))

CONFIG = _ROOT / "config" / "components.yaml"


class _FakeBackend:
    def set(self, relay_num, on):
        return True


def _load_relay_labels():
    """Pull RELAY_LABELS from control_gui.py without importing the whole GUI
    (which would spin up Qt/watchdog). We read it as text and eval the dict
    literal, so this stays a pure, hardware-free check."""
    import ast

    src = (_MANUAL_GUI / "control_gui.py").read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "RELAY_LABELS":
                    return ast.literal_eval(node.value)
    raise AssertionError("RELAY_LABELS not found in control_gui.py")


def main():
    errors = []
    warnings = []

    with open(CONFIG) as f:
        cfg = yaml.safe_load(f)
    components = cfg["components"]

    relay_labels = _load_relay_labels()

    seen_relays = {}
    for label, spec in components.items():
        relay = spec.get("relay")
        kind = spec.get("kind")

        if relay is not None:
            if not (1 <= relay <= 32):
                errors.append(f"{label}: relay {relay} out of range 1-32")
            if relay in seen_relays:
                errors.append(f"{label}: relay {relay} already used by {seen_relays[relay]}")
            seen_relays[relay] = label

            # cross-check the relay label prefix against control_gui.RELAY_LABELS
            expected = relay_labels.get(relay)
            if expected is None:
                warnings.append(f"{label}: relay {relay} has no entry in control_gui.RELAY_LABELS")
            elif not expected.startswith(label) and label not in expected:
                warnings.append(
                    f"{label}: relay {relay} maps to '{expected}' in control_gui "
                    f"-- verify this is the same component"
                )

        actuated = kind in ("valve", "three_way_valve", "pump",
                             "placeholder_actuator", "manual_valve")
        if actuated and kind != "placeholder_actuator":
            if "default_state" not in spec or "elevated_state" not in spec:
                errors.append(f"{label}: {kind} missing default_state/elevated_state")

        for role in spec.get("roles") or []:
            if role not in relay_map.ALL_ROLES:
                errors.append(f"{label}: unknown role {role!r} "
                              f"(known: {', '.join(relay_map.ALL_ROLES)})")

    # roles the procedure expects exactly one holder for
    for role in relay_map.SINGLETON_ROLES:
        holders = [label for label, spec in components.items()
                   if role in (spec.get("roles") or [])]
        if len(holders) != 1:
            errors.append(f"role {role!r} must be on exactly one component, "
                          f"found {len(holders)}: {holders}")

    if not any("fuel" in (spec.get("roles") or []) for spec in components.values()):
        errors.append("no component carries the 'fuel' role; the Equivalence "
                      "Sweep would have no valves to offer")

    # registry must load cleanly (procedure defaults only -- see module docstring)
    try:
        from hardware.registry import Hardware
        hw = Hardware(_FakeBackend(), sensor_hub=None, config_path=CONFIG,
                      apply_overrides=False)
        n_actuators = len(hw.actuators())
        n_sensors = len(hw.sensors())
        n_manual = len(hw.manual_components())
        print(f"Registry loaded: {n_actuators} actuators, {n_sensors} sensors, "
              f"{n_manual} manual components.")
    except Exception as e:
        errors.append(f"Registry failed to load: {e}")

    print(f"\nRelays used: {sorted(seen_relays)}")

    if warnings:
        print("\nWARNINGS:")
        for w in warnings:
            print(f"  - {w}")

    if errors:
        print("\nERRORS:")
        for e in errors:
            print(f"  - {e}")
        print("\nFAILED")
        return 1

    print("\nOK -- components.yaml is valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
