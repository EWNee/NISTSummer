"""Master Procedure: Ignition / Post-Ignition.

The ignition circuit isn't working yet, so the fire step is stubbed. This phase
runs everything up to and including the attempt to trigger; the HVPS on/off
relay is real, but voltage/current readback and the trigger raise
NotImplementedError, which is caught here and surfaced clearly (Message Window /
log) rather than crashing the run. The post-ignition purge/vent/flush steps then
run normally (they're safe on an unignited chamber).

When the ignition hardware comes online, only hardware/hvps_ignition_stub.py
changes -- this phase already calls the right methods.
"""

from procedures.jobs import StepSpec, appendix_step


def _flood_manifold_air_inline(hw, ctx, **_):
    t = ctx.timings.get("ignition_post_ignition", {})
    ctx.narrate("Flooding manifold with air (V4)...")
    hw["V4"].open()
    ctx.sleep(t.get("air_flood_duration_sec", 10))
    hw["V4"].close()


def _ignite_inline(hw, ctx, target_energy_mj=None, capacitance_uf=None,
                   voltage_kv=None, energy_source="", **_):
    ig = getattr(ctx, "ignition", None)
    t = ctx.timings.get("ignition_post_ignition", {})

    if ig is None:
        ctx.error("No ignition system available; skipping ignition.")
        return

    # The target energy + capacitor/voltage setpoint come from the ignition-
    # energy lookup table via the recipe (see core.ignition / the Equivalence
    # Sweep). Report them, and (when the circuit is live) charge to voltage_kv.
    if target_energy_mj is not None:
        ctx.narrate(f"Target ignition energy: {target_energy_mj:.4g} mJ "
                    f"[{energy_source}] -> {capacitance_uf} uF @ {voltage_kv} kV.")
        # FUTURE: if the loaded capacitor != capacitance_uf, prompt for a manual
        # swap (Appendix I) before charging. Then: ig.set_charge_voltage(voltage_kv).
        if voltage_kv is not None:
            try:
                ig.set_charge_voltage(voltage_kv)
            except NotImplementedError:
                ctx.narrate("[STUB] HVPS charge-voltage control not available yet.")

    ctx.narrate("Turning HVPS on...")
    ig.hvps_on()
    try:
        # Real hardware would verify these; the stubs raise for now.
        try:
            v = ig.read_voltage()
            ctx.log(f"HVPS voltage: {v}")
        except NotImplementedError:
            ctx.narrate("[STUB] HVPS voltage readback not available yet.")
        try:
            i = ig.read_current_draw()
            ctx.log(f"HVPS current draw: {i}")
        except NotImplementedError:
            ctx.narrate("[STUB] HVPS current-draw readback not available yet.")

        try:
            ig.trigger(daq_head_start_ms=t.get("daq_head_start_ms", 15))
            ctx.narrate("Ignition triggered.")
        except NotImplementedError:
            ctx.error("Ignition circuit is not available yet -- cannot fire the spark. "
                      "Proceeding to post-ignition purge without ignition.")
            ctx.prompt("Ignition hardware unavailable (expected for now). "
                       "Acknowledge to continue to the post-ignition purge.")
    finally:
        ctx.narrate("Turning HVPS off...")
        ig.hvps_off()


def build_steps(params, *, trial=0):
    label = f" (trial {trial + 1})" if params.num_trials > 1 else ""
    return [
        StepSpec("inline", "flood_manifold_air", f"Flood manifold with air{label}",
                 run=_flood_manifold_air_inline),
        StepSpec("inline", "ignite", f"Ignition{label}",
                 run=_ignite_inline,
                 params={"target_energy_mj": params.target_ignition_energy_mj,
                         "capacitance_uf": params.capacitor_capacitance_uf,
                         "voltage_kv": params.capacitor_voltage_kv,
                         "energy_source": params.ignition_energy_source}),
        appendix_step("C", name=f"Post-Ignition Purge Chamber{label}"),
        appendix_step("R", name=f"Vacuum Vent Chamber{label}"),
        appendix_step("A", name=f"Air Flush Chamber{label}"),
        appendix_step("R", name=f"Vacuum Vent Chamber{label}"),
    ]
