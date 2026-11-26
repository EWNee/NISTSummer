"""Check that the Fill Test and Mixing Volume tabs' work runs as QUEUED JOBS.

Both used to own a thread and take hw.actuation_lock themselves, which meant
each had to refuse whenever the other (or automation) held the hardware. They
are now Jobs on ProcedureEngine's queue. This file checks the things that
change means:

  * the jobs BUILD correctly (unique step names -- the Job Queue panel keys its
    live rows by name -- and real appendix steps with real ETAs)
  * they RUN to completion through a real ProcedureEngine and produce the same
    measurements the old runners did
  * hardware ends closed on every NORMAL stop path (complete, error, ceiling
    breach), even though the "close valves" step is skipped when a job stops
    early -- but NOT on an operator abort, which deliberately touches nothing
    (see core/fill_test_runner.py's ABORT MEANS STOP) so the operator gets
    manual control back instantly instead of after automation closes
    several real motor-ball valves first
  * queuing two of them runs them one after the other instead of refusing
  * run artifacts (chart parameters) are written

No Qt: everything here is the engine + the job modules. What is NOT covered
here is the GUI wiring itself -- that the panels queue these jobs, forward
samples to their charts and save run artifacts. There is no headless GUI suite
in this repo to add that to; it was verified by driving MainWindow offscreen
(QT_QPA_PLATFORM=offscreen) while building this, and it stays a manual check.

Run:  python -m tests_manual.check_queued_tests
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core import run_artifacts                                       # noqa: E402
from core.fill_control import build_controller                       # noqa: E402
from core.fill_plant_sim import SimulatedFillPlant                   # noqa: E402
from core.fill_test_runner import FillTestConfig                     # noqa: E402
from core.mixing_volume_runner import MixingVolumeConfig             # noqa: E402
from procedures.engine import ProcedureEngine                        # noqa: E402
from procedures.fill_test_job import (                               # noqa: E402
    FillTestJobRunner,
    build_fill_test_job,
)
from procedures.mixing_volume_job import (                           # noqa: E402
    MixingVolumeRecorder,
    build_mixing_volume_job,
)
from tests_manual.check_mixing_volume import build_rig               # noqa: E402

_TIMINGS = yaml.safe_load(open(_ROOT / "config" / "timings.yaml"))
_ALL_VALVES = ("MFGV", "GIV", "SPTV", "HFGV", "MPIV", "MVV",
               "MP31", "MP32", "VRV", "MP", "VP", "V6")


def _assert_all_closed(hw, context):
    for label in _ALL_VALVES:
        assert not hw[label].is_elevated, f"{context}: {label} left open"


def _drain(engine, timeout=180):
    """Wait for the queue to empty. Returns False on timeout rather than
    hanging the suite."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not engine.is_running and not engine.queued_jobs():
            return True
        time.sleep(0.02)
    return False


def _gate_errors(engine):
    """Engine errors that mean the JOB is wrong, as opposed to advice about the
    run. The dose path legitimately reports things like "no saved scheme, using
    the bang_bang fallback" and "settled outside tolerance" through on_error --
    those are findings about the fill, not failures of the queueing. A
    default-state complaint IS a failure here: it means a step left the rig in
    a state the next step's gate rejected, which is exactly what the
    skip-flags on these jobs exist to get right."""
    return [m for m in engine.errors if "Default-state check failed" in m]


def _engine(hw, **kw):
    e = ProcedureEngine(hw, _TIMINGS, skip_waits=True, **kw)
    e.errors = []
    e.started_steps = []
    e.on_error.append(e.errors.append)
    e.on_step_started.append(lambda j, s: e.started_steps.append((j, s)))
    return e


