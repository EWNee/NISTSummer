"""Appendix J. Additional Fuel Reactants.

V1 and V2 lines each have two fuel options; switching requires manual
intervention. CO2 line can be swapped with R1 (MV1 + V1), or CH4 line with R2
(MV2 + V2).

Params:
    line: "R1" or "R2"  [required] -- which alternate fuel to switch to
"""

from procedures.appendix import evacuate_manifold

NAME = "Additional Fuel Reactants"

# Which supply valve / manual valve each alternate fuel line uses.
_LINE_MAP = {
    "R1": {"valve": "V1", "manual_valve": "MV1"},
    "R2": {"valve": "V2", "manual_valve": "MV2"},
}


def run(hw, ctx, *, line=None, **params):
    if line not in _LINE_MAP:
        raise ValueError(f"additional_fuel_reactants requires line in {list(_LINE_MAP)}.")

    t = ctx.t("additional_fuel_reactants")
    mapping = _LINE_MAP[line]
    valve = hw[mapping["valve"]]
    manual_valve = hw[mapping["manual_valve"]]
    ctx.narrate(f"Appendix J: Additional Fuel Reactants (switch to {line})")

    ctx.prompt(f"Ensure the current and alternate fuel tanks on the {mapping['valve']} "
               f"line are CLOSED before swapping.")

    hw["VP"].on()
    hw["MVV"].open()
    valve.open()
    ctx.sleep(t["evac_settle_sec"])

    # Manual valve flip (operator-driven; ManualAC prompts via ctx).
    manual_valve.elevate()   # elevated = alternate reactant (R1/R2) selected
    ctx.prompt(f"Open the {line} reactant tank.")
    ctx.sleep(t["swap_settle_sec"])

    valve.close()
    hw["MVV"].close()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()

    evacuate_manifold.run(hw, ctx)
