"""Dynamic pressure transducer (DPT) -- PCB piezoelectric gauge on the NI cDAQ.

Replaces the old hardware/dpt_stub.py. The signal path is:

    PCB piezo sensor -> PCB signal conditioner -> cDAQ analog input (voltage)

so this reads a plain AI VOLTAGE channel (not IEPE) -- the conditioner has
already done the charge-to-voltage work. That matches what
`2LManualProgram/DAQ/dynOverTime.py` does, and the calibration constants here
are taken from it: 10.22 mV/psi, converted to Torr.

THE SENSOR IS AC-COUPLED. A piezoelectric transducer measures pressure *change*
and its output drifts back toward zero; it cannot tell you absolute chamber
pressure (that is SPT's job). Every reading here is therefore relative to a
baseline, and the two consumers get that baseline differently:

  - DptSensor (live display / hw["DPT"].read()) subtracts an offset captured by
    zero(). Drift means a stale zero shows a slow wander -- re-zero before you
    care about the number.

  - DptRecorder (the ignition shot AND the manual "Trigger" capture) derives
    its baseline from the PRE-TRIGGER SAMPLES of the capture itself. This is
    the whole reason ProcedureV3 starts the DAQ with a head start before the
    spark: those pre-spark milliseconds are the only baseline that is truly
    contemporaneous with the event. It needs no separate zero() and cannot go
    stale.

CAPTURE LENGTH IS ADAPTIVE, not a fixed window. A combustion event is short and
its duration isn't known in advance, so DptRecorder streams samples
continuously and stops itself once the pressure rise has flattened out again
(see _collect_adaptive), rather than reading a fixed number of samples. A
`max_capture_sec` safety cap guarantees it stops even if the signal never
settles (e.g. a stuck sensor or a capture armed with nothing connected).

nidaqmx is imported lazily, exactly like the pyserial/opencv gauges in
hardware/sensors.py, so --simulate runs and the config smoke tests work on a
machine with no NI driver installed.
"""

from __future__ import annotations

import csv
import logging
import math
import statistics
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from hardware.components import SC

logger = logging.getLogger(__name__)

# Calibration, from 2LManualProgram/DAQ/dynOverTime.py.
DEFAULT_CHANNEL = "cDAQ1Mod1/ai0"
DEFAULT_SENSITIVITY_MV_PER_PSI = 10.22
PSI_TO_TORR = 51.71493

# Polling rate for the DPT. 4 kHz is fast enough to resolve a combustion
# pressure rise (millisecond-scale) without the buffer/CPU overhead of the
# 50 kHz rate a bench piezo capture would use.
DEFAULT_SAMPLE_RATE_HZ = 4_000.0

_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "dpt"


class DptUnavailableError(RuntimeError):
    """The DAQ could not be reached (driver missing, device absent, task error)."""


def torr_per_volt(sensitivity_mv_per_psi=DEFAULT_SENSITIVITY_MV_PER_PSI) -> float:
    """Volts -> Torr scale factor. 10.22 mV/psi gives ~5060 Torr/V."""
    return (1000.0 / sensitivity_mv_per_psi) * PSI_TO_TORR


def _lstsq_slope(values) -> float:
    """Least-squares slope of `values` against its own sample index (i.e.
    per-sample, not per-second -- callers multiply by the sample rate)."""
    n = len(values)
    if n < 2:
        return 0.0
    x_mean = (n - 1) / 2.0
    y_mean = sum(values) / n
    num = sum((i - x_mean) * (y - y_mean) for i, y in enumerate(values))
    den = sum((i - x_mean) ** 2 for i in range(n))
    return num / den if den else 0.0


