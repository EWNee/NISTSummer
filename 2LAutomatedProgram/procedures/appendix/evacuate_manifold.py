"""Appendix H. Evacuate Manifold.

Brings the manifold to a vacuum. Called at the end of several other appendices
to return the manifold to its default (evacuated) condition.

CHANGED IN V3: GCV and HFGV are opened during the pumpdown so both legs of the
new gas-control section evacuate too, not just the manifold up to them. GIV
stays closed throughout -- this evacuates the manifold, never the chamber.
"""

NAME = "Evacuate Manifold"


def run(hw, ctx, **params):
    t = ctx.t("evacuate_manifold")
    ctx.narrate("Appendix H: Evacuate Manifold")

    hw["VP"].on()
    hw["MVV"].open()
    hw["GCV"].open()
    hw["HFGV"].open()
    ctx.sleep(t["mvv_evac_sec"])
    hw["HFGV"].close()
    hw["GCV"].close()
    hw["MVV"].close()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()
