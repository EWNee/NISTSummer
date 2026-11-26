"""Appendix H. Evacuate Manifold.

Brings the manifold to a vacuum. Called at the end of several other appendices
to return the manifold to its default (evacuated) condition.

Open every connected gas-flow branch during pumpdown so all parallel legs
are evacuated. GIV stays closed throughout: this is manifold-only, not a
chamber evacuation.
"""

NAME = "Evacuate Manifold"


def run(hw, ctx, **params):
    t = ctx.t("evacuate_manifold")
    ctx.narrate("Appendix H: Evacuate Manifold")

    hw["VP"].on()
    hw["MVV"].open()
    branches = [hw["MFGV"], hw["HFGV"]]
    low_flow = hw.get("LFGV")
    if low_flow is not None and low_flow.relay_num is not None:
        branches.append(low_flow)
    else:
        ctx.narrate("LFGV is unassigned; its branch is not included in the pumpdown.")
    for valve in branches:
        valve.open()
    ctx.sleep(t["mvv_evac_sec"])
    for valve in reversed(branches):
        valve.close()
    hw["MVV"].close()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()
