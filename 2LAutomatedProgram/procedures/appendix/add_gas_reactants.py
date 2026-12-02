"""Appendix G. Add Gas Reactants.

Adds a single gas to the chamber. Called once per gas in the reaction, smallest
to highest partial pressure. Admits the gas to the manifold via its supply
valve, doses into the chamber, records leak rate and final pressure, then
evacuates the manifold.

CHANGED IN V3: GIV is opened once as the chamber gas inlet and the charge is
metered by the selected gas-flow solenoid (MFGV by default) -- V2 bang-banged GIV itself. The
supply valve range also widened from V1-V6 to V1-V8, since R1/R2 moved off the
shared CO2/CH4 lines onto their own valves (V7/V8).

Params:
    gas_valve: supply valve label for this gas (e.g. "V6" for N2)  [required]
    target_pressure_torr: desired partial pressure                  [required]
    flow_valve: HFGV, MFGV, or LFGV metering branch (default MFGV)

The metering step delegates to core.sensing.dose_to_pressure (PID controller).
"""

from core import sensing
from core.gas_flow import DEFAULT_GAS_FLOW_VALVE, unclosed_branches, valve_unavailable_reason
from procedures.appendix import evacuate_manifold

NAME = "Add Gas Reactants"


def run(hw, ctx, *, gas_valve=None, target_pressure_torr=None,
        flow_valve=DEFAULT_GAS_FLOW_VALVE, **params):
    if gas_valve is None or target_pressure_torr is None:
        raise ValueError("add_gas_reactants requires gas_valve and target_pressure_torr.")
    if reason := valve_unavailable_reason(hw, flow_valve):
        raise ValueError(reason)
    if not_closed := unclosed_branches(hw):
        raise ValueError("Close these gas flow valves before dosing: " + ", ".join(not_closed))

    t = ctx.t("add_gas_reactants")
    ctx.narrate(f"Appendix G: Add Gas Reactants ({gas_valve} -> {target_pressure_torr} Torr via {flow_valve})")
    spt = hw["SPT"]
    supply = hw[gas_valve]

    hw["SPTV"].open()
    sensing.wait_until_steady(ctx, spt, t["steady_threshold_torr_per_min"],
                              t["log_interval_sec"])

    supply.open()
    ctx.sleep(t["manifold_fill_wait_sec"])   # let manifold fill

    hw["GIV"].open()
    # Meter through the selected branch, not GIV. Other branches stay closed.
    sensing.dose_to_pressure(ctx, hw[flow_valve], spt, target_pressure_torr,
                             tolerance=t["dose_tolerance_torr"],
                             timeout=t.get("dose_timeout_sec"))
    hw["GIV"].close()
    supply.close()

    final = sensing.wait_until_steady(ctx, spt, t["steady_threshold_torr_per_min"],
                                      t["log_interval_sec"])
    leak_rate = sensing.measure_leak_rate(ctx, spt, t["log_interval_sec"])
    if not ctx.paced_walkthrough:
        ctx.log(f"{gas_valve} final pressure: {final} Torr, leak rate: {leak_rate} Torr/min")

    hw["SPTV"].close()
    evacuate_manifold.run(hw, ctx)

    return {"final_pressure_torr": final, "leak_rate_torr_per_min": leak_rate}
