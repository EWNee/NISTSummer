"""Appendix G. Add Gas Reactants.

Adds a single gas to the chamber. Called once per gas in the reaction, smallest
to highest partial pressure. Doses through GIV after admitting the gas to the
manifold via its supply valve, records leak rate and final pressure, then
evacuates the manifold.

Params:
    gas_valve: supply valve label for this gas (e.g. "V6" for N2)  [required]
    target_pressure_torr: desired partial pressure                  [required]

The dosing step delegates to core.sensing.dose_to_pressure (PID hook).
"""

from core import sensing
from procedures.appendix import evacuate_manifold

NAME = "Add Gas Reactants"


def run(hw, ctx, *, gas_valve=None, target_pressure_torr=None, **params):
    if gas_valve is None or target_pressure_torr is None:
        raise ValueError("add_gas_reactants requires gas_valve and target_pressure_torr.")

    t = ctx.t("add_gas_reactants")
    ctx.narrate(f"Appendix G: Add Gas Reactants ({gas_valve} -> {target_pressure_torr} Torr)")
    spt = hw["SPT"]
    supply = hw[gas_valve]

    hw["SPTV"].open()
    sensing.wait_until_steady(ctx, spt, t["steady_threshold_torr_per_min"],
                              t["log_interval_sec"])

    supply.open()
    ctx.sleep(t["manifold_fill_wait_sec"])   # let manifold fill

    # Dose through GIV to target (PID hook lives in dose_to_pressure).
    sensing.dose_to_pressure(ctx, hw["GIV"], spt, target_pressure_torr,
                             tolerance=t["dose_tolerance_torr"],
                             timeout=t.get("dose_timeout_sec"))
    supply.close()

    final = sensing.wait_until_steady(ctx, spt, t["steady_threshold_torr_per_min"],
                                      t["log_interval_sec"])
    leak_rate = sensing.measure_leak_rate(ctx, spt, t["log_interval_sec"])
    ctx.log(f"{gas_valve} final pressure: {final} Torr, leak rate: {leak_rate} Torr/min")

    hw["SPTV"].close()
    evacuate_manifold.run(hw, ctx)

    return {"final_pressure_torr": final, "leak_rate_torr_per_min": leak_rate}
