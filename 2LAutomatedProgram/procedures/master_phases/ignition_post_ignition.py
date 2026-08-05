"""Master Procedure: Ignition / Post-Ignition.

The ignition circuit isn't working yet, so the fire step is stubbed. This phase
runs everything up to and including the attempt to trigger; the HVPS on/off
relay is real, but voltage/current readback and the trigger raise
NotImplementedError, which is caught here and surfaced clearly (Message Window /
log) rather than crashing the run. The post-ignition purge/vent/flush steps then
run normally (they're safe on an unignited chamber).

When the ignition hardware comes online, only hardware/hvps_ignition_stub.py
changes -- this phase already calls the right methods.

DPT CAPTURE. ProcedureV3 says "Trigger ignition -- also triggers DAQ with 15 ms
head start". The DAQ is REAL (hardware/dpt.py) even though the spark is not, so
this phase owns the capture directly rather than hiding it inside
IgnitionSystem.trigger():

    arm DAQ  ->  wait head_start_ms  ->  fire spark  ->  read trace (adaptive
    length -- read_capture() streams samples until the pressure rise settles
    back to flat, capped by dpt.max_capture_sec; see hardware/dpt.py)

Arming first is not an implementation convenience, it is the procedure: those
pre-spark milliseconds are the baseline the whole trace is zeroed against (a
piezo transducer has no absolute zero of its own). Keeping the two decoupled
also means the DPT records a real baseline trace on every run TODAY, which is
how you verify the DAQ chain before the ignition circuit exists -- and when the
spark comes online, nothing about this path changes.

A DAQ failure never blocks the shot: a missing trace is a lost measurement, but
refusing to fire a chamber that is already filled and charged is worse.
"""

import time

from procedures.jobs import StepSpec, appendix_step


def _precise_sleep(seconds):
    """Sleep that is NOT skipped in simulate mode.

    ctx.sleep() short-circuits when skip_waits is set, which is right for
    procedure waits but wrong for the DAQ head start -- that interval defines
    the baseline window of the capture, so collapsing it would leave the trace
    with nothing to zero against."""
    if seconds > 0:
        time.sleep(seconds)


def _flood_manifold_air_inline(hw, ctx, **_):
    t = ctx.timings.get("ignition_post_ignition", {})
    ctx.narrate("Flooding manifold with air (V4)...")
    hw["V4"].open()
    ctx.sleep(t.get("air_flood_duration_sec", 10))
    hw["V4"].close()


def _arm_dpt(ctx):
    """Start the DPT capture. Returns the recorder, or None if unavailable.

    Swallows every DAQ failure by design -- see the module docstring."""
    recorder = getattr(ctx, "dpt_recorder", None)
    if recorder is None:
        ctx.log("No DPT recorder configured; ignition will not be recorded.")
        return None
    try:
        recorder.arm()
        return recorder
    except Exception as e:
        ctx.error(f"Could not arm the DPT capture ({e}). Firing anyway; "
                  f"this shot will have no pressure trace.")
        return None


def _collect_dpt(ctx, recorder, *, trial=0):
    """Read, summarize and save the trace. Never raises into the run."""
    if recorder is None:
        return None
    t_dpt = ctx.timings.get("dpt", {})
    try:
        trace = recorder.read_capture()
    except Exception as e:
        ctx.error(f"DPT capture failed to read back ({e}); no trace for this shot.")
        try:
            recorder.abort()
        except Exception:
            pass
        return None

    ctx.log(f"DPT trace: {trace.summary()}")
    peak = trace.peak_torr
    noise = trace.baseline_noise_torr
    # A "peak" that never leaves the baseline noise means nothing burned --
    # worth saying plainly, since the trace file will otherwise look valid.
    if peak is not None and noise is not None and noise > 0 and peak < 3.0 * noise:
        ctx.log("DPT: peak is within 3x the baseline noise -- no pressure rise "
                "detected (expected while the ignition circuit is offline).")

    if t_dpt.get("save_traces", True):
        try:
            path = recorder.save_trace(trace, tag=f"trial{trial + 1}")
            ctx.log(f"DPT trace saved: {path}")
        except Exception as e:
            ctx.error(f"Could not save the DPT trace ({e}); the reading above still stands.")
    return trace


def _ignite_inline(hw, ctx, target_energy_mj=None, capacitance_uf=None,
                   voltage_kv=None, energy_source="", trial=0, **_):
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

        head_start_ms = t.get("daq_head_start_ms", 15)

        # --- DAQ first, then the spark (ProcedureV3's "15 ms head start") ---
        recorder = _arm_dpt(ctx)
        fired = False
        try:
            if recorder is not None:
                # Deliberately a real sleep, not ctx.sleep(): this is a
                # hardware-timing requirement of the measurement, not a
                # procedure wait, so --simulate's skip_waits must not collapse
                # it to zero or the baseline window would be empty.
                _precise_sleep(head_start_ms / 1000.0)
            try:
                ig.trigger(daq_head_start_ms=head_start_ms)
                fired = True
                ctx.narrate("Ignition triggered.")
            except NotImplementedError:
                ctx.error("Ignition circuit is not available yet -- cannot fire the spark. "
                          "Recording the DPT baseline anyway, then proceeding to the "
                          "post-ignition purge.")
        finally:
            # Always drain the capture, fired or not: an armed task left open
            # holds the DAQ channel and breaks the next trial.
            _collect_dpt(ctx, recorder, trial=trial)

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