def main():
    tmpdir = tempfile.TemporaryDirectory()
    tmp = Path(tmpdir.name)

    # -- the mixing-volume job builds as a real, inspectable sequence --------
    hw, _ = build_rig(line_ratio=0.25)
    cfg = MixingVolumeConfig(supply_valve="V6", target_pressure_torr=100.0,
                             mix_duration_sec=5.0, cycles=2,
                             target_pressures_torr=[100.0, 150.0])
    rec = MixingVolumeRecorder(cfg, csv_path=tmp / "m.csv",
                               store_path=tmp / "m.json", persist=True)
    job = build_mixing_volume_job(cfg, rec)
    names = [s.name for s in job.steps]
    assert len(names) == len(set(names)), \
        "step names must be unique -- the Job Queue panel keys live rows by name"
    letters = [s.ref for s in job.steps if s.kind == "appendix"]
    # 4 cycles: D+G+E each, plus H on the first cycle only
    assert letters.count("D") == 4 and letters.count("G") == 4 \
        and letters.count("E") == 4, f"unexpected appendix mix: {letters}"
    assert letters.count("H") == 1, \
        f"the manifold purge is first-cycle-only, got {letters.count('H')}"
    assert job.estimate_sec(_TIMINGS) > 0, \
        "an expanded job must carry a real ETA for the queue"
    assert job.timing_overrides == {"run_mixing_line.mix_duration_sec": 5.0}
    print(f"OK  mixing-volume job expands into {len(job.steps)} uniquely-named "
          f"steps ({len(letters)} appendices, ETA "
          f"{job.estimate_sec(_TIMINGS):.0f}s) with H on cycle 1 only")

    # -- ...and running it through a REAL engine reproduces the measurement --
    engine = _engine(hw)
    engine.start()
    engine.enqueue_job(job)
    assert _drain(engine), "mixing-volume job did not finish"
    engine.shutdown()
    assert not _gate_errors(engine),         f"default-state gate misfired: {_gate_errors(engine)}"
    result = rec.result
    assert result.stopped_reason == "complete", result.stopped_reason
    assert len(result.cycles) == 4, f"expected 4 cycles, got {len(result.cycles)}"
    for c in result.cycles:
        assert abs(c.volume_ratio - 0.25) < 1e-9, \
            f"cycle {c.index} measured {c.volume_ratio}, expected 0.25"
    assert [c.target_torr for c in result.cycles] == [100.0, 100.0, 150.0, 150.0]
    stored = json.loads((tmp / "m.json").read_text(encoding="utf-8"))
    assert abs(stored["volume_ratio"] - 0.25) < 1e-9
    _assert_all_closed(hw, "mixing-volume job")
    print("OK  the mixing-volume job runs through ProcedureEngine and measures "
          "0.2500 at both swept pressures, leaving every valve closed")

    # -- the fill test runs as a job, and its dosing streams samples ----------
    hw2, _ = build_rig(line_ratio=0.25)
    fcfg = FillTestConfig(supply_valve="V6", target_pressure_torr=100.0,
                          period_sec=1.0, tolerance_torr=0.5, settle_periods=3,
                          manifold_fill_wait_sec=0.0, timeout_sec=120.0)
    ctrl = build_controller("adaptive_pulse", settle_sec=1.0, max_open_sec=1.0)
    plant = SimulatedFillPlant(fill_gain_torr_per_sec=8.0, lag_tau_sec=1.5,
                               noise_std_torr=0.0, seed=1)
    samples = []
    jr = FillTestJobRunner(fcfg, ctrl, plant=plant, sample_fn=samples.append)
    fjob = build_fill_test_job(fcfg, ctrl, jr)
    fnames = [s.name for s in fjob.steps]
    assert len(fnames) == len(set(fnames))
    # Steps 1-3 legitimately hold valves open across step boundaries; only the
    # final verify step may enforce default state (see procedures/fill_test_job).
    assert [s.skip_default_state_check_on_failure for s in fjob.steps] == \
        [True, True, True, False], \
        "only the trailing verify step should enforce the default-state gate"
    engine2 = _engine(hw2)
    engine2.start()
    engine2.enqueue_job(fjob)
    assert _drain(engine2), "fill-test job did not finish"
    engine2.shutdown()
    assert not _gate_errors(engine2),         f"default-state gate misfired: {_gate_errors(engine2)}"
    assert jr.result is not None, "the dosing step produced no result"
    assert jr.result.final_pressure_torr > 90, \
        f"fill should have reached the target, got {jr.result.final_pressure_torr}"
    assert samples, "no samples streamed -- the tab's chart would stay empty"
    _assert_all_closed(hw2, "fill-test job")
    print(f"OK  the fill test runs as a 4-step job, streams {len(samples)} live "
          f"samples to the panel, reaches "
          f"{jr.result.final_pressure_torr:.1f} Torr and closes every valve")

    # -- ABORT: nothing gets touched -- the operator gets hardware back NOW --
    # ABORT MEANS STOP (core/fill_test_runner.py's module docstring): closing
    # SPTV/the supply valve/GIV would cost real motor-ball travel time, so an
    # abort deliberately does NOT clean up -- every valve is left exactly as
    # it was commanded, and the exception propagates immediately.
    hw3, _ = build_rig(line_ratio=0.25)
    jr3 = FillTestJobRunner(fcfg, build_controller("bang_bang"), plant=None)
    fjob3 = build_fill_test_job(fcfg, build_controller("bang_bang"), jr3)
    engine3 = _engine(hw3)
    engine3.start()
    # Abort as soon as the dosing step begins -- mid-sequence, with SPTV, the
    # supply valve and GIV all deliberately open (by prepare()).
    def _abort_on_dose(job_name, step_name):
        if "dose" in step_name:
            engine3.abort_current_subprocess()
    engine3.on_step_started.append(_abort_on_dose)
    engine3.enqueue_job(fjob3)
    assert _drain(engine3, timeout=90), "aborted fill-test job did not settle"
    engine3.shutdown()
    for label in ("SPTV", "V6", "GIV"):
        assert hw3[label].is_elevated, \
            (f"abort must not touch {label} -- prepare() left it open and "
             "nothing should close it on an abort")
    assert not hw3["MFGV"].is_elevated, \
        "the dose step aborted before ever opening MFGV, so it must still be closed"
    print("OK  aborting mid-dose leaves every valve exactly as it was -- no "
          "cleanup, no wait, manual control back immediately")

    # -- ABORT with more jobs queued: they stay queued, but must NOT auto-run -
    # This is the whole safety property "Abort Sub-process" exists for: the
    # operator gets manual control back for good, not until they explicitly
    # say to continue -- but whatever else was already queued is real,
    # deliberately-lined-up work, so abort must not silently discard it
    # either. Before the fix, abort_current_subprocess() only stopped the
    # CURRENT job -- the worker loop's own scheduling would pick up the next
    # queued job on its very next pass, and the manual panel would re-lock
    # almost immediately.
    # A plant, not plant=None: the synthetic rig's raw SPT starts at atmospheric
    # (760 Torr, above the 450 Torr ceiling) until something evacuates it, which
    # nothing in this test does -- job B (the one that must survive to actually
    # dose, once resumed) needs the same well-behaved simulated dynamics the
    # other passing fill-test-job checks above already use.
    hw5, _ = build_rig(line_ratio=0.25)
    plant5a = SimulatedFillPlant(fill_gain_torr_per_sec=8.0, lag_tau_sec=1.5,
                                 noise_std_torr=0.0, seed=3)
    jr5a = FillTestJobRunner(fcfg, build_controller("bang_bang"), plant=plant5a)
    fjob5a = build_fill_test_job(fcfg, build_controller("bang_bang"), jr5a,
                                 name="abort-me-first")
    plant5b = SimulatedFillPlant(fill_gain_torr_per_sec=8.0, lag_tau_sec=1.5,
                                 noise_std_torr=0.0, seed=4)
    jr5b = FillTestJobRunner(fcfg, build_controller("bang_bang"), plant=plant5b)
    fjob5b = build_fill_test_job(fcfg, build_controller("bang_bang"), jr5b,
                                 name="stays-queued")
    engine5 = _engine(hw5)
    engine5.start()

    def _abort_on_dose5(job_name, step_name):
        if job_name == "abort-me-first" and "dose" in step_name:
            engine5.abort_current_subprocess()
    engine5.on_step_started.append(_abort_on_dose5)
    engine5.enqueue_job(fjob5a)
    engine5.enqueue_job(fjob5b)

    # Wait for the abort to land: the engine goes idle AND the queue reports
    # halted. Do NOT wait via _drain -- draining means the queue emptied out
    # on its own, which is exactly the behaviour under test and must NOT
    # happen here.
    deadline = time.time() + 90
    while time.time() < deadline:
        if not engine5.is_running and engine5.queue_halted:
            break
        time.sleep(0.02)
    else:
        raise AssertionError("abort never halted the queue")
    # Give the worker loop a few more ticks to prove it isn't about to sneak
    # the next job in -- not just caught mid-transition.
    time.sleep(0.3)
    assert not engine5.is_running, "the queue kept running after an abort"
    assert jr5b.result is None, \
        "the second job must not run while the queue is halted"
    assert [j.name for j in engine5.queued_jobs()] == ["stays-queued"], \
        "abort must wipe ONLY the job that aborted -- everything else queued " \
        "behind it must stay queued, not be discarded"
    # Same ABORT MEANS STOP invariant as the solo-abort check above: job A's
    # prepare() opened SPTV/V6/GIV, and the abort must not have touched them.
    for label in ("SPTV", "V6", "GIV"):
        assert hw5[label].is_elevated, \
            f"abort must not touch {label} -- it must stay exactly as prepare() left it"
    assert not hw5["MFGV"].is_elevated, \
        "the aborted job never opened MFGV, so it must still be closed"
    print("OK  aborting mid-job halts the queue without discarding what's "
          "still queued behind it, and without touching any hardware")

    # Resume: the job that was waiting must now run -- and THIS is a normal
    # completion, so it closes up after itself as usual.
    engine5.resume_queue()
    assert _drain(engine5, timeout=90), "queue did not resume after resume_queue()"
    engine5.shutdown()
    assert jr5b.result is not None, "resume_queue() should let the waiting job run"
    assert not engine5.queue_halted, "resume_queue() should clear the halt"
    _assert_all_closed(hw5, "resumed queue")
    print("OK  resume_queue() lets a queue halted by an abort continue on "
          "the operator's own say-so, and the resumed job closes up normally")

    # -- two queued jobs run one after the other, not refused -----------------
    # This is the whole point of the change: the old panels refused to start
    # while the hardware was in use, so these two could never be lined up.
    hw4, _ = build_rig(line_ratio=0.25)
    cfg4 = MixingVolumeConfig(supply_valve="V6", target_pressure_torr=50.0,
                              mix_duration_sec=2.0, cycles=1)
    rec4 = MixingVolumeRecorder(cfg4, csv_path=tmp / "m4.csv",
                                store_path=tmp / "m4.json", persist=False)
    jr4 = FillTestJobRunner(
        fcfg, build_controller("bang_bang"),
        plant=SimulatedFillPlant(fill_gain_torr_per_sec=8.0, lag_tau_sec=1.5,
                                 noise_std_torr=0.0, seed=2))
    engine4 = _engine(hw4)
    engine4.start()
    engine4.enqueue_job(build_mixing_volume_job(cfg4, rec4))
    engine4.enqueue_job(build_fill_test_job(fcfg, build_controller("bang_bang"), jr4))
    assert len(engine4.queued_jobs()) == 2, "both jobs should sit in the queue"
    assert _drain(engine4), "queued jobs did not both finish"
    engine4.shutdown()
    assert len(rec4.result.cycles) == 1, "the measurement job did not run"
    assert jr4.result is not None, "the fill-test job did not run"
    ran = [s for _, s in engine4.started_steps]
    assert ran.index("Fill test: close valves") > \
        ran.index("Store factor + append CSV"), \
        "the second job must run AFTER the first, not interleaved"
    _assert_all_closed(hw4, "two queued jobs")
    print(f"OK  a measurement and a fill test queue together and run in order "
          f"({len(ran)} steps total) instead of refusing each other")

    # -- run artifacts: the chart's parameters are saved -----------------------
    art_dir = tmp / "artifacts"
    params = {"test": "fill_test", "scheme": "adaptive_pulse",
              "scheme_params": {"approach_fraction": 0.5},
              "target_pressure_torr": 100.0}
    out = run_artifacts.save_run(art_dir, "adaptive_pulse", params)
    assert out["error"] is None and out["json"].exists()
    saved = json.loads(out["json"].read_text(encoding="utf-8"))
    assert saved["scheme"] == "adaptive_pulse"
    assert saved["scheme_params"] == {"approach_fraction": 0.5}
    assert "saved_at" in saved, "a saved run must record WHEN it was saved"
    # An unwritable directory must not raise -- the test really happened, and
    # losing the record of it is not a reason to report it as failed. The
    # unwritable path is a directory UNDER AN EXISTING FILE, which fails on
    # both Windows and POSIX (an absolute bogus path is merrily creatable on
    # Windows, so it would not exercise anything).
    blocker = tmp / "not-a-directory"
    blocker.write_text("", encoding="utf-8")
    bad = run_artifacts.save_run(blocker / "nope", "x", params)
    assert bad["error"] is not None and bad["json"] is None, \
        "a failed artifact write must be reported, not raised"
    print("OK  run artifacts save parameters next to the chart, and a failed "
          "write is reported rather than raised")

    tmpdir.cleanup()
    print("\nOK -- both tabs run as queued jobs: expansion, execution, abort "
          "cleanup, ordering and artifacts verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
