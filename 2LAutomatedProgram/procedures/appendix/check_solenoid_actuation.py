"""Appendix O. Check Solenoid Actuation.

Cycle each solenoid individually and have the operator confirm the physical
actuation. The system is intentionally NOT in default state at finish (all
valves were just exercised), so the caller must air-flush the chamber, mixing
line, manifold, and gas lines afterward.

Because this appendix ends in a non-default state on purpose, APPENDIX_MAP marks
it skip_default_state_check_on_failure so its post-check doesn't halt.

LCV and all three gas-flow branches are on the list. The supply-valve sweep
covers V1-V8 rather than V1-V6. The supply valves are resolved from the "supply"
role rather than hardcoded, so adding a valve in the Relay Map tab puts it in
this check automatically.
"""

NAME = "Check Solenoid Actuation"

# Literal order from ProcedureV3. Excludes manual valves (no relay) and the
# reserved watchdog. Supply valves are appended from the "supply" role.
_SOLENOID_ORDER = [
    "MVV", "VRV", "PVV", "SPTV", "LIPV", "LCV", "N2IV", "MPIV", "MP32",
    "GIV", "MFGV", "HFGV", "LFGV", "MP31",
]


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
        if label == "LFGV" and (hw.get(label) is None or hw[label].relay_num is None):
            ctx.narrate("Skipping LFGV actuation check: no assigned relay.")
            continue
        _cycle(hw, ctx, label)
    for label in hw.by_role("supply"):
        _cycle(hw, ctx, label)
