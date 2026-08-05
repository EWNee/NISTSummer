"""Appendix B. Vacuum Test.

Check for total-system leaks under chamber vacuum: pump down, record the final
vacuum pressure, then measure the pressure climb (leak rate) over a fixed window.

Returns {"final_vacuum_torr": float, "leak_rate_torr_per_min": float} so the
caller can compare against a threshold.

NOTE on procedure ambiguity (unchanged in V3): the doc lists "Close MVV" though MVV
is never opened in this appendix, and does not explicitly close SPTV at the end.
Per the doc's global rule that every subprocess ends in default state, SPTV/MVV
are returned to default here. Flag for V3 cleanup.
"""

from core import sensing

NAME = "Vacuum Test"


def run(hw, ctx, **params):
    t = ctx.t("vacuum_test")
    vacuum_threshold_torr = ctx.t("global")["vacuum_threshold_torr"]
    ctx.narrate("Appendix B: Vacuum Test")
    spt = hw["SPT"]

    hw["VP"].on()
    hw["MPIV"].open()
    hw["SPTV"].open()

    # Record final vacuum pressure once pumped down below threshold.
    final_vacuum = sensing.wait_until_below(
        ctx, spt, vacuum_threshold_torr, timeout=t.get("vacuum_timeout_sec")
    )
    ctx.log(f"Final vacuum pressure: {final_vacuum} Torr")

    hw["MPIV"].close()
    hw["MVV"].close()   # doc-listed; defensive (MVV not opened in this appendix)

    # Isolated leak rate: pressure climb over the measurement window.
    leak_rate = sensing.measure_leak_rate(ctx, spt, t["leak_check_duration_sec"])

    hw["VRV"].open()
    ctx.sleep(t["vrv_relief_duration_sec"])
    hw["VRV"].close()
    hw["VP"].off()

    hw["SPTV"].close()   # return to default (doc omits this; see module docstring)

    return {"final_vacuum_torr": final_vacuum, "leak_rate_torr_per_min": leak_rate}
