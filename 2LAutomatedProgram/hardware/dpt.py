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

  - DptRecorder (the ignition shot) derives its baseline from the PRE-TRIGGER
    SAMPLES of the capture itself. This is the whole reason ProcedureV3 starts
    the DAQ with a head start before the spark: those pre-spark milliseconds are
    the only baseline that is truly contemporaneous with the event. It needs no
    separate zero() and cannot go stale.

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

_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "dpt"


class DptUnavailableError(RuntimeError):
    """The DAQ could not be reached (driver missing, device absent, task error)."""


def torr_per_volt(sensitivity_mv_per_psi=DEFAULT_SENSITIVITY_MV_PER_PSI) -> float:
    """Volts -> Torr scale factor. 10.22 mV/psi gives ~5060 Torr/V."""
    return (1000.0 / sensitivity_mv_per_psi) * PSI_TO_TORR


@dataclass
class DptConfig:
    """Everything about how the DPT is wired and sampled.

    channel/sensitivity are hardware facts (config/components.yaml); the sample
    rate and window are procedure tuning values (config/timings.yaml)."""
    channel: str = DEFAULT_CHANNEL
    sensitivity_mv_per_psi: float = DEFAULT_SENSITIVITY_MV_PER_PSI
    sample_rate_hz: float = 50_000.0
    capture_duration_sec: float = 1.0
    # How long the DAQ runs before the spark. Those samples become the baseline.
    head_start_ms: float = 15.0
    # Slow display path: how many samples to average for a zero() offset.
    zero_samples: int = 100

    @property
    def multiplier(self) -> float:
        return torr_per_volt(self.sensitivity_mv_per_psi)

    @property
    def total_samples(self) -> int:
        return max(1, int(round(self.sample_rate_hz * self.capture_duration_sec)))

    @property
    def pretrigger_samples(self) -> int:
        """Samples expected before the spark. Clamped to leave a real post-
        trigger window even if someone configures an absurd head start."""
        n = int(round(self.sample_rate_hz * self.head_start_ms / 1000.0))
        return max(1, min(n, self.total_samples // 2))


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
    cfg.capture_duration_sec = float(
        section.get("capture_duration_sec", cfg.capture_duration_sec))
    cfg.zero_samples = int(section.get("zero_samples", cfg.zero_samples))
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
# Fast path: the ignition shot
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
                        f"simulated={self.simulated}"])
            w.writerow(["time_s", "voltage_v", "pressure_torr"])
            for i, (v, p) in enumerate(zip(self.voltages, self.pressures_torr)):
                w.writerow([f"{(i - self.pretrigger_samples) * dt:.9g}",
                            f"{v:.9g}", f"{p:.6g}"])
        return path


class DptRecorder:
    """Buffered high-rate capture of the combustion pressure history.

    Usage (see procedures/master_phases/ignition_post_ignition.py):

        recorder.arm()          # DAQ starts sampling NOW
        ...head start elapses, spark fires...
        trace = recorder.read_capture()

    arm() and read_capture() are split precisely so the DAQ can be running
    before the spark. The task samples a fixed finite window; read_capture()
    blocks until it is full, then converts to Torr against the pre-trigger mean.
    """

    def __init__(self, config=None, ctx=None, simulate=False, data_dir=None):
        self._config = config or DptConfig()
        self._ctx = ctx
        self._simulate = simulate
        self._data_dir = Path(data_dir) if data_dir else _DATA_DIR
        self._task = None
        self._armed_at = None
        self._lock = threading.Lock()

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
            if self._simulate:
                self._armed_at = time.monotonic()
                self._log(f"[SIM] DPT armed: {cfg.total_samples} samples @ "
                          f"{cfg.sample_rate_hz:.0f} Hz.")
                return

            nidaqmx = _import_nidaqmx()
            from nidaqmx.constants import AcquisitionType
            try:
                task = nidaqmx.Task()
                task.ai_channels.add_ai_voltage_chan(cfg.channel)
                task.timing.cfg_samp_clk_timing(
                    rate=cfg.sample_rate_hz,
                    sample_mode=AcquisitionType.FINITE,
                    samps_per_chan=cfg.total_samples,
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
            self._log(f"DPT armed: {cfg.total_samples} samples @ "
                      f"{cfg.sample_rate_hz:.0f} Hz on {cfg.channel}.")

    def read_capture(self) -> DptTrace:
        """Block until the window is full, then return the converted trace.

        Always releases the DAQ task, including on error -- an un-closed task
        keeps the channel reserved and breaks every subsequent trial."""
        with self._lock:
            if self._armed_at is None:
                raise RuntimeError("DPT recorder is not armed; call arm() first.")
            cfg = self._config
            try:
                if self._simulate:
                    volts = self._simulated_volts()
                else:
                    # Allow the full window plus headroom before giving up.
                    timeout = cfg.capture_duration_sec + 5.0
                    raw = self._task.read(
                        number_of_samples_per_channel=cfg.total_samples,
                        timeout=timeout)
                    volts = [float(v) for v in raw]
            except Exception as e:
                raise DptUnavailableError(f"DPT capture read failed: {e}") from e
            finally:
                self._close_locked()

        return self._to_trace(volts)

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

    # -- conversion ----------------------------------------------------------
    def _to_trace(self, volts) -> DptTrace:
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
        )

    def _simulated_volts(self):
        """A plausible closed-vessel combustion trace, so simulate runs exercise
        the same conversion/summary/save code the real shot does."""
        cfg = self._config
        pre_n = cfg.pretrigger_samples
        n = cfg.total_samples
        peak_v = 300.0 / cfg.multiplier      # ~300 Torr rise
        rise_sec, decay_sec = 0.020, 0.250
        volts = []
        for i in range(n):
            t = (i - pre_n) / cfg.sample_rate_hz
            if t <= 0:
                signal = 0.0
            else:
                # fast rise, slow decay -- the usual shape of a closed-vessel burn
                signal = peak_v * (1.0 - math.exp(-t / rise_sec)) * math.exp(-t / decay_sec)
            noise = 0.0002 * math.sin(i * 0.7)
            volts.append(0.05 + signal + noise)   # 50 mV arbitrary resting offset
        return volts

    # -- persistence ---------------------------------------------------------
    def save_trace(self, trace: DptTrace, *, tag="shot") -> Path:
        """Write the trace to data/dpt/<tag>_<timestamp>.csv and return the path."""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        path = self._data_dir / f"{tag}_{stamp}.csv"
        return trace.save_csv(path)
