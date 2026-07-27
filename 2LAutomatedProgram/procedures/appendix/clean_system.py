"""Appendix P. Clean System.

Long-duration chamber pumpdown for deep cleaning, then refill to ~1 atm and vent
back down to atmospheric before returning the manifold to vacuum.
"""

from core import sensing
from procedures.appendix import evacuate_manifold

NAME = "Clean System"


def run(hw, ctx, **params):
    t = ctx.t("clean_system")
    ctx.narrate("Appendix P: Clean System (deep pumpdown)")
    spt = hw["SPT"]

    hw["VP"].on()
    hw["GIV"].open()
    hw["HFGV"].open()   # V3: high-flow leg open for the full hour of pumpdown
    hw["MPIV"].open()
    ctx.sleep(t["deep_pumpdown_sec"])
    hw["VP"].off()

    hw["V4"].open()
    hw["SPTV"].open()
    sensing.wait_until_above(ctx, spt, t["fill_pressure_torr"],
                             timeout=t.get("pressure_timeout_sec"))
    hw["V4"].close()

    hw["VRV"].open()
    sensing.wait_until_below(ctx, spt, t["vent_pressure_torr"] + t["vent_threshold_torr"],
                             timeout=t.get("pressure_timeout_sec"))
    hw["SPTV"].close()
    hw["VRV"].close()
    hw["MPIV"].close()
    hw["HFGV"].close()
    hw["GIV"].close()

    evacuate_manifold.run(hw, ctx)
