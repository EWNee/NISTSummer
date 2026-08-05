"""Master Procedure: Ignition / Post-Ignition.

The ignition circuit (HVPS relay, charge-voltage set, spark trigger) is real --
see hardware/hvps_ignition_stub.py. Only HVPS voltage/current readback remain
stubbed (no readback hardware exists yet); those two calls raise
NotImplementedError, which is caught here and surfaced clearly (Message Window /
log) rather than crashing the run. A trigger() failure (e.g. DAQ unavailable) is
handled the same way, so a bench with no NI driver installed still runs the
phase end to end. The post-ignition purge/vent/flush steps then run normally.

When HVPS readback hardware comes online, only hardware/hvps_ignition_stub.py
changes -- this phase already calls the right methods.

DPT CAPTURE. ProcedureV3 says "Trigger ignition -- also triggers DAQ with 15 ms
head start". IgnitionSystem.trigger() (hardware/hvps_ignition_stub.py) now owns
that sequencing itself -- arm DAQ -> wait daq_head_start_ms -> energize the
relay -> read the settled trace (adaptive length; read_capture() streams until
the pressure rise flattens back out, capped by dpt.max_capture_sec, see
hardware/dpt.py) -- so this phase just calls ig.trigger() and gets the trace
back. That also makes a manual energize from the GUI (Manual Ignition tab)
behave identically: the same head start applies no matter who triggered the
discharge.

A DAQ failure never blocks the shot: a missing trace is a lost measurement, but
refusing to fire a chamber that is already filled and charged is worse (see
IgnitionSystem._discharge).
"""

from hardware.hvps_ignition_stub import IgnitionUnavailableError
from procedures.jobs import StepSpec, appendix_step


def _flood_manifold_air_inline(hw, ctx, **_):
    t = ctx.timings.get("ignition_post_ignition", {})
    ctx.narrate("Flooding manifold with air (V4)...")
    hw["V4"].open()
    ctx.sleep(t.get("air_flood_duration_sec", 10))
    hw["V4"].close()


def _judge_and_save_dpt(ctx, trace, *, trial=0):
    """Flag a dud shot and (optionally) save the trace. trace may be None (no
    recorder bound, or the capture couldn't be armed/read) -- IgnitionSystem
    already logged why. Never raises into the run."""
    if trace is None:
        return
    t_dpt = ctx.timings.get("dpt", {})
    peak = trace.peak_torr
    noise = trace.baseline_noise_torr
    # A "peak" that never leaves the baseline noise means nothing burned --
    # worth saying plainly, since the trace file will otherwise look valid.
    if peak is not None and noise is not None and noise > 0 and peak < 3.0 * noise:
        ctx.log("DPT: peak is within 3x the baseline noise -- no pressure rise detected.")

    if t_dpt.get("save_traces", True):
        recorder = getattr(ctx, "dpt_recorder", None)
        if recorder is None:
            return
        try:
            path = recorder.save_trace(trace, tag=f"trial{trial + 1}")
            ctx.log(f"DPT trace saved: {path}")
        except Exception as e:
            ctx.error(f"Could not save the DPT trace ({e}); the reading above still stands.")


def _ignite_inline(hw, ctx, target_energy_mj=None, capacitance_uf=None,
                   voltage_kv=None, energy_source="", trial=0, **_):
    ig = getattr(ctx, "ignition", None)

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
            except (NotImplementedError, IgnitionUnavailableError) as e:
                ctx.narrate(f"[STUB] HVPS charge-voltage control not available ({e}).")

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

        # ig.trigger() owns the DPT sequencing: arm -> 15 ms head start ->
        # energize the relay -> read the settled trace. See the module
        # docstring.
        fired = False
        trace = None
        try:
            trace = ig.trigger()
            fired = True
            ctx.narrate("Ignition triggered.")
        except (NotImplementedError, IgnitionUnavailableError) as e:
            ctx.error(f"Ignition circuit is not available ({e}) -- cannot fire the spark.")
        _judge_and_save_dpt(ctx, trace, trial=trial)

        if not fired:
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
                         "energy_source": params.ignition_energy_source,
                         "trial": trial}),
        appendix_step("C", name=f"Post-Ignition Purge Chamber{label}"),
        appendix_step("R", name=f"Vacuum Vent Chamber{label}"),
        appendix_step("A", name=f"Air Flush Chamber{label}"),
        appendix_step("R", name=f"Vacuum Vent Chamber{label}"),
    ]