@dataclass
class DptConfig:
    """Everything about how the DPT is wired and sampled.

    channel/sensitivity are hardware facts (config/components.yaml); the sample
    rate and adaptive-stop tuning are procedure values (config/timings.yaml)."""
    channel: str = DEFAULT_CHANNEL
    sensitivity_mv_per_psi: float = DEFAULT_SENSITIVITY_MV_PER_PSI
    sample_rate_hz: float = DEFAULT_SAMPLE_RATE_HZ
    # Maximum capture time -- a safety cap, not the normal stop condition. The
    # adaptive stop (below) is what normally ends a capture, once the pressure
    # rise settles back to flat; this only fires if it never does (stuck
    # sensor, nothing connected, or a manual ignition/trigger with nothing
    # actually happening). Configurable via config/timings.yaml: dpt.
    # max_capture_sec.
    max_capture_sec: float = 3.0
    # How long the DAQ runs before the spark/trigger. Those samples become the
    # baseline every pressure value in the trace is measured against.
    head_start_ms: float = 15.0
    # Slow display path: how many samples to average for a zero() offset.
    zero_samples: int = 100

    # -- adaptive stop: "keep collecting until the pressure rise stops" -----
    # A capture is read in chunks this long. Small enough to make the stop
    # decision responsive, large enough not to spend all its time in Python
    # loop overhead.
    poll_chunk_ms: float = 5.0
    # The rise is considered "started" once |pressure| clears this many
    # multiples of the pre-trigger baseline noise (same 3x-noise idea the
    # ignition phase already uses to call a shot a dud).
    rise_threshold_sigma: float = 3.0
    # Once the rise has started, the slope is measured over a trailing window
    # this long...
    settle_window_ms: float = 20.0
    # ...and is considered "flat" once |slope| drops below this...
    settle_slope_torr_per_s: float = 50.0
    # ...and stays flat for at least this long. That sustained hold is what
    # keeps a momentary lull mid-rise (e.g. a two-stage burn) from ending the
    # capture early.
    settle_hold_ms: float = 50.0

    @property
    def multiplier(self) -> float:
        return torr_per_volt(self.sensitivity_mv_per_psi)

    @property
    def max_samples(self) -> int:
        """Safety-cap sample count. Not the expected capture length -- see
        max_capture_sec."""
        return max(1, int(round(self.sample_rate_hz * self.max_capture_sec)))

    @property
    def pretrigger_samples(self) -> int:
        """Samples expected before the spark/trigger. Clamped to leave a real
        post-trigger window even if someone configures an absurd head start."""
        n = int(round(self.sample_rate_hz * self.head_start_ms / 1000.0))
        return max(1, min(n, self.max_samples // 2))

    @property
    def poll_chunk_samples(self) -> int:
        return max(1, int(round(self.sample_rate_hz * self.poll_chunk_ms / 1000.0)))

    @property
    def settle_window_samples(self) -> int:
        return max(1, int(round(self.sample_rate_hz * self.settle_window_ms / 1000.0)))

    @property
    def settle_hold_samples(self) -> int:
        return max(1, int(round(self.sample_rate_hz * self.settle_hold_ms / 1000.0)))


_COMPONENTS_YAML = Path(__file__).resolve().parent.parent / "config" / "components.yaml"


def load_config(timings=None, components_path=None) -> DptConfig:
    """Assemble a DptConfig from the two config files.

    Wiring (channel, sensitivity) comes from the DPT entry in components.yaml;
    sampling (rate, window, head start) from timings.yaml. Anything missing
    falls back to the dataclass defaults, so a partial config still runs."""
    cfg = DptConfig()

    path = Path(components_path) if components_path else _COMPONENTS_YAML
    try:
        import yaml
        spec = ((yaml.safe_load(path.read_text()) or {})
                .get("components", {}).get("DPT", {})) or {}
        cfg.channel = spec.get("daq_channel", cfg.channel)
        cfg.sensitivity_mv_per_psi = float(
            spec.get("sensitivity_mv_per_psi", cfg.sensitivity_mv_per_psi))
    except Exception as e:
        logger.warning("Could not read DPT wiring from %s (%s); using defaults.",
                       path.name, e)

    timings = timings or {}
    section = timings.get("dpt", {}) or {}
    cfg.sample_rate_hz = float(section.get("sample_rate_hz", cfg.sample_rate_hz))
    cfg.max_capture_sec = float(
        section.get("max_capture_sec", cfg.max_capture_sec))
    cfg.zero_samples = int(section.get("zero_samples", cfg.zero_samples))
    cfg.poll_chunk_ms = float(section.get("poll_chunk_ms", cfg.poll_chunk_ms))
    cfg.rise_threshold_sigma = float(
        section.get("rise_threshold_sigma", cfg.rise_threshold_sigma))
    cfg.settle_window_ms = float(section.get("settle_window_ms", cfg.settle_window_ms))
    cfg.settle_slope_torr_per_s = float(
        section.get("settle_slope_torr_per_s", cfg.settle_slope_torr_per_s))
    cfg.settle_hold_ms = float(section.get("settle_hold_ms", cfg.settle_hold_ms))
    # The head start is owned by the ignition phase's section -- it is a
    # property of the shot, not of the transducer.
    cfg.head_start_ms = float(
        (timings.get("ignition_post_ignition", {}) or {})
        .get("daq_head_start_ms", cfg.head_start_ms))
    return cfg


def _import_nidaqmx():
    try:
        import nidaqmx
        return nidaqmx
    except ImportError as e:
        raise DptUnavailableError(
            "nidaqmx is not installed -- DPT unavailable. "
            "Install the NI-DAQmx driver and `pip install nidaqmx`."
        ) from e


# ---------------------------------------------------------------------------
# Slow path: live display / hw["DPT"].read()
# ---------------------------------------------------------------------------
class DptSensor(SC):
    """SC-shaped live DPT reading, in Torr relative to the last zero().

    read() never raises -- the GUI polls it on a timer and a missing DAQ must
    show a blank reading, not crash the panel. read_or_raise() is for callers
    that structurally need a value and should fail loudly.
    """

    def __init__(self, label="DPT", ctx=None, config=None, simulate=False, **kwargs):
        super().__init__(label, reader=self._read_impl, kind="daq_sensor", **kwargs)
        self._ctx = ctx
        self._config = config or DptConfig()
        self._simulate = simulate
        self._offset_v = 0.0
        self._zeroed = False
        self._lock = threading.Lock()       # nidaqmx tasks are not reentrant
        self._warned = False
        self._sim_phase = 0.0

    # -- plumbing ------------------------------------------------------------
    def bind_context(self, ctx):
        self._ctx = ctx

    @property
    def config(self) -> DptConfig:
        return self._config

    @property
    def is_zeroed(self) -> bool:
        return self._zeroed

    @property
    def offset_v(self) -> float:
        return self._offset_v

    def _log(self, msg):
        if self._ctx is not None:
            self._ctx.log(msg)
        else:
            logger.info(msg)

    # -- reads ---------------------------------------------------------------
    def _read_voltage(self) -> float:
        """One raw sample, in volts. Raises DptUnavailableError on any DAQ problem."""
        if self._simulate:
            # A slowly-wandering millivolt-scale signal: a quiet chamber on a
            # drifting piezo, which is what the real thing looks like at rest.
            self._sim_phase += 0.05
            return 0.002 * math.sin(self._sim_phase)

        nidaqmx = _import_nidaqmx()
        try:
            with nidaqmx.Task() as task:
                task.ai_channels.add_ai_voltage_chan(self._config.channel)
                return float(task.read())
        except DptUnavailableError:
            raise
        except Exception as e:
            raise DptUnavailableError(f"DPT read failed on {self._config.channel}: {e}") from e

    def _read_impl(self):
        """Display path: Torr relative to zero(), or None if the DAQ is absent."""
        try:
            with self._lock:
                volts = self._read_voltage()
        except DptUnavailableError as e:
            if not self._warned:
                self._log(f"DPT unavailable: {e}")
                self._warned = True
            return None
        self._warned = False
        return (volts - self._offset_v) * self._config.multiplier

    def read_or_raise(self) -> float:
        with self._lock:
            volts = self._read_voltage()
        return (volts - self._offset_v) * self._config.multiplier

    def zero(self):
        """Capture the current output as the zero reference.

        Averages several samples rather than taking one, because the piezo's
        rest output is noisy at the millivolt scale a single sample would
        enshrine as the offset. Returns the offset in volts."""
        n = max(1, self._config.zero_samples)
        with self._lock:
            samples = []
            for _ in range(n):
                samples.append(self._read_voltage())
            self._offset_v = statistics.fmean(samples)
            self._zeroed = True
        self._log(f"DPT zeroed: offset {self._offset_v * 1000:.3f} mV "
                  f"(mean of {n} samples).")
        return self._offset_v


# ---------------------------------------------------------------------------
# Fast path: the ignition shot, and the manual "Trigger" capture
# ---------------------------------------------------------------------------
@dataclass
class DptTrace:
    """One captured pressure history, already converted to Torr."""
    sample_rate_hz: float
    pretrigger_samples: int
    baseline_v: float
    voltages: list = field(default_factory=list)
    pressures_torr: list = field(default_factory=list)
    simulated: bool = False
    captured_at: str = ""
    # Why the capture ended: "settled" (the normal case -- the rise flattened
    # out), "max_duration" (safety cap hit, never settled), or "cancelled".
    stop_reason: str = ""

    @property
    def n_samples(self) -> int:
        return len(self.pressures_torr)

    @property
    def duration_sec(self) -> float:
        return self.n_samples / self.sample_rate_hz if self.sample_rate_hz else 0.0

    @property
    def peak_torr(self):
        """Peak pressure RISE above the pre-trigger baseline."""
        post = self.pressures_torr[self.pretrigger_samples:]
        return max(post) if post else None

    @property
    def time_to_peak_ms(self):
        """Milliseconds from the trigger instant to peak. Negative would mean the
        peak landed in the pre-trigger window (i.e. nothing happened after the
        spark), which is worth seeing rather than hiding."""
        post = self.pressures_torr[self.pretrigger_samples:]
        if not post or not self.sample_rate_hz:
            return None
        idx = post.index(max(post))
        return idx / self.sample_rate_hz * 1000.0

    @property
    def baseline_noise_torr(self):
        """Std-dev of the pre-trigger window, in Torr -- the noise floor this
        shot's peak should be judged against."""
        pre = self.pressures_torr[:self.pretrigger_samples]
        return statistics.pstdev(pre) if len(pre) > 1 else None

    def summary(self) -> str:
        peak = self.peak_torr
        ttp = self.time_to_peak_ms
        noise = self.baseline_noise_torr
        parts = [f"{self.n_samples} samples @ {self.sample_rate_hz:.0f} Hz "
                 f"({self.duration_sec * 1000:.0f} ms)"]
        parts.append(f"peak {peak:+.2f} Torr" if peak is not None else "peak n/a")
        if ttp is not None:
            parts.append(f"at t+{ttp:.2f} ms")
        if noise is not None:
            parts.append(f"baseline noise {noise:.3f} Torr rms")
        if self.stop_reason == "max_duration":
            parts.append("[STOPPED: never settled, hit safety cap]")
        elif self.stop_reason == "cancelled":
            parts.append("[CANCELLED]")
        if self.simulated:
            parts.append("[SIMULATED]")
        return ", ".join(parts)

    def save_csv(self, path) -> Path:
        """Write time / voltage / pressure. t=0 is the trigger instant, so the
        pre-trigger baseline samples carry negative times."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        dt = 1.0 / self.sample_rate_hz if self.sample_rate_hz else 0.0
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([f"# captured_at={self.captured_at}",
                        f"sample_rate_hz={self.sample_rate_hz}",
                        f"pretrigger_samples={self.pretrigger_samples}",
                        f"baseline_v={self.baseline_v:.9g}",
                        f"stop_reason={self.stop_reason}",
                        f"simulated={self.simulated}"])
            w.writerow(["time_s", "voltage_v", "pressure_torr"])
            for i, (v, p) in enumerate(zip(self.voltages, self.pressures_torr)):
                w.writerow([f"{(i - self.pretrigger_samples) * dt:.9g}",
                            f"{v:.9g}", f"{p:.6g}"])
        return path


class DptRecorder:
    """Streaming capture of the combustion pressure history, with an adaptive
    stop: it keeps sampling until the pressure rise has flattened out again,
    rather than reading a fixed-length window.

    Usage -- ignition shot (see procedures/master_phases/ignition_post_ignition.py):

        recorder.arm()          # DAQ starts sampling NOW
        ...head start elapses, spark fires...
        trace = recorder.read_capture()     # blocks until the rise settles

    Usage -- manual "Trigger" capture (see gui/sensor_deck.py):

        recorder.arm()
        trace = recorder.read_capture()     # no external event to wait for;
                                             # the pre-trigger baseline is just
                                             # the first head_start_ms of the
                                             # stream, collected at rest

    arm() and read_capture() are split so the DAQ can be running before the
    triggering event -- those pre-event samples become read_capture()'s
    baseline. See DptConfig for the settle-detection tuning
    (settle_window_ms / settle_slope_torr_per_s / settle_hold_ms) and the
    max_capture_sec safety cap.
    """

    def __init__(self, config=None, ctx=None, simulate=False, data_dir=None):
        self._config = config or DptConfig()
        self._ctx = ctx
        self._simulate = simulate
        self._data_dir = Path(data_dir) if data_dir else _DATA_DIR
        self._task = None
        self._armed_at = None
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()

    def bind_context(self, ctx):
        self._ctx = ctx

    @property
    def config(self) -> DptConfig:
        return self._config

    @property
    def is_armed(self) -> bool:
        return self._armed_at is not None

    def _log(self, msg):
        if self._ctx is not None:
            self._ctx.log(msg)
        else:
            logger.info(msg)

    # -- capture -------------------------------------------------------------
    def arm(self):
        """Start the acquisition. Raises DptUnavailableError if the DAQ can't start.

        Callers should treat a failure here as "no trace this shot", NOT as a
        reason to skip the spark -- see the ignition phase."""
        with self._lock:
            if self._armed_at is not None:
                raise RuntimeError("DPT recorder is already armed.")

            cfg = self._config
            self._cancel_event.clear()
            if self._simulate:
                self._armed_at = time.monotonic()
                self._log(f"[SIM] DPT armed: streaming @ {cfg.sample_rate_hz:.0f} Hz, "
                          f"stop when the rise settles (cap {cfg.max_capture_sec:.1f} s).")
                return

            nidaqmx = _import_nidaqmx()
            from nidaqmx.constants import AcquisitionType
            try:
                task = nidaqmx.Task()
                task.ai_channels.add_ai_voltage_chan(cfg.channel)
                # CONTINUOUS, not FINITE: the capture length is decided at read
                # time by the settle condition, not fixed up front. samps_per_chan
                # here only sizes the driver's circular buffer.
                task.timing.cfg_samp_clk_timing(
                    rate=cfg.sample_rate_hz,
                    sample_mode=AcquisitionType.CONTINUOUS,
                    samps_per_chan=cfg.max_samples,
                )
                task.start()
            except Exception as e:
                # Never leak a half-built task -- it would hold the channel and
                # make every later shot fail with "resource reserved".
                try:
                    task.close()
                except Exception:
                    pass
                raise DptUnavailableError(
                    f"Could not arm DPT capture on {cfg.channel}: {e}") from e

            self._task = task
            self._armed_at = time.monotonic()
            self._log(f"DPT armed: streaming @ {cfg.sample_rate_hz:.0f} Hz on "
                      f"{cfg.channel}, stop when the rise settles "
                      f"(cap {cfg.max_capture_sec:.1f} s).")

    def read_capture(self) -> DptTrace:
        """Stream samples until the pressure rise settles (or the safety cap /
        cancel() cuts it off), then return the converted trace.

        Always releases the DAQ task, including on error -- an un-closed task
        keeps the channel reserved and breaks every subsequent trial."""
        with self._lock:
            if self._armed_at is None:
                raise RuntimeError("DPT recorder is not armed; call arm() first.")
            cfg = self._config
            try:
                volts, stop_reason = self._collect_adaptive(cfg)
            except Exception as e:
                raise DptUnavailableError(f"DPT capture read failed: {e}") from e
            finally:
                self._close_locked()

        self._log(f"DPT capture stopped ({stop_reason}): {len(volts)} samples "
                  f"({len(volts) / cfg.sample_rate_hz * 1000:.0f} ms).")
        return self._to_trace(volts, stop_reason)

    def cancel(self):
        """Ask an in-progress read_capture() to stop at the next chunk boundary.

        Safe to call from another thread (e.g. a GUI "Stop" button) while
        read_capture() is blocked collecting samples."""
        self._cancel_event.set()

    def abort(self):
        """Release the task without reading (used when the shot is abandoned)."""
        with self._lock:
            self._close_locked()

    def _close_locked(self):
        if self._task is not None:
            try:
                self._task.close()
            except Exception as e:
                logger.warning("Error closing DPT task: %s", e)
            self._task = None
        self._armed_at = None

    # -- adaptive stop ---------------------------------------------------------
    def _collect_adaptive(self, cfg):
        """Read chunks until the post-rise slope goes flat and stays flat.

        Returns (volts, stop_reason). Runs under self._lock, called only from
        read_capture()."""
        chunk_n = cfg.poll_chunk_samples
        pre_n = cfg.pretrigger_samples
        window_n = cfg.settle_window_samples
        hold_n = cfg.settle_hold_samples

        volts = []
        baseline = None
        rise_threshold = None
        rise_started = False
        flat_run = 0
        stop_reason = "max_duration"

        while len(volts) < cfg.max_samples:
            if self._cancel_event.is_set():
                stop_reason = "cancelled"
                break

            if self._simulate:
                block = self._simulated_chunk(len(volts), chunk_n)
            else:
                timeout = max(5.0, chunk_n / cfg.sample_rate_hz + 5.0)
                raw = self._task.read(number_of_samples_per_channel=chunk_n, timeout=timeout)
                block = [float(v) for v in raw]
            volts.extend(block)

            # Still filling the pre-trigger baseline window -- nothing to judge yet.
            if baseline is None:
                if len(volts) < pre_n:
                    continue
                pre = volts[:pre_n]
                baseline = statistics.fmean(pre)
                noise = statistics.pstdev(pre) if len(pre) > 1 else 0.0
                rise_threshold = max(noise * cfg.rise_threshold_sigma, 1e-9)
                continue

            post_n = len(volts) - pre_n
            if post_n < window_n:
                continue

            window_pressures = [(v - baseline) * cfg.multiplier for v in volts[-window_n:]]

            if not rise_started:
                # Wait for the signal to clear the noise floor before the settle
                # check engages -- otherwise a quiet chamber "settles" instantly.
                if abs(window_pressures[-1]) > rise_threshold:
                    rise_started = True
                continue

            # Least-squares slope over the whole window, not just its two
            # endpoints -- a two-point difference is dominated by sample noise
            # (a single noisy sample at either end swings it wildly), while the
            # regression averages that noise out across all window_n points.
            slope = _lstsq_slope(window_pressures) * cfg.sample_rate_hz
            if abs(slope) < cfg.settle_slope_torr_per_s:
                flat_run += len(block)
                if flat_run >= hold_n:
                    stop_reason = "settled"
                    break
            else:
                flat_run = 0

        return volts, stop_reason

    # -- conversion ----------------------------------------------------------
    def _to_trace(self, volts, stop_reason="") -> DptTrace:
        cfg = self._config
        pre_n = min(cfg.pretrigger_samples, len(volts))
        pre = volts[:pre_n]
        # The pre-trigger mean IS the zero for this shot (see module docstring).
        baseline = statistics.fmean(pre) if pre else 0.0
        pressures = [(v - baseline) * cfg.multiplier for v in volts]
        return DptTrace(
            sample_rate_hz=cfg.sample_rate_hz,
            pretrigger_samples=pre_n,
            baseline_v=baseline,
            voltages=volts,
            pressures_torr=pressures,
            simulated=self._simulate,
            captured_at=datetime.now().isoformat(timespec="seconds"),
            stop_reason=stop_reason,
        )

    def _simulated_chunk(self, start_index, n):
        """n samples of a plausible closed-vessel combustion trace starting at
        global sample start_index, so simulate runs exercise the same
        conversion/summary/save/settle code the real shot does."""
        cfg = self._config
        pre_n = cfg.pretrigger_samples
        peak_v = 300.0 / cfg.multiplier      # ~300 Torr rise
        rise_sec, decay_sec = 0.020, 0.250
        block = []
        for i in range(start_index, start_index + n):
            t = (i - pre_n) / cfg.sample_rate_hz
            if t <= 0:
                signal = 0.0
            else:
                # fast rise, slow decay -- the usual shape of a closed-vessel burn
                signal = peak_v * (1.0 - math.exp(-t / rise_sec)) * math.exp(-t / decay_sec)
            noise = 0.0002 * math.sin(i * 0.7)
            block.append(0.05 + signal + noise)   # 50 mV arbitrary resting offset
        return block

    # -- persistence ---------------------------------------------------------
    def save_trace(self, trace: DptTrace, *, tag="shot") -> Path:
        """Write the trace to data/dpt/<tag>_<timestamp>.csv and return the path."""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        path = self._data_dir / f"{tag}_{stamp}.csv"
        return trace.save_csv(path)
