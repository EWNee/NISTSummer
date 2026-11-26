"""Appendix R. Vacuum Vent Chamber.

Evacuate just the chamber with no gas flow.

CHANGED IN V3: MPIV is opened as well, so the mixing-line side is pulled down
with the chamber rather than being left at pressure, and HFGV joins GIV so the
vent runs through the high-flow leg instead of being throttled by MFGV.
"""

NAME = "Vacuum Vent Chamber"


def run(hw, ctx, **params):
    t = ctx.t("vacuum_vent_chamber")
    ctx.narrate("Appendix R: Vacuum Vent Chamber")

    hw["VP"].on()
    hw["MVV"].open()
    hw["MPIV"].open()
    hw["GIV"].open()
    hw["HFGV"].open()
    ctx.sleep(t["evac_duration_sec"])
    hw["HFGV"].close()
    hw["GIV"].close()
    hw["MPIV"].close()
    hw["MVV"].close()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()
