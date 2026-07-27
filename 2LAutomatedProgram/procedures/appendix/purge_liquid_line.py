"""Appendix M. Purge Liquid Line.

Ensures the liquid line only contains the liquid in question.

CHANGED IN V3: LCV is opened too, so the bleed pulls through the new metering
solenoid rather than stopping at it and leaving old liquid trapped downstream.
"""

NAME = "Purge Liquid Line"


def run(hw, ctx, **params):
    t = ctx.t("purge_liquid_line")
    ctx.narrate("Appendix M: Purge Liquid Line")

    hw["VP"].on()
    hw["MPIV"].open()
    hw["LIPV"].open()
    hw["LCV"].open()
    ctx.sleep(t["purge_settle_sec"])
    hw["LCV"].close()
    hw["LIPV"].close()
    hw["MPIV"].close()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()
