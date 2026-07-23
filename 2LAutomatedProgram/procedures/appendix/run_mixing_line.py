"""Appendix E. Run Mixing Line.

Mixes chamber gases through the mixing line, then waits for the pressure to
settle (temperature stabilization), logging every interval.

Returns {"settled_pressure_torr": float}.
"""

from core import sensing

NAME = "Run Mixing Line"


def run(hw, ctx, **params):
    t = ctx.t("run_mixing_line")
    ctx.narrate("Appendix E: Run Mixing Line")
    spt = hw["SPT"]

    hw["MP31"].elevate()
    hw["MP32"].elevate()
    hw["GIV"].open()
    hw["MPIV"].open()
    hw["MP"].on()
    ctx.sleep(t["mix_duration_sec"])
    hw["MP"].off()
    hw["MPIV"].close()
    hw["GIV"].close()
    hw["MP32"].default()
    hw["MP31"].default()

    hw["SPTV"].open()
    settled = sensing.wait_until_steady(
        ctx, spt, t["steady_threshold_torr_per_min"], t["log_interval_sec"]
    )
    hw["SPTV"].close()

    return {"settled_pressure_torr": settled}
