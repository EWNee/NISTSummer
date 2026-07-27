"""Appendix F. Add Liquid Reactants.

Adds liquid components for the reaction (must be done before gases to ensure
sufficient vaporization).

CHANGED IN V3: dosing is now PID control of the LCV solenoid, not a bang-bang
open/close of LIPV. LIPV is opened once to put the liquid line on the chamber,
LCV meters the actual charge, and both then close. V2's "if the settled pressure
deviated from target, repeat steps 4-7" retry loop is gone from V3 -- closing
the loop on LCV is what replaces it -- so this runs a single dose and reports
the settled pressure.

Params:
    target_pressure_torr: desired liquid partial pressure (required)

The metering step is delegated to core.sensing.dose_to_pressure, which is where
the PID controller itself lives.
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

    hw["LIPV"].open()
    # Meter through LCV, not LIPV (V3). dose_to_pressure opens and closes LCV.
    sensing.dose_to_pressure(ctx, hw["LCV"], spt, target_pressure_torr,
                             tolerance=t["dose_tolerance_torr"],
                             timeout=t.get("dose_timeout_sec"))
    hw["LIPV"].close()

    # Wait for stabilization, logging every interval.
    final = sensing.wait_until_steady(ctx, spt, t["steady_threshold_torr_per_min"],
                                      t["log_interval_sec"])

    hw["SPTV"].close()
    return {"final_pressure_torr": final}
