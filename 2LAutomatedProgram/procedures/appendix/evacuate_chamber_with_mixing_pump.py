"""Appendix D. Evacuate Chamber with Mixing Pump Lines.

Pull vacuum on the chamber and mixing lines -- also evacuates the SPTV tubing
section. Logs the achieved vacuum; raises if it can't reach target (the
procedure says "if not low enough, stop").

Returns {"vacuum_torr": float}.
"""

from core import sensing

NAME = "Evacuate Chamber with Mixing Pump Lines"


class VacuumNotReachedError(RuntimeError):
    pass


def run(hw, ctx, **params):
    t = ctx.t("evacuate_chamber_with_mixing_pump")
    vacuum_target_torr = ctx.t("global")["vacuum_threshold_torr"]
    ctx.narrate("Appendix D: Evacuate Chamber with Mixing Pump Lines")
    spt = hw["SPT"]

    hw["VP"].on()
    hw["MVV"].open()
    hw["GIV"].open()
    hw["HFGV"].open()   # V3: high-flow leg, so pumpdown isn't throttled by MFGV
    hw["MPIV"].open()
    hw["MP32"].elevate()
    ctx.sleep(t["mp32_settle_sec"])
    hw["SPTV"].open()

    vacuum = sensing.wait_until_below(
        ctx, spt, vacuum_target_torr, timeout=t.get("vacuum_timeout_sec")
    )

    hw["MPIV"].close()
    hw["HFGV"].close()
    hw["GIV"].close()
    hw["MVV"].close()
    hw["MP32"].default()
    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()

    if ctx.paced_walkthrough:
        ctx.log("[VIRTUAL] No chamber vacuum measurement was taken.")
    else:
        ctx.log(f"Chamber vacuum condition: {vacuum} Torr")

    low_enough = ctx.simulate or (vacuum is not None and vacuum < vacuum_target_torr)
    hw["SPTV"].close()
    if not low_enough:
        raise VacuumNotReachedError(
            f"Chamber did not reach {vacuum_target_torr} Torr (got {vacuum})."
        )

    return {"vacuum_torr": vacuum}
