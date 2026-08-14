"""Check Hardware.close_many(): the fix for "I hit Abort and it took 30+
seconds to get manual control back".

Every "close everything this run touched" cleanup in the app (FillTestRunner,
FillTestJobRunner, PulseCharacterizationJobRunner, MixingVolumeRunner, the
Terminal's "All Off") used to close valves in a plain sequential loop. Motor-
ball valves each block for a REAL travel-time wait while they physically
open/close (config/timings.yaml's motor_valve_open_sec/motor_valve_close_sec);
closing three or four of them one at a time stacked that wait 3-4x deep before
the aborting step's cleanup could return -- and the manual panel doesn't
unlock until it does. close_many() closes them CONCURRENTLY instead, so the
wall-clock cost is one travel time, not the sum.

Run:  python -m tests_manual.check_close_many
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from hardware.registry import Hardware                                # noqa: E402
from hardware.relay_link import SimulatedRelayBackend                 # noqa: E402

# Short but real (not skip_waits-short-circuited) travel time, so the test
# proves concurrency without taking the real rig's 15s per valve.
_TRAVEL_SEC = 0.3
_TIMINGS = {"global": {"motor_valve_open_sec": _TRAVEL_SEC,
                       "motor_valve_close_sec": _TRAVEL_SEC}}


def main():
    # -- concurrent close is ~one travel time, not the sum ---------------------
    hw = Hardware(SimulatedRelayBackend(), timings=_TIMINGS)
    labels = ("V6", "GIV", "SPTV")   # all motor_ball in config/components.yaml
    for label in labels:
        hw[label].elevate()
        assert hw[label].is_elevated, f"{label} did not open"

    t0 = time.monotonic()
    hw.close_many(labels)
    elapsed = time.monotonic() - t0

    for label in labels:
        assert not hw[label].is_elevated, f"{label} did not close"
    sequential_would_take = _TRAVEL_SEC * len(labels)
    assert elapsed < sequential_would_take * 0.6, (
        f"close_many({labels}) took {elapsed:.2f}s -- that's close to the "
        f"{sequential_would_take:.2f}s sequential closing would take, so this "
        "looks like it ran one at a time, not concurrently")
    print(f"OK  close_many() closed {len(labels)} motor-ball valves "
          f"({_TRAVEL_SEC:g}s travel each) in {elapsed:.2f}s, not the "
          f"~{sequential_would_take:.2f}s sequential closing would take")

    # -- one failing component does not stop, or slow, the others -------------
    hw2 = Hardware(SimulatedRelayBackend(), timings=_TIMINGS)
    for label in labels:
        hw2[label].elevate()

    def _boom():
        raise RuntimeError("simulated actuation failure")
    hw2["SPTV"].default = _boom   # instance-level override, this hw only

    logged = []
    t0 = time.monotonic()
    hw2.close_many(labels, log_fn=logged.append)
    elapsed2 = time.monotonic() - t0

    assert not hw2["V6"].is_elevated and not hw2["GIV"].is_elevated, \
        "a failing component must not stop the others from closing"
    assert any("SPTV" in m and "FAILED" in m for m in logged), \
        f"a failing component's error must still be reported, got {logged}"
    assert elapsed2 < sequential_would_take * 0.6, \
        f"a failing component must not block the others either: took {elapsed2:.2f}s"
    print("OK  close_many() isolates one component's failure -- the others "
          "still close concurrently and the failure is still logged")

    print("\nOK -- Hardware.close_many() closes concurrently and isolates failures.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
