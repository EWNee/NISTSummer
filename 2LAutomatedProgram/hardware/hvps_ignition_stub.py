"""Ignition system: HVPS relay + ignition circuit (real) + HVPS readback (stubbed).

THE CIRCUIT
-----------
HVPS on/off is relay 29, wired through the normal Modbus component layer --
see hvps_on()/hvps_off()/hvps_is_on. Unchanged, always real.

Once the HVPS is on, it charges the capacitor bank to a target set by an LV
analog output on the NI cDAQ (cDAQ1Mod5/ao0 by default) that maps linearly to
the HV target: volts = kV * (lv_max_v / hv_max_kv). See set_charge_voltage().
This is ported from 2LManualProgram/DAQ/voltageOut.py.

A second, INTERNAL relay -- separate from the 32 Modbus relays, driven
directly on an NI cDAQ digital line (cDAQ1Mod4/port0/line0 by default) --
gates the capacitor bank itself:

    de-energized (False)  ->  capacitors CHARGE
    energized    (True)   ->  capacitors DISCHARGE (spark in the chamber)

This is ported from 2LManualProgram/DAQ/digitalOutput.py. trigger() pulses
that relay energized for discharge_pulse_ms (timings.yaml: ignition_circuit)
and returns it to de-energized (charging) afterward -- that pulse IS the spark.
discharge_capacitor() (Appendix I, change_capacitor_bank.py) fires the same
relay for a longer discharge_hold_sec to fully dump the bank before a
capacitor swap; it is the same physical action, just held longer and for a
different reason (safety dump, not ignition). energize_relay()/
de_energize_relay() are the same relay, held rather than pulsed, for manual
control (gui/manual_control_panel.py's IGT_IGB button).

Wiring (channels, LV/HV scale) lives in config/components.yaml under IGT_IGB;
hold times and the DPT head start live in config/timings.yaml -- same split as
hardware/dpt.py (wiring facts vs. tuning values).

DPT CAPTURE. If a DptRecorder is bound (bind_dpt_recorder(), or passed at
construction), EVERY discharge -- trigger(), discharge_capacitor(), or a
manual energize_relay() from the GUI -- arms it and waits
config.daq_head_start_ms (default 15 ms, same key dpt.py reads) before the
relay actually energizes, then reads back the settled trace once it's fired
and (if config.save_traces) saves it to data/dpt/*.csv. This is the single
choke point for both "start sampling before the spark" and "save what was
recorded," so both apply no matter which caller triggered the discharge --
including a manual flick of IGT_IGB from the GUI, which previously recorded
nothing. A DPT failure never blocks the discharge -- a missing trace is a
lost measurement, but refusing to fire an already-charged bank is worse.

The capture itself always stops the same way regardless of caller: it streams
samples until the pressure rise settles back to flat, capped by
config/timings.yaml's dpt.max_capture_sec (default 3 s) as a safety net for a
signal that never settles -- see hardware/dpt.py's DptRecorder/DptConfig,
which this and every other DPT caller (the automated shot, the Pressure
Monitoring deck's manual Trigger button) share.

STILL STUBBED: read_voltage() and read_current_draw(). Neither
2LManualProgram/DAQ script reads anything back -- there is no readback
hardware or calibration to port yet. When that sensor exists, this is the
file to fill in.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_COMPONENTS_YAML = Path(__file__).resolve().parent.parent / "config" / "components.yaml"

# Wiring defaults, from 2LManualProgram/DAQ/digitalOutput.py and voltageOut.py.
DEFAULT_RELAY_CHANNEL = "cDAQ1Mod4/port0/line0"
DEFAULT_VOLTAGE_CHANNEL = "cDAQ1Mod5/ao0"
DEFAULT_LV_MAX_V = 5.1
DEFAULT_HV_MAX_KV = 15.0

# Tuning defaults (timings.yaml: ignition_circuit).
DEFAULT_DISCHARGE_PULSE_MS = 100.0
DEFAULT_DISCHARGE_HOLD_SEC = 3.0
# Same key hardware/dpt.py reads for its own pretrigger sizing -- one source
# of truth for "how long before the spark does the baseline start."
DEFAULT_DAQ_HEAD_START_MS = 15.0


class IgnitionUnavailableError(RuntimeError):
    """The DAQ could not be reached for the ignition relay or voltage channel."""


def _import_nidaqmx():
    try:
        import nidaqmx
        return nidaqmx
    except ImportError as e:
        raise IgnitionUnavailableError(
            "nidaqmx is not installed -- ignition circuit unavailable. "
            "Install the NI-DAQmx driver and `pip install nidaqmx`."
        ) from e


class IgnitionCircuitConfig:
    """Everything about how the ignition circuit is wired and timed.

    relay_channel/voltage_channel/lv_max_v/hv_max_kv are hardware facts
    (config/components.yaml); the discharge durations are procedure/tuning
    values (config/timings.yaml)."""

    def __init__(self, relay_channel=DEFAULT_RELAY_CHANNEL,
                 voltage_channel=DEFAULT_VOLTAGE_CHANNEL,
                 lv_max_v=DEFAULT_LV_MAX_V, hv_max_kv=DEFAULT_HV_MAX_KV,
                 discharge_pulse_ms=DEFAULT_DISCHARGE_PULSE_MS,
                 discharge_hold_sec=DEFAULT_DISCHARGE_HOLD_SEC,
                 daq_head_start_ms=DEFAULT_DAQ_HEAD_START_MS,
                 save_traces=True):
        self.relay_channel = relay_channel
        self.voltage_channel = voltage_channel
        self.lv_max_v = lv_max_v
        self.hv_max_kv = hv_max_kv
        self.discharge_pulse_ms = discharge_pulse_ms
        self.discharge_hold_sec = discharge_hold_sec
        self.daq_head_start_ms = daq_head_start_ms
        # Whether a discharge's DPT trace is written to data/dpt/*.csv. Same
        # key ignition_post_ignition.py used to read directly before it
        # started letting IgnitionSystem own the save -- see _read_dpt().
        self.save_traces = save_traces

    @property
    def volts_per_kv(self) -> float:
        return self.lv_max_v / self.hv_max_kv


def load_config(timings=None, components_path=None) -> IgnitionCircuitConfig:
    """Assemble an IgnitionCircuitConfig from the two config files.

    Wiring (channels, voltage scale) comes from the IGT_IGB entry in
    components.yaml; discharge durations from timings.yaml. Anything missing
    falls back to the dataclass defaults, so a partial config still runs."""
    cfg = IgnitionCircuitConfig()

    path = Path(components_path) if components_path else _COMPONENTS_YAML
    try:
        import yaml
        spec = ((yaml.safe_load(path.read_text()) or {})
                .get("components", {}).get("IGT_IGB", {})) or {}
        cfg.relay_channel = spec.get("daq_relay_channel", cfg.relay_channel)
        cfg.voltage_channel = spec.get("daq_voltage_channel", cfg.voltage_channel)
        cfg.lv_max_v = float(spec.get("lv_max_v", cfg.lv_max_v))
        cfg.hv_max_kv = float(spec.get("hv_max_kv", cfg.hv_max_kv))
    except Exception as e:
        logger.warning("Could not read ignition-circuit wiring from %s (%s); using defaults.",
                       path.name, e)

    section = (timings or {}).get("ignition_circuit", {}) or {}
    cfg.discharge_pulse_ms = float(
        section.get("discharge_pulse_ms", cfg.discharge_pulse_ms))
    cfg.discharge_hold_sec = float(
        section.get("discharge_hold_sec", cfg.discharge_hold_sec))
    # Owned by the ignition_post_ignition section -- it's a property of the
    # shot, not of the relay -- same key hardware/dpt.py reads.
    cfg.daq_head_start_ms = float(
        (timings or {}).get("ignition_post_ignition", {}).get(
            "daq_head_start_ms", cfg.daq_head_start_ms))
    cfg.save_traces = bool(
        (timings or {}).get("dpt", {}).get("save_traces", cfg.save_traces))
    return cfg


class IgnitionSystem:
    def __init__(self, hvps_component, ctx=None, config=None, simulate=False,
                 dpt_recorder=None):
        """
        :param hvps_component: the HVPS AC component (relay 29) from the registry
        :param ctx: optional RunContext for narration/logging
        :param config: IgnitionCircuitConfig; defaults to load_config()'s defaults
        :param simulate: skip real nidaqmx calls, just log and track state
        :param dpt_recorder: optional hardware.dpt.DptRecorder. If bound, every
            discharge (trigger/discharge_capacitor/energize_relay) arms it and
            waits config.daq_head_start_ms before energizing the relay -- see
            the module docstring.
        """
        self._hvps = hvps_component
        self._ctx = ctx
        self._config = config or IgnitionCircuitConfig()
        self._simulate = simulate
        self._dpt_recorder = dpt_recorder
        # The circuit is assumed de-energized (charging-enabled) at rest, same
        # convention as every AC: state tracked from the last commanded write,
        # not read back (the relay has no coil-status readback either).
        self._charging = True

    def bind_context(self, ctx):
        self._ctx = ctx

    def bind_dpt_recorder(self, recorder):
        self._dpt_recorder = recorder

    @property
    def config(self) -> IgnitionCircuitConfig:
        return self._config

    @property
    def is_charging(self) -> bool:
        """True if the internal relay is de-energized (capacitors charging)."""
        return self._charging

    def _log(self, msg):
        if self._ctx is not None:
            self._ctx.log(msg)
        else:
            logger.info(msg)

    # -- real today: HVPS on/off relay ---------------------------------------
    def hvps_on(self):
        self._hvps.elevate()
        self._log("HVPS on.")

    def hvps_off(self):
        self._hvps.default()
        self._log("HVPS off.")

    @property
    def hvps_is_on(self) -> bool:
        return self._hvps.is_elevated

    # -- real today: charge-voltage target -----------------------------------
    def set_charge_voltage(self, voltage_kv: float):
        """Set the HVPS charge voltage (kV) via the LV analog output.

        Ported from 2LManualProgram/DAQ/voltageOut.py: writes
        voltage_kv * (lv_max_v/hv_max_kv) volts to the configured cDAQ AO
        channel. The target energy comes from the ignition-energy lookup table
        (core.ignition) via IgnitionEnergyTable.recommend_setpoint(); the
        Ignition phase (ignition_post_ignition.py) calls this before trigger().
        """
        if not (0.0 <= voltage_kv <= self._config.hv_max_kv):
            raise ValueError(
                f"Charge voltage {voltage_kv:g} kV out of range "
                f"(0-{self._config.hv_max_kv:g} kV).")
        target_v = voltage_kv * self._config.volts_per_kv

        if self._simulate:
            self._log(f"[SIM] Ignition charge voltage: {voltage_kv:.3g} kV "
                      f"-> {target_v:.3g} V on {self._config.voltage_channel}.")
            return

        nidaqmx = _import_nidaqmx()
        try:
            with nidaqmx.Task() as task:
                task.ao_channels.add_ao_voltage_chan(
                    self._config.voltage_channel, min_val=-10.0, max_val=10.0)
                task.write(target_v)
        except Exception as e:
            raise IgnitionUnavailableError(
                f"Could not set charge voltage on {self._config.voltage_channel}: {e}"
            ) from e
        self._log(f"Ignition charge voltage set: {voltage_kv:.3g} kV "
                  f"-> {target_v:.3g} V.")

    def read_voltage(self) -> float:
        raise NotImplementedError(
            "HVPS voltage readback not yet implemented (no readback hardware)."
        )

    def read_current_draw(self) -> float:
        raise NotImplementedError(
            "HVPS current-draw readback not yet implemented (no readback hardware)."
        )

    # -- real today: internal relay (charge-enable / discharge-spark) -------
    def _set_relay(self, energized: bool):
        """Write the internal relay. True = energized = discharging/spark;
        False = de-energized = charging enabled. Ported from
        2LManualProgram/DAQ/digitalOutput.py."""
        if self._simulate:
            self._charging = not energized
            self._log(f"[SIM] Ignition relay -> "
                      f"{'DISCHARGE (spark)' if energized else 'de-energized (charging)'}.")
            return

        nidaqmx = _import_nidaqmx()
        try:
            with nidaqmx.Task() as task:
                task.do_channels.add_do_chan(self._config.relay_channel)
                task.write(bool(energized))
        except Exception as e:
            raise IgnitionUnavailableError(
                f"Could not actuate ignition relay on {self._config.relay_channel}: {e}"
            ) from e
        self._charging = not energized

    def _arm_dpt(self):
        """Arm the bound DPT recorder, if any. Returns True if armed -- a
        failure (or no recorder bound) is logged and treated as "no trace this
        discharge," never as a reason not to fire."""
        recorder = self._dpt_recorder
        if recorder is None:
            return False
        try:
            recorder.arm()
            return True
        except Exception as e:
            self._log(f"Could not arm DPT capture ({e}); firing without a trace.")
            return False

    def _read_dpt(self, tag):
        """Read back the trace from an armed capture, save it (if
        config.save_traces), and return it -- or None."""
        recorder = self._dpt_recorder
        try:
            trace = recorder.read_capture()
        except Exception as e:
            self._log(f"DPT capture failed to read back ({e}); no trace for this discharge.")
            try:
                recorder.abort()
            except Exception:
                pass
            return None
        self._log(f"DPT trace: {trace.summary()}")

        if self._config.save_traces:
            try:
                path = recorder.save_trace(trace, tag=tag)
                self._log(f"DPT trace saved: {path}")
            except Exception as e:
                self._log(f"Could not save the DPT trace ({e}); the reading above still stands.")
        return trace

    def _discharge(self, hold_ms=None, tag="shot"):
        """Energize the relay -- the discharge/spark event -- sampling the DPT
        (if bound) starting config.daq_head_start_ms beforehand.

        hold_ms=None leaves the relay energized (manual control: see
        energize_relay()). A number auto-releases back to charging after that
        many ms (trigger()/discharge_capacitor()) -- a real sleep, not skipped
        in simulate mode's skip_waits (it's how long hardware would actually
        need, not a procedure wait); simulate mode skips it anyway since
        _set_relay skips the DAQ call regardless.

        Returns the DptTrace read (and, if config.save_traces, saved under
        `tag`) after firing, or None (no recorder bound, or the capture
        couldn't be armed/read). If the relay write itself fails, the
        exception still propagates (callers need to know the discharge didn't
        happen) -- but an armed capture is drained first regardless, so a
        failed discharge never leaves the DAQ channel held open."""
        armed = self._arm_dpt()
        if armed:
            head_start_s = self._config.daq_head_start_ms / 1000.0
            if head_start_s > 0:
                time.sleep(head_start_s)

        trace = None
        try:
            self._set_relay(True)
            if hold_ms is not None:
                if not self._simulate:
                    time.sleep(hold_ms / 1000.0)
                self._set_relay(False)
        finally:
            if armed:
                trace = self._read_dpt(tag)
        return trace

    def trigger(self, daq_head_start_ms: float = None, tag: str = "shot"):
        """Fire the spark: arm+head-start the DPT (if bound), energize the
        internal relay for config.discharge_pulse_ms, then release it back to
        charging. Returns the DptTrace, or None.

        `daq_head_start_ms` overrides config.daq_head_start_ms for this call;
        leave it None to use the configured value. `tag` names the saved CSV
        (data/dpt/<tag>_<timestamp>.csv) -- pass e.g. f"trial{trial+1}" for a
        multi-trial run."""
        ctx = self._ctx
        if self._simulate and ctx is not None and ctx.paced_walkthrough:
            # Rehearse the two configured waits and relay state changes without
            # arming even the synthetic pressure recorder or producing a trace.
            pulse = ctx.timings.get("ignition_circuit", {}).get(
                "discharge_pulse_ms", self._config.discharge_pulse_ms)
            head_start = daq_head_start_ms
            if head_start is None:
                head_start = ctx.timings.get("ignition_post_ignition", {}).get(
                    "daq_head_start_ms", self._config.daq_head_start_ms)
            self._log("[VIRTUAL] Rehearsing ignition timing; no pressure capture.")
            ctx.sleep(head_start / 1000.0)
            self._set_relay(True)
            try:
                ctx.sleep(pulse / 1000.0)
            finally:
                self._set_relay(False)
            return None

        self._log(f"Firing ignition spark ({self._config.discharge_pulse_ms:g} ms pulse).")
        if daq_head_start_ms is not None:
            saved = self._config.daq_head_start_ms
            self._config.daq_head_start_ms = daq_head_start_ms
            try:
                return self._discharge(self._config.discharge_pulse_ms, tag=tag)
            finally:
                self._config.daq_head_start_ms = saved
        return self._discharge(self._config.discharge_pulse_ms, tag=tag)

    def discharge_capacitor(self):
        """Software-commanded full capacitor discharge (Appendix I).

        Same relay action as trigger(), held for config.discharge_hold_sec
        instead of one spark's worth -- long enough to fully dump the bank
        before a capacitor swap. Returns the DptTrace, or None."""
        self._log(f"Discharging capacitor bank "
                  f"({self._config.discharge_hold_sec:g} s hold).")
        return self._discharge(self._config.discharge_hold_sec * 1000.0, tag="discharge")

    # -- manual control (gui/manual_control_panel.py's IGT_IGB button) -------
    def energize_relay(self):
        """Manually energize the internal relay: capacitors DISCHARGE (spark),
        and stay that way until de_energize_relay() is called. Arms/reads/
        saves the DPT the same way trigger() does. Returns the DptTrace, or
        None."""
        self._log("Manually energizing ignition relay (discharge).")
        return self._discharge(None, tag="manual_ignite")

    def de_energize_relay(self):
        """Manually de-energize the internal relay: capacitors resume
        CHARGING. Not a discharge event, so the DPT is not involved."""
        self._set_relay(False)
        self._log("Ignition relay de-energized (charging).")
