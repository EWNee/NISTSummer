"""Appendix H. Evacuate Manifold.

Brings the manifold to a vacuum. Called at the end of several other appendices
to return the manifold to its default (evacuated) condition.
"""

NAME = "Evacuate Manifold"


def run(hw, ctx, **params):
    t = ctx.t("evacuate_manifold")
    ctx.narrate("Appendix H: Evacuate Manifold")

    hw["VP"].on()
    hw["MVV"].open()
    ctx.sleep(t["mvv_evac_sec"])
    hw["MVV"].close()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()
