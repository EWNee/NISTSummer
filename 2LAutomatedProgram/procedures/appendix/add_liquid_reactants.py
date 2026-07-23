"""Appendix F. Add Liquid Reactants.

Adds liquid components for the reaction (must be done before gases to ensure
sufficient vaporization). Doses through LIPV up to a target partial pressure,
then waits for the pressure to stabilize; repeats if the settled pressure has
deviated significantly from target.

Params:
    target_pressure_torr: desired liquid partial pressure (required)

The "wait until SPT matches desired pressure (partial pressure method + PID)"
step is delegated to core.sensing.dose_to_pressure -- the future PID controller
slots in there without touching this file.
"""

from core import sensing

NAME = "Add Liquid Reactants"


def run(hw, ctx, *, target_pressure_torr=None, **params):
    if target_pressure_torr is None:
        raise ValueError("add_liquid_reactants requires target_pressure_torr.")

    t = ctx.t("add_liquid_reactants")
    ctx.narrate(f"Appendix F: Add Liquid Reactants (target {target_pressure_torr} Torr)")
    spt = hw["SPT"]

    hw["SPTV"].open()
    # "Wait until SPT normalizes" -- stabilization before dosing.
    sensing.wait_until_steady(ctx, spt, t["steady_threshold_torr_per_min"],
                              t["log_interval_sec"])

    attempts = 0
    max_attempts = t["max_repeat_attempts"]
    final = None
    while True:
        attempts += 1
        # Dose through LIPV to target (PID hook lives in dose_to_pressure).
        sensing.dose_to_pressure(ctx, hw["LIPV"], spt, target_pressure_torr,
                                 tolerance=t["dose_tolerance_torr"],
                                 timeout=t.get("dose_timeout_sec"))
        # Wait for stabilization, logging every interval.
        final = sensing.wait_until_steady(ctx, spt, t["steady_threshold_torr_per_min"],
                                          t["log_interval_sec"])

        if ctx.simulate or final is None:
            break
        deviation = abs(final - target_pressure_torr)
        if deviation <= t["deviation_threshold_torr"]:
            break
        if attempts >= max_attempts:
            ctx.error(f"Liquid dose still off target after {attempts} attempts "
                      f"(final {final}, target {target_pressure_torr}). Continuing.")
            break
        ctx.narrate(f"Liquid pressure off target by {deviation:.3g} Torr; repeating dose.")

    hw["SPTV"].close()
    return {"final_pressure_torr": final, "attempts": attempts}
