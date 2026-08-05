"""Check the DPT integration (hardware/dpt.py) without a DAQ attached.

Runs entirely in simulate mode plus a deliberate "no nidaqmx" path, so it works
on any machine. What it pins down:

  - the volts->Torr calibration matches 2LManualProgram/DAQ/dynOverTime.py
  - a capture is zeroed against its PRE-TRIGGER window, so an arbitrary resting
    offset on the piezo does not leak into the reported peak
  - peak / time-to-peak are measured from the trigger instant, not the buffer
  - arm()/read_capture() always release the DAQ task, including on failure --
    a leaked task would reserve the channel and break every later trial
  - a missing NI driver degrades to read()->None rather than raising

Run:  python -m tests_manual.check_dpt
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from hardware import dpt as dpt_mod                                  # noqa: E402
from hardware.dpt import (                                           # noqa: E402
    DptConfig,
    DptRecorder,
    DptSensor,
    DptUnavailableError,
    torr_per_volt,
)


def _fail(msg):
    raise AssertionError(msg)


def _approx(got, want, tol, what):
    if abs(got - want) > tol:
        _fail(f"{what}: expected {want}, got {got}")


def main():
    # -- calibration ---------------------------------------------------------
    # dynOverTime.py: multiplier = (1000/10.22) * 51.71493
    expected = (1000.0 / 10.22) * 51.71493
    _approx(torr_per_volt(10.22), expected, 1e-9, "torr_per_volt(10.22)")
    print(f"OK  calibration matches the manual program: {expected:.2f} Torr/V")

    # -- config arithmetic ---------------------------------------------------
    # max_capture_sec of 1.5s gives the simulated burn's ~0.25s decay tau
    # (settles around t~0.8s, see below) plenty of room to settle before the
    # safety cap -- that margin matters for the "stop_reason == settled" check
    # further down.
    cfg = DptConfig(sample_rate_hz=10_000, max_capture_sec=1.5, head_start_ms=15)
    if cfg.max_samples != 15000:
        _fail(f"max_samples should be 15000, got {cfg.max_samples}")
    if cfg.pretrigger_samples != 150:
        _fail(f"pretrigger_samples should be 150, got {cfg.pretrigger_samples}")
    # An absurd head start must not eat the whole window.
    silly = DptConfig(sample_rate_hz=10_000, max_capture_sec=1.5, head_start_ms=99_999)
    if silly.pretrigger_samples > silly.max_samples // 2:
        _fail("an over-long head start should be clamped to half the window")
    print(f"OK  window arithmetic: {cfg.max_samples} max samples, "
          f"{cfg.pretrigger_samples} pre-trigger, clamp holds")

    # -- capture is baselined against the pre-trigger window ------------------
    rec = DptRecorder(config=cfg, simulate=True)
    rec.arm()
    if not rec.is_armed:
        _fail("recorder should report armed after arm()")
    trace = rec.read_capture()
    if rec.is_armed:
        _fail("read_capture() must disarm/release the task")

    if trace.stop_reason != "settled":
        _fail(f"a simulated burn should settle on its own, got stop_reason={trace.stop_reason!r}")
    if trace.n_samples >= cfg.max_samples:
        _fail(f"an adaptive capture should stop well before the {cfg.max_samples}-sample "
              f"safety cap, got {trace.n_samples}")
    # The simulated signal sits on a 50 mV resting offset; the baseline must
    # absorb it, leaving the pre-trigger pressures at ~0 Torr.
    pre = trace.pressures_torr[:trace.pretrigger_samples]
    if max(abs(p) for p in pre) > 5.0:
        _fail(f"pre-trigger window should sit near 0 Torr, got up to "
              f"{max(abs(p) for p in pre):.2f} Torr -- baseline not subtracted")
    _approx(trace.baseline_v, 0.05, 0.01, "baseline should recover the 50 mV offset")

    peak = trace.peak_torr
    if peak is None or peak < 100:
        _fail(f"simulated burn should show a clear peak, got {peak}")
    ttp = trace.time_to_peak_ms
    if ttp is None or ttp <= 0:
        _fail(f"time-to-peak should be positive (after the trigger), got {ttp}")
    print(f"OK  capture: {trace.summary()}")

    # -- an arbitrary resting offset must not shift the peak ------------------
    # Same signal, different DC level: the reported peak must be unchanged.
    class _OffsetRecorder(DptRecorder):
        def _simulated_chunk(self, start_index, n):
            return [v + 1.234 for v in super()._simulated_chunk(start_index, n)]

    rec2 = _OffsetRecorder(config=cfg, simulate=True)
    rec2.arm()
    trace2 = rec2.read_capture()
    _approx(trace2.peak_torr, peak, 1e-6,
            "peak must be independent of the piezo's resting DC offset")
    print(f"OK  peak is offset-independent: {trace2.peak_torr:.2f} Torr "
          f"with a +1.234 V shift")

    # -- CSV round-trip ------------------------------------------------------
    out = Path(tempfile.mkdtemp()) / "shot.csv"
    trace.save_csv(out)
    lines = out.read_text().splitlines()
    if len(lines) != trace.n_samples + 2:      # metadata row + header + samples
        _fail(f"CSV should have {trace.n_samples + 2} lines, got {len(lines)}")
    if not lines[1].startswith("time_s,voltage_v,pressure_torr"):
        _fail(f"unexpected CSV header: {lines[1]}")
    # First sample is pre-trigger, so its time must be negative.
    first_t = float(lines[2].split(",")[0])
    if first_t >= 0:
        _fail(f"first sample should predate the trigger (t<0), got {first_t}")
    print(f"OK  CSV: {len(lines)} lines, t0 at the trigger (first sample {first_t:.5f} s)")

    # -- a signal that never settles hits the safety cap, not an infinite loop --
    class _NeverSettlesRecorder(DptRecorder):
        def _simulated_chunk(self, start_index, n):
            # A steady ramp: always rising, so the slope never goes flat.
            return [0.05 + 0.01 * i for i in range(start_index, start_index + n)]

    cap_cfg = DptConfig(sample_rate_hz=10_000, max_capture_sec=0.05, head_start_ms=5)
    rec4 = _NeverSettlesRecorder(config=cap_cfg, simulate=True)
    rec4.arm()
    trace4 = rec4.read_capture()
    if trace4.stop_reason != "max_duration":
        _fail(f"a never-settling signal should hit the safety cap, "
              f"got stop_reason={trace4.stop_reason!r}")
    if trace4.n_samples != cap_cfg.max_samples:
        _fail(f"safety-cap stop should collect exactly max_samples "
              f"({cap_cfg.max_samples}), got {trace4.n_samples}")
    print(f"OK  never-settling signal stops at the {cap_cfg.max_capture_sec}s safety cap "
          f"({trace4.n_samples} samples)")

    # -- cancel() interrupts a capture early ---------------------------------
    rec5 = DptRecorder(config=cfg, simulate=True)
    rec5.arm()
    rec5.cancel()
    trace5 = rec5.read_capture()
    if trace5.stop_reason != "cancelled":
        _fail(f"cancel() before any reads should stop with 'cancelled', "
              f"got {trace5.stop_reason!r}")
    print("OK  cancel() interrupts a capture early")

    # -- double-arm is refused ----------------------------------------------
    rec3 = DptRecorder(config=cfg, simulate=True)
    rec3.arm()
    try:
        rec3.arm()
    except RuntimeError:
        pass
    else:
        _fail("arming an already-armed recorder should raise")
    rec3.abort()
    if rec3.is_armed:
        _fail("abort() should release the recorder")
    print("OK  double-arm refused, abort() releases")

    # -- reading unarmed is refused -----------------------------------------
    try:
        DptRecorder(config=cfg, simulate=True).read_capture()
    except RuntimeError:
        pass
    else:
        _fail("read_capture() on an unarmed recorder should raise")
    print("OK  read_capture() on an unarmed recorder refused")

    # -- no NI driver: degrade, don't crash ----------------------------------
    sensor = DptSensor(config=cfg, simulate=False)
    original = dpt_mod._import_nidaqmx
    dpt_mod._import_nidaqmx = lambda: (_ for _ in ()).throw(
        DptUnavailableError("simulated missing driver"))
    try:
        if sensor.read() is not None:
            _fail("read() should return None when the DAQ is unavailable")
        try:
            sensor.read_or_raise()
        except DptUnavailableError:
            pass
        else:
            _fail("read_or_raise() should raise when the DAQ is unavailable")
        try:
            DptRecorder(config=cfg, simulate=False).arm()
        except DptUnavailableError:
            pass
        else:
            _fail("arm() should raise DptUnavailableError with no driver")
    finally:
        dpt_mod._import_nidaqmx = original
    print("OK  missing NI driver: read()->None, read_or_raise()/arm() raise")

    # -- simulated live read + zero -----------------------------------------
    sim = DptSensor(config=cfg, simulate=True)
    if sim.is_zeroed:
        _fail("a fresh sensor should not claim to be zeroed")
    sim.zero()
    if not sim.is_zeroed:
        _fail("zero() should mark the sensor zeroed")
    if sim.read() is None:
        _fail("simulate-mode read() should return a value")
    print("OK  live read + zero work in simulate mode")

    print("\nOK -- DPT integration verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
