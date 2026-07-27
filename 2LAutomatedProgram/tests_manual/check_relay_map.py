"""Check the relay/role override layer (core/relay_map.py + registry wiring).

No hardware, no Qt -- runs against a fake relay backend and a temp override
file, so it never touches the real config/relay_map.yaml.

Covers the properties that matter for safety:
  - a missing override file yields exactly ProcedureV3's Table 1
  - overrides win, but procedure_relay is preserved so "reset" always works
  - actuation goes to the OVERRIDDEN relay, not the procedure one
  - collisions / out-of-range are rejected before they can be saved
  - a corrupt override file falls back to defaults instead of failing startup

Run:  python -m tests_manual.check_relay_map
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core import relay_map                    # noqa: E402
from hardware.registry import Hardware        # noqa: E402

# ProcedureV3 Table 1 expectations.
_PROC_LCV_RELAY = 3
_PROC_V7_RELAY = 20
_PROC_FUEL_VALVES = ["V2", "V3", "V7", "V8"]


class _FakeBackend:
    def __init__(self):
        self.calls = []

    def set(self, relay_num, on):
        self.calls.append((relay_num, on))
        return True


def _fail(msg):
    raise AssertionError(msg)


def main():
    tmp = Path(tempfile.mkdtemp()) / "relay_map.yaml"

    # -- no override file -> pure procedure defaults ------------------------
    hw = Hardware(_FakeBackend(), overrides_path=tmp)
    if hw["LCV"].relay_num != _PROC_LCV_RELAY:
        _fail(f"LCV should default to relay {_PROC_LCV_RELAY}, got {hw['LCV'].relay_num}")
    if hw["V7"].relay_num != _PROC_V7_RELAY:
        _fail(f"V7 should default to relay {_PROC_V7_RELAY}, got {hw['V7'].relay_num}")
    if hw.by_role("fuel") != _PROC_FUEL_VALVES:
        _fail(f"fuel valves should be {_PROC_FUEL_VALVES}, got {hw.by_role('fuel')}")
    if hw.role_holder("oxidizer_o2") != "V5" or hw.role_holder("oxidizer_n2") != "V6":
        _fail("oxidizer roles should default to V5 / V6")
    print(f"OK  procedure defaults: fuel={hw.by_role('fuel')} LCV=relay {hw['LCV'].relay_num}")

    # -- overrides win, procedure default preserved -------------------------
    relay_map.save({"V7": 25, "V3": None}, {"V1": ["supply", "fuel"]}, tmp)
    hw = Hardware(_FakeBackend(), overrides_path=tmp)
    if hw["V7"].relay_num != 25:
        _fail(f"V7 override to 25 not applied (got {hw['V7'].relay_num})")
    if hw["V7"].procedure_relay != _PROC_V7_RELAY:
        _fail("procedure_relay must survive an override so Reset can restore it")
    if hw["V3"].relay_num is not None:
        _fail("an explicit null override should leave V3 unassigned")
    if "fuel" not in hw["V1"].roles:
        _fail("role override not applied to V1")
    print(f"OK  overrides applied: fuel={hw.by_role('fuel')} V7=relay {hw['V7'].relay_num} "
          f"(procedure {hw['V7'].procedure_relay})")

    # -- actuation must use the overridden relay ----------------------------
    backend = _FakeBackend()
    hw = Hardware(backend, overrides_path=tmp)
    hw["V7"].open()
    if backend.calls != [(25, True)]:
        _fail(f"V7.open() should drive relay 25, drove {backend.calls}")
    print(f"OK  actuation follows the override: {backend.calls}")

    # -- validation rejects bad maps ----------------------------------------
    for bad, why in [({"A": 5, "B": 5}, "duplicate relay"),
                     ({"A": 99}, "relay above 32"),
                     ({"A": 0}, "relay below 1")]:
        try:
            relay_map.validate(bad)
        except relay_map.RelayMapError:
            pass
        else:
            _fail(f"validate() should have rejected {why}: {bad}")
    relay_map.validate({"A": 1, "B": None, "C": None})   # several unassigned is legal
    print("OK  validation rejects duplicates and out-of-range, allows unassigned")

    # -- clearing returns to procedure defaults -----------------------------
    relay_map.clear(tmp)
    hw = Hardware(_FakeBackend(), overrides_path=tmp)
    if hw["V7"].relay_num != _PROC_V7_RELAY or hw.by_role("fuel") != _PROC_FUEL_VALVES:
        _fail("clearing the override file should restore ProcedureV3 defaults")
    print("OK  reset restores procedure defaults")

    # -- a corrupt override file must not stop startup ----------------------
    tmp.write_text("{{{ not yaml at all")
    hw = Hardware(_FakeBackend(), overrides_path=tmp)
    if hw["LCV"].relay_num != _PROC_LCV_RELAY:
        _fail("a corrupt override file should fall back to procedure defaults")
    print("OK  corrupt override file falls back to defaults (warning logged above)")

    print("\nOK -- relay/role override layer verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
