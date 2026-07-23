"""Appendix N. Check VP/MP Function.

Safety check during initial startup: run each pump briefly and have the operator
confirm they hear it turn on and off.
"""

NAME = "Check VP/MP Function"


def run(hw, ctx, **params):
    t = ctx.t("check_vp_mp_function")
    ctx.narrate("Appendix N: Check VP/MP Function")

    # Vacuum pump
    hw["VRV"].open()
    hw["VP"].on()
    ctx.sleep(t["run_wait_sec"])
    ctx.prompt("Confirm you heard the VACUUM PUMP (VP) turn on.")
    hw["VP"].off()
    hw["VRV"].close()

    # Mixing pump
    hw["MP31"].elevate()
    hw["MP32"].elevate()
    hw["GIV"].open()
    hw["MPIV"].open()
    hw["MP"].on()
    ctx.sleep(t["run_wait_sec"])
    ctx.prompt("Confirm you heard the MIXING PUMP (MP) turn on.")
    hw["MP"].off()
    hw["MPIV"].close()
    hw["GIV"].close()
    hw["MP32"].default()
    hw["MP31"].default()
