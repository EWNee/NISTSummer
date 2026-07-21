"""Appendix R. Vacuum Vent Chamber.

Evacuate just the chamber with no gas flow.
"""

NAME = "Vacuum Vent Chamber"


def run(hw, ctx, **params):
    t = ctx.t("vacuum_vent_chamber")
    ctx.narrate("Appendix R: Vacuum Vent Chamber")

    hw["VP"].on()
    hw["MVV"].open()
    hw["GIV"].open()
    ctx.sleep(t["evac_duration_sec"])
    hw["GIV"].close()
    hw["MVV"].close()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()
