"""Appendix L. Evacuate and Fill Reactant Lines.

Conducted when first hooking up a gas to the manifold, to bleed the line so it
only contains the gas in question.

Params:
    gas_valve: supply valve label to bleed (e.g. "V6")  [required]
"""

from procedures.appendix import evacuate_manifold

NAME = "Evacuate and Fill Reactant Lines"


def run(hw, ctx, *, gas_valve=None, **params):
    if gas_valve is None:
        raise ValueError("evacuate_and_fill_reactant_lines requires gas_valve.")

    t = ctx.t("evacuate_and_fill_reactant_lines")
    ctx.narrate(f"Appendix L: Evacuate and Fill Reactant Line ({gas_valve})")

    ctx.prompt(f"Ensure the new gas tank feeding {gas_valve} is CLOSED.")

    hw["VP"].on()
    hw["MVV"].open()
    hw[gas_valve].open()
    ctx.sleep(t["evac_settle_sec"])
    hw[gas_valve].close()
    hw["MVV"].close()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()

    ctx.prompt(f"Open the gas tank valve feeding {gas_valve}.")

    evacuate_manifold.run(hw, ctx)
