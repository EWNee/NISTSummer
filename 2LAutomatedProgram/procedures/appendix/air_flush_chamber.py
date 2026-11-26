"""Appendix A. Air Flush Chamber.

Short chamber clean -- rush air into the chamber through the manifold, pull it
out through the vacuum line. Ends by evacuating the manifold.
"""

from procedures.appendix import evacuate_manifold

NAME = "Air Flush Chamber"


def run(hw, ctx, **params):
    t = ctx.t("air_flush_chamber")
    ctx.narrate("Appendix A: Air Flush Chamber")

    hw["VP"].on()
    hw["MPIV"].open()
    hw["GIV"].open()
    hw["HFGV"].open()   # V3: bulk air flow bypasses the MFGV metering valve
    hw["V4"].open()
    ctx.sleep(t["flush_duration_sec"])
    hw["V4"].close()
    hw["HFGV"].close()
    hw["GIV"].close()
    hw["MPIV"].close()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()

    evacuate_manifold.run(hw, ctx)
