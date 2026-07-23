"""Appendix O. Check Solenoid Actuation.

Cycle each solenoid individually and have the operator confirm the physical
actuation. The system is intentionally NOT in default state at finish (all
valves were just exercised), so the caller must air-flush the chamber, mixing
line, manifold, and gas lines afterward.

Because this appendix ends in a non-default state on purpose, APPENDIX_MAP marks
it skip_default_state_check_on_failure so its post-check doesn't halt.
"""

NAME = "Check Solenoid Actuation"

# Literal order from ProcedureV2. Excludes manual valves (no relay) and the
# reserved watchdog.
_SOLENOID_ORDER = [
    "MVV", "VRV", "PVV", "SPTV", "LIPV", "N2IV", "MPIV", "MP32", "GIV", "MP31",
]
_SUPPLY_VALVES = ["V1", "V2", "V3", "V4", "V5", "V6"]


def _cycle(hw, ctx, label):
    c = hw[label]
    c.elevate()
    ctx.prompt(f"Confirm {label} actuated to '{c.elevated_label}'.")
    c.default()
    ctx.prompt(f"Confirm {label} returned to '{c.default_label}'.")


def run(hw, ctx, **params):
    ctx.narrate("Appendix O: Check Solenoid Actuation")
    ctx.narrate("System will NOT be in default state at finish -- air-flush afterward.")

    for label in _SOLENOID_ORDER:
        _cycle(hw, ctx, label)
    for label in _SUPPLY_VALVES:
        _cycle(hw, ctx, label)
