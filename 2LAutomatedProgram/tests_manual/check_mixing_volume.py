"""Check the Mixing Volume machinery: the Boyle's-law arithmetic, the
multi-cycle loop, the safety exits, the append-only CSV and the persisted
factor accessor.

No Qt, no real hardware. Runs against SimulatedRelayBackend plus a synthetic
two-volume gas model (SyntheticRig below) wired in as the SPT reading, with
skip_waits=True so a run that takes ten minutes on the rig finishes in
milliseconds.

The synthetic rig is driven by the REAL valve states the real sub-processes
(Appendix D/E/G) actuate -- it is not a stub of the sequence. That is what
makes "a known pressure drop yields the right volume ratio" an end-to-end
check: the only way the chamber pressure moves is if the appendices open the
valves this model expects, in an order that makes physical sense.

Run:  python -m tests_manual.check_mixing_volume
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core import mixing_volume                                       # noqa: E402
from core.fill_test_runner import ABSOLUTE_PRESSURE_CEILING_TORR      # noqa: E402
from core.mixing_volume_runner import (                               # noqa: E402
    MixingVolumeConfig,
    MixingVolumeRunner,
    format_lab_note,
    resolve_active_fill_scheme,
)
from hardware.registry import Hardware                                # noqa: E402
from hardware.relay_link import SimulatedRelayBackend                 # noqa: E402


# ---------------------------------------------------------------------------
# synthetic rig: two volumes (chamber = 1, mixing line = LINE_RATIO), Boyle's law
# ---------------------------------------------------------------------------
class SyntheticRig:
    """Chamber + mixing-line gas model, advanced by real valve actuations.

    Volumes are in chamber units, so `line_ratio` IS the V_line/V_chamber the
    test expects the runner to recover. Pressure moves only when the valve
    states say it should:

      * pumping   -- VP on and MVV open: whatever is exposed drops toward zero
                     (the chamber only if GIV is open, the line only if MPIV
                     is open), never below `vacuum_floor`.
      * filling   -- supply + GCV + GIV all open: gas enters the chamber.
      * mixing    -- MP on with MPIV and GIV open: the two volumes equalize,
                     which is the whole effect being measured.

    Ticked on every relay write AND every sensor read, so the equalization that
    happens during Appendix E's mix window (no sensor reads in it -- just a
    sleep) is still captured, at the moment MP is switched on.

    The pump is IDEAL by default (`pump_factor` 0.0: one exposed tick empties a
    volume down to `vacuum_floor`). That is deliberate -- it makes the expected
    ratio exactly `line_ratio` instead of `line_ratio` minus whatever residual
    gas a geometric pumpdown happened to leave in the line, so the arithmetic
    check below can assert on the exact number rather than on a fudge factor.
    `vacuum_floor` is the knob for testing the opposite case: a pump that
    physically cannot get the line empty enough, which must fail the run.

    `fill_per_tick` is small (1 Torr) for the opposite reason: the fill is a
    real dosing loop (whatever scheme core.sensing.dose_to_pressure currently
    drives), so a coarse fill quantum would leave P_before well past the
    target, and a later cycle would then find the chamber ALREADY above target
    and admit no gas at all -- which measures nothing. A fine quantum keeps
    each cycle's fill a real top-up back to the target, which is what the rig
    does."""

    def __init__(self, hw_holder, *, line_ratio=0.25, fill_per_tick=1.0,
                 start_torr=760.0, vacuum_floor=0.0, pump_factor=0.0):
        self._hw = hw_holder            # a one-element list; Hardware is built after us
        self.line_ratio = line_ratio
        self.fill_per_tick = fill_per_tick
        self.vacuum_floor = vacuum_floor
        self.pump_factor = pump_factor
        self.p_chamber = start_torr
        self.p_line = start_torr

    # -- valve state helpers -------------------------------------------------
    def _on(self, label):
        hw = self._hw[0]
        if hw is None or label not in hw:
            return False
        return hw[label].is_elevated

    def _supply_open(self):
        hw = self._hw[0]
        if hw is None:
            return False
        return any(hw[v].is_elevated for v in hw.by_role("supply"))

    def _pump_down(self, value):
        return max(self.vacuum_floor, value * self.pump_factor)

    # -- the model -----------------------------------------------------------
    def tick(self):
        if self._hw[0] is None:
            return self.p_chamber
        if self._on("VP") and self._on("MVV"):
            if self._on("GIV"):
                self.p_chamber = self._pump_down(self.p_chamber)
            if self._on("MPIV"):
                self.p_line = self._pump_down(self.p_line)
        elif self._supply_open() and self._on("GCV") and self._on("GIV"):
            self.p_chamber += self.fill_per_tick
        if self._on("MP") and self._on("MPIV") and self._on("GIV"):
            total = self.p_chamber + self.p_line * self.line_ratio
            mixed = total / (1.0 + self.line_ratio)
            self.p_chamber = mixed
            self.p_line = mixed
        return self.p_chamber

    def read(self):
        return self.tick()


class TickingBackend(SimulatedRelayBackend):
    """SimulatedRelayBackend that advances the synthetic rig on every relay
    write, so state changes that happen between sensor reads still take
    effect."""

    def __init__(self, rig):
        super().__init__()
        self._rig = rig

    def set(self, relay_num_1_32, on):
        ok = super().set(relay_num_1_32, on)
        self._rig.tick()
        return ok


class RigSensorHub:
    """Stands in for hardware/sensors.py::SensorHub: every gauge read returns
    the synthetic chamber pressure (and advances the model one tick)."""

    def __init__(self, rig):
        self._rig = rig

    def read(self, gauge_name):
        return self._rig.read()

    def read_primary(self, candidates=None):
        return self._rig.read()

    def read_all(self, candidates=None):
        return {"synthetic": self._rig.read()}

    def release(self):
        pass


def build_rig(**kwargs):
    """Hardware wired to a fresh synthetic rig. Returns (hw, rig)."""
    holder = [None]
    rig = SyntheticRig(holder, **kwargs)
    hw = Hardware(TickingBackend(rig), sensor_hub=RigSensorHub(rig))
    holder[0] = hw
    return hw, rig


_TIMINGS = yaml.safe_load(open(_ROOT / "config" / "timings.yaml"))

_ALL_VALVES = ("GCV", "GIV", "SPTV", "HFGV", "MPIV", "MVV",
               "MP31", "MP32", "VRV", "MP", "VP", "V6")


def assert_all_closed(hw, context):
    for label in _ALL_VALVES:
        assert not hw[label].is_elevated, f"{context}: {label} left open"


def make_runner(hw, tmp, *, cycles=1, target=100.0,
                threshold=None, persist=False, **kw):
    cfg = MixingVolumeConfig(
        supply_valve="V6", target_pressure_torr=target, mix_duration_sec=5.0,
        cycles=cycles, start_vacuum_threshold_torr=threshold)
    runner = MixingVolumeRunner(
        hw, cfg, timings=_TIMINGS, skip_waits=True,
        csv_path=tmp / "mixing_volume_tests.csv",
        store_path=tmp / "mixing_volume.json",
        persist=persist, **kw)
    return cfg, runner


def main():
    tmpdir = tempfile.TemporaryDirectory()
    tmp = Path(tmpdir.name)

    # -- the arithmetic, end to end ------------------------------------------
    # A line 0.25x the chamber's volume must show P_before/P_after = 1.25 and
    # come back out as V_line/V_chamber = 0.25.
    hw, rig = build_rig(line_ratio=0.25)
    cfg, runner = make_runner(hw, tmp, cycles=1, persist=True)
    result = runner.run()
    assert result.stopped_reason == "complete", \
        f"expected a clean run, got {result.stopped_reason!r}: {result.error_message}"
    cycle = result.cycles[0]
    assert abs(cycle.volume_ratio - 0.25) < 1e-9, \
        f"expected V_line/V_chamber = 0.25, got {cycle.volume_ratio!r}"
    assert abs(cycle.pressure_ratio - 1.25) < 1e-9
    assert abs(cycle.delta_torr - (cycle.p_before_torr - cycle.p_after_torr)) < 1e-12
    assert abs(result.volume_ratio - 0.25) < 1e-9
    assert_all_closed(hw, "clean run")
    print(f"OK  Boyle's-law arithmetic: {cycle.p_before_torr:.4g} -> "
          f"{cycle.p_after_torr:.4g} Torr gives V_line/V_chamber = "
          f"{cycle.volume_ratio:.4f} (overfill factor {cycle.pressure_ratio:.4f})")

    # -- a different plumbing ratio comes back out unchanged ------------------
    hw2, _ = build_rig(line_ratio=0.6)
    _, runner2 = make_runner(hw2, tmp, cycles=1)
    r2 = runner2.run()
    assert abs(r2.volume_ratio - 0.6) < 1e-9, \
        f"expected 0.6, got {r2.volume_ratio!r}"
    print(f"OK  a 0.6x line measures as {r2.volume_ratio:.4f} -- the ratio "
          "tracks the plumbing, not the pressure it was measured at")

    # -- the persisted factor is what a future fill scheme reads --------------
    stored = mixing_volume.load_factor(tmp / "mixing_volume.json")
    assert stored is not None, "the run should have persisted a factor"
    assert abs(stored.volume_ratio - 0.25) < 1e-9
    assert abs(mixing_volume.overfill_target_factor(tmp / "mixing_volume.json") - 1.25) < 1e-9
    assert abs(mixing_volume.overfill_target_torr(100.0, tmp / "mixing_volume.json") - 125.0) < 1e-9
    assert abs(mixing_volume.mixing_dead_volume_ratio(path=tmp / "mixing_volume.json") - 0.25) < 1e-9
    # ...and the seam is a no-op on a rig that has never been measured.
    missing = tmp / "nothing_here.json"
    assert mixing_volume.load_factor(missing) is None
    assert mixing_volume.overfill_target_factor(missing) == 1.0
    assert mixing_volume.overfill_target_torr(100.0, missing) == 100.0
    assert mixing_volume.mixing_dead_volume_ratio(path=missing) == 0.0
    # a corrupt store must also read as "unmeasured", never raise
    bad = tmp / "corrupt.json"
    bad.write_text("{not json", encoding="utf-8")
    assert mixing_volume.load_factor(bad) is None
    print("OK  persisted factor round-trips; overfill_target_torr(100) = "
          f"{mixing_volume.overfill_target_torr(100.0, tmp / 'mixing_volume.json'):.4g} Torr, "
          "and an unmeasured/corrupt store returns the target unchanged")

    # -- the round trip the other direction ----------------------------------
    predicted = mixing_volume.predicted_pressure_after_mixing(
        mixing_volume.overfill_target_torr(80.0, tmp / "mixing_volume.json"), 0.25)
    assert abs(predicted - 80.0) < 1e-9
    print("OK  overfilling by the stored factor lands exactly on the wanted "
          "post-mixing pressure (80 Torr wanted -> 100 Torr filled -> 80 Torr after)")

    # -- multi-cycle loop: every cycle is an independent repeat --------------
    # Appendix D runs at the top of EVERY cycle, so the line is empty every
    # time and all N cycles must measure the same ratio -- there is no
    # equilibration curve to see any more, and no cycle-1-only special case.
    hw3, _ = build_rig(line_ratio=0.25)
    cfg3, runner3 = make_runner(hw3, tmp, cycles=3, persist=True)
    r3 = runner3.run()
    assert r3.stopped_reason == "complete"
    assert len(r3.cycles) == 3
    ratios = [c.volume_ratio for c in r3.cycles]
    for c in r3.cycles:
        assert abs(c.volume_ratio - 0.25) < 1e-9,             f"cycle {c.index} should repeat the same ratio, got {c.volume_ratio}"
        assert c.start_vacuum_torr is not None,             f"cycle {c.index} should record the vacuum ITS OWN pumpdown reached"
    assert len(r3.usable_cycles) == 3, "every cycle should feed the factor now"
    assert abs(r3.volume_ratio - 0.25) < 1e-9
    assert_all_closed(hw3, "multi-cycle run")
    print(f"OK  3-cycle run repeats the same measurement: "
          f"{ratios[0]:.4f}, {ratios[1]:.4f}, {ratios[2]:.4f}, all three feeding "
          "the factor")

    # -- the manifold is purged (Appendix H) before EVERY fill ---------------
    # Appendix D pumps through HFGV and leaves GCV shut, so the metering leg
    # the dose travels through is the one leg it never empties. Whatever sits
    # there is pushed into the chamber the moment Appendix G opens GIV --
    # uncommanded gas the fill scheme cannot take back. So H must run every
    # cycle, after the pumpdown and before the fill, and it must run with GIV
    # CLOSED: an Appendix H with GIV open would pump out the chamber vacuum D
    # just established.
    import core.mixing_volume_runner as mvr
    from procedures.appendix import evacuate_manifold as _evac_manifold

    phases = []
    real_manifold_run = _evac_manifold.run

    def _recording_manifold_run(hw_arg, ctx_arg, **kw):
        phases.append(("purge", hw_arg["GIV"].is_elevated))
        return real_manifold_run(hw_arg, ctx_arg, **kw)

    real_evacuate_run = mvr.evacuate_chamber_with_mixing_pump.run
    real_fill_run = mvr.add_gas_reactants.run

    def _recording_evacuate_run(hw_arg, ctx_arg, **kw):
        phases.append(("evacuate", None))
        return real_evacuate_run(hw_arg, ctx_arg, **kw)

    def _recording_fill_run(hw_arg, ctx_arg, **kw):
        phases.append(("fill", None))
        return real_fill_run(hw_arg, ctx_arg, **kw)

    mvr.evacuate_manifold.run = _recording_manifold_run
    mvr.evacuate_chamber_with_mixing_pump.run = _recording_evacuate_run
    mvr.add_gas_reactants.run = _recording_fill_run
    try:
        hw_purge, _ = build_rig(line_ratio=0.25)
        # Its own directory: this run's rows must not land in the shared CSV the
        # append-across-sessions check below counts.
        tmp_purge = tmp / "purge"
        tmp_purge.mkdir(exist_ok=True)
        cfg_purge, runner_purge = make_runner(hw_purge, tmp_purge, cycles=2,
                                              persist=False)
        r_purge = runner_purge.run()
    finally:
        mvr.evacuate_manifold.run = real_manifold_run
        mvr.evacuate_chamber_with_mixing_pump.run = real_evacuate_run
        mvr.add_gas_reactants.run = real_fill_run

    assert r_purge.stopped_reason == "complete", \
        f"purge run should still complete, got {r_purge.stopped_reason!r}"
    order = [name for name, _ in phases]
    # Cycle 1 gets the explicit purge; cycle 2 does NOT, because Appendix G
    # ALREADY ends with its own evacuate_manifold call (patching the module
    # attribute intercepts that one too -- it is the trailing "purge" in each
    # cycle). That trailing purge is precisely why the explicit one is needed
    # only on cycle 1: before the first fill, nothing in the run has touched
    # the metering leg, so it still holds whatever the previous session left.
    assert order == ["evacuate", "purge", "fill", "purge",
                     "evacuate", "fill", "purge"], \
        f"cycle 1 must purge before its fill and cycle 2 must not, got {order}"
    for name, giv_open in phases:
        if name == "purge":
            assert giv_open is False, \
                "Appendix H must run with GIV closed, or it pumps out the " \
                "chamber vacuum Appendix D just established"
    # the purge must not cost the measurement: same ratio as without it
    assert all(abs(c.volume_ratio - 0.25) < 1e-9 for c in r_purge.cycles), \
        "purging the manifold must not disturb the measured ratio"
    assert_all_closed(hw_purge, "manifold purge run")
    print("OK  the manifold is purged before the FIRST fill only (cycle 1: "
          "evacuate -> purge -> fill; cycle 2: evacuate -> fill), with GIV "
          "closed so the chamber vacuum survives")

    # -- pressure sweep: N cycles at each target, grouped, in order -----------
    # V_line/V_chamber is a ratio of VOLUMES, so it cannot depend on the
    # pressure it was measured at. The synthetic rig obeys that (its line_ratio
    # is fixed), so a sweep must return the same ratio at every pressure -- and
    # that is exactly what makes a sweep on the real rig a test of the
    # measurement rather than more of it.
    hw_sw, _ = build_rig(line_ratio=0.25)
    tmp_sweep = tmp / "sweep"
    tmp_sweep.mkdir(exist_ok=True)
    cfg_sw = MixingVolumeConfig(
        supply_valve="V6", target_pressure_torr=100.0, mix_duration_sec=5.0,
        cycles=2, target_pressures_torr=[100.0, 150.0, 200.0])
    assert cfg_sw.is_sweep and cfg_sw.total_cycles == 6
    runner_sw = MixingVolumeRunner(
        hw_sw, cfg_sw, timings=_TIMINGS, skip_waits=True,
        csv_path=tmp_sweep / "mixing_volume_tests.csv",
        store_path=tmp_sweep / "mixing_volume.json", persist=True)
    r_sw = runner_sw.run()
    assert r_sw.stopped_reason == "complete", \
        f"sweep should complete, got {r_sw.stopped_reason!r}: {r_sw.error_message}"
    assert len(r_sw.cycles) == 6, f"expected 6 cycles, got {len(r_sw.cycles)}"
    # grouped by pressure, in the order given -- not interleaved
    assert [c.target_torr for c in r_sw.cycles] == [100.0, 100.0, 150.0, 150.0,
                                                    200.0, 200.0], \
        f"sweep must be grouped in order, got {[c.target_torr for c in r_sw.cycles]}"
    assert [c.index for c in r_sw.cycles] == [1, 2, 3, 4, 5, 6]
    assert [c.cycle_at_target for c in r_sw.cycles] == [1, 2, 1, 2, 1, 2]
    # each cycle really filled to ITS OWN target, not the first one
    for c in r_sw.cycles:
        assert c.p_before_torr >= c.target_torr, \
            f"cycle {c.index} should have filled to its own {c.target_torr:g} " \
            f"Torr target, reached {c.p_before_torr}"
    by_target = r_sw.ratios_by_target()
    assert sorted(by_target) == [100.0, 150.0, 200.0]
    for target, group in by_target.items():
        assert len(group) == 2
        for ratio in group:
            assert abs(ratio - 0.25) < 1e-9, \
                f"the ratio must not depend on fill pressure; {target:g} Torr " \
                f"gave {ratio}"
    stored_sw = mixing_volume.load_factor(tmp_sweep / "mixing_volume.json")
    assert stored_sw.cycles_used == 6
    assert abs(stored_sw.volume_ratio - 0.25) < 1e-9
    assert stored_sw.target_torr is None, \
        "a sweep has no single target; it must not claim one"
    assert "swept" in stored_sw.note and "150" in stored_sw.note
    note_sw = format_lab_note(r_sw, cfg_sw)
    assert "swept" in note_sw and "Per-pressure means" in note_sw
    assert_all_closed(hw_sw, "sweep run")
    print("OK  pressure sweep runs 3 targets x 2 cycles grouped in order, each "
          "filling to its own target, and the ratio is flat across pressure "
          f"({', '.join(f'{t:g}:{sum(g)/len(g):.4f}' for t, g in sorted(by_target.items()))})")

    # -- ...and the stored factor is their MEAN, with the spread recorded -----
    stored3 = mixing_volume.load_factor(tmp / "mixing_volume.json")
    assert stored3.cycles_used == 3 and stored3.cycles_total == 3
    assert abs(stored3.volume_ratio - sum(ratios) / 3) < 1e-12,         "the stored ratio must be the mean of the cycles"
    assert abs(stored3.min_volume_ratio - min(ratios)) < 1e-12
    assert abs(stored3.max_volume_ratio - max(ratios)) < 1e-12
    assert stored3.stdev_volume_ratio is not None and stored3.stdev_volume_ratio < 1e-9,         "cycles that agree exactly should record a ~zero standard deviation"
    assert "3 cycles" in stored3.spread_text()

    # A run of ONE cycle has no spread, and must say so rather than claim 0.
    hw3b, _ = build_rig(line_ratio=0.25)
    _, runner3b = make_runner(hw3b, tmp, cycles=1, persist=True)
    runner3b.run()
    stored1 = mixing_volume.load_factor(tmp / "mixing_volume.json")
    assert stored1.cycles_used == 1
    assert stored1.stdev_volume_ratio is None
    assert "no spread" in stored1.spread_text()
    print(f"OK  the factor is the mean of the cycles with the spread recorded "
          f"({stored3.spread_text()}); a single-cycle run reports no spread")

    # -- a cycle with unusable arithmetic is dropped, not counted as zero -----
    # The mean must come from the cycles that produced a real ratio; a dead
    # reading is missing data, and averaging it in as 0 would drag the stored
    # factor toward "no dead volume".
    hw4, _ = build_rig(line_ratio=0.25)
    _, runner4 = make_runner(hw4, tmp, cycles=3, persist=True)
    r4 = runner4.run()
    good = r4.cycles[0].volume_ratio
    r4.cycles[1].p_after_torr = None          # e.g. the gauge dropped out
    assert r4.cycles[1].volume_ratio is None
    assert len(r4.usable_cycles) == 2
    assert abs(r4.volume_ratio - good) < 1e-9,         "the unusable cycle must be excluded from the mean, not counted as 0"
    print("OK  a cycle whose readings can't produce a ratio is excluded from "
          "the mean rather than averaged in as zero")

    # -- CSV round-trip, appended across runs --------------------------------
    csv_path = tmp / "mixing_volume_tests.csv"
    rows = mixing_volume.read_rows(csv_path)
    expected = 1 + 1 + 3 + 1 + 3        # the five runs above, in order
    assert len(rows) == expected, f"expected {expected} rows, got {len(rows)}"
    assert list(rows[0]) == list(mixing_volume.CSV_COLUMNS), \
        f"CSV header drifted from CSV_COLUMNS: {list(rows[0])}"
    assert abs(float(rows[0]["volume_ratio"]) - 0.25) < 1e-6
    assert abs(float(rows[0]["pressure_ratio"]) - 1.25) < 1e-6
    assert float(rows[0]["p_before_torr"]) > float(rows[0]["p_after_torr"])
    assert rows[0]["fill_scheme"], "every row should name the fill path used"
    sessions = {r["session"] for r in rows}
    assert len(sessions) == 5, \
        f"each run should log under its own session id, got {sessions}"
    # the header is written once, on creation -- not again per append
    assert sum(1 for line in csv_path.read_text(encoding="utf-8").splitlines()
               if line.startswith("timestamp,")) == 1
    print(f"OK  CSV round-trip: {len(rows)} rows accumulated across 5 runs in "
          "one append-only file, header written once")

    # -- a log written with the OLD column set is still appendable ------------
    # The CSV is append-only across sessions, so a bench may already hold a
    # file carrying the retired `line_evacuated` column. Appending today's rows
    # under yesterday's header must keep every value under its own name --
    # writing the new column set beneath the old header would shift every field
    # one place and the old rows would still parse, just wrongly.
    legacy = tmp / "legacy.csv"
    legacy_header = ("timestamp,session,cycle,cycles_total,target_torr,"
                     "mix_duration_sec,fill_scheme,line_evacuated,"
                     "start_vacuum_torr,p_before_torr,p_after_torr,delta_torr,"
                     "pressure_ratio,volume_ratio")
    legacy.write_text(
        legacy_header + "\n"
        "2026-01-01T00:00:00,old12345,1,1,100.0,5.0,bang_bang,1,0.0,100.0,80.0,"
        "20.0,1.25,0.25\n", encoding="utf-8")
    hw_legacy, _ = build_rig(line_ratio=0.25)
    legacy_cfg = MixingVolumeConfig(supply_valve="V6", target_pressure_torr=100.0,
                                    mix_duration_sec=5.0, cycles=1)
    MixingVolumeRunner(hw_legacy, legacy_cfg, timings=_TIMINGS, skip_waits=True,
                       csv_path=legacy, store_path=tmp / "legacy.json",
                       persist=False).run()
    legacy_rows = mixing_volume.read_rows(legacy)
    assert len(legacy_rows) == 2, f"expected the old row plus one new, got {len(legacy_rows)}"
    assert list(legacy_rows[0]) == legacy_header.split(","), \
        "the file must keep the header it was created with"
    new_row = legacy_rows[1]
    assert abs(float(new_row["volume_ratio"]) - 0.25) < 1e-6, \
        "values must land under their own column names, not shift along by one"
    assert abs(float(new_row["pressure_ratio"]) - 1.25) < 1e-6
    assert float(new_row["p_before_torr"]) > float(new_row["p_after_torr"])
    assert new_row["fill_scheme"] and not new_row["fill_scheme"][0].isdigit()
    assert new_row["line_evacuated"] == "", \
        "a retired column should be left blank in an old file, not reused"
    print("OK  a CSV written with the retired column set keeps its own header "
          "and new rows still land under the right columns")

    # -- abort mid-run: stops, keeps the completed cycles, closes everything --
    hw5, _ = build_rig(line_ratio=0.25)
    _, runner5 = make_runner(hw5, tmp, cycles=5)
    runner5._cycle_fn = lambda c: runner5.request_abort() if c.index >= 2 else None
    r5 = runner5.run()
    assert r5.stopped_reason == "aborted", \
        f"expected an aborted run, got {r5.stopped_reason!r}"
    assert len(r5.cycles) == 2, f"expected 2 completed cycles, got {len(r5.cycles)}"
    assert_all_closed(hw5, "aborted run")
    assert len(mixing_volume.read_rows(csv_path)) == expected + 2, \
        "cycles completed before an abort are still real data and must be logged"
    print("OK  abort mid-run stops after the current cycle, logs what it "
          "measured, and closes every valve")

    # -- abort during the very first phase (before any cycle) ----------------
    hw6, _ = build_rig(line_ratio=0.25)
    _, runner6 = make_runner(hw6, tmp, cycles=2)
    runner6.request_abort()
    r6 = runner6.run()
    assert r6.stopped_reason == "aborted"
    assert not r6.cycles
    assert_all_closed(hw6, "pre-aborted run")
    print("OK  an abort requested before the pumpdown stops the run with "
          "nothing actuated left open")

    # -- the absolute ceiling still trips, and it is not configurable ---------
    # A rig that admits 300 Torr per read blows past 450 Torr while dosing to a
    # legal 400 Torr target; the runner must fault rather than report a ratio.
    hw7, _ = build_rig(line_ratio=0.25, fill_per_tick=300.0)
    _, runner7 = make_runner(hw7, tmp, cycles=1, target=400.0)
    r7 = runner7.run()
    assert r7.stopped_reason == "ceiling_breach", \
        f"expected a ceiling breach, got {r7.stopped_reason!r}: {r7.error_message}"
    assert str(int(ABSOLUTE_PRESSURE_CEILING_TORR)) in r7.error_message
    assert not r7.cycles, "a breached run must not report a ratio"
    assert_all_closed(hw7, "ceiling breach")
    # ...and a target with no headroom below the ceiling is refused up front.
    hw8, _ = build_rig()
    _, runner8 = make_runner(hw8, tmp, cycles=1, target=ABSOLUTE_PRESSURE_CEILING_TORR - 1)
    r8 = runner8.run()
    assert r8.stopped_reason == "error" and "ceiling" in r8.error_message
    assert_all_closed(hw8, "refused target")
    print(f"OK  the {ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr ceiling trips on the raw "
          "reading and an unsafe target is refused before anything actuates")

    # -- a bad starting vacuum is surfaced, not silently ratio'd --------------
    # The pump bottoms out at 3 Torr; Appendix D is happy (global threshold is
    # 4.6) but the operator asked for 1 Torr, and a line still holding gas
    # produces a plausible-looking WRONG ratio -- so the run must stop.
    hw9, _ = build_rig(line_ratio=0.25, vacuum_floor=3.0)
    _, runner9 = make_runner(hw9, tmp, cycles=1, threshold=1.0)
    r9 = runner9.run()
    assert r9.stopped_reason == "vacuum_not_reached", \
        f"expected the starting-vacuum gate to fire, got {r9.stopped_reason!r}"
    assert "3" in r9.error_message and "1" in r9.error_message
    assert not r9.cycles
    assert_all_closed(hw9, "vacuum not reached")
    # the same rig passes when the operator's limit is the achievable one
    hw10, _ = build_rig(line_ratio=0.25, vacuum_floor=3.0)
    _, runner10 = make_runner(hw10, tmp, cycles=1, threshold=4.0)
    r10 = runner10.run()
    assert r10.stopped_reason == "complete"
    print("OK  a mixing line that won't pump down far enough fails the run "
          "instead of producing a plausible wrong ratio")

    # -- pre-flight refuses on a dirty default state --------------------------
    hw11, _ = build_rig()
    hw11["V6"].elevate()
    _, runner11 = make_runner(hw11, tmp, cycles=1)
    r11 = runner11.run()
    assert r11.stopped_reason == "error" and "Default-state" in r11.error_message
    hw11["V6"].default()
    print("OK  a dirty default state refuses to start, with a clear error")

    # -- mutual exclusion with the engine / fill test -------------------------
    hw12, _ = build_rig()
    hw12.actuation_lock.acquire()
    _, runner12 = make_runner(hw12, tmp, cycles=1)
    r12 = runner12.run()
    assert r12.stopped_reason == "error" and "in use elsewhere" in r12.error_message
    assert_all_closed(hw12, "refused while locked")
    hw12.actuation_lock.release()
    print("OK  the measurement refuses to start while something else holds the "
          "hardware, and actuates nothing when it does")

    # -- unusable arithmetic never reaches the stored factor ------------------
    assert mixing_volume.volume_ratio(None, 10.0) is None
    assert mixing_volume.volume_ratio(100.0, None) is None
    assert mixing_volume.volume_ratio(100.0, 0.0) is None
    assert mixing_volume.volume_ratio(100.0, 120.0) is None, \
        "a pressure that ROSE across mixing is not a dead-volume measurement"
    assert mixing_volume.volume_ratio(-1.0, 10.0) is None
    print("OK  missing, zero, negative and rising before/after pairs all "
          "produce no ratio rather than a wrong one")

    # -- the fill-scheme seam reports a path, whichever half has landed -------
    scheme = resolve_active_fill_scheme()
    assert scheme is not None and scheme.name, "the seam must always name a path"
    assert scheme.source, "the seam must always say where the name came from"
    print(f"OK  fill-scheme seam resolves to {scheme.name!r} ({scheme.source})")

    # -- a --simulate run must not pollute the history or the stored factor ---
    # In simulate every sensing wait short-circuits to one static reading, so
    # P_before == P_after by construction and the "measured" ratio is 0. That
    # is an artefact of the simulation; writing it to the shared CSV or storing
    # it as the rig's factor would say this chamber has no dead volume at all.
    sim_dir = tmp / "sim"
    sim_dir.mkdir()
    hw13, _ = build_rig()
    sim_cfg = MixingVolumeConfig(supply_valve="V6", target_pressure_torr=50.0,
                                 mix_duration_sec=5.0, cycles=2)
    sim = MixingVolumeRunner(hw13, sim_cfg, timings=_TIMINGS, simulate=True,
                             skip_waits=True,
                             csv_path=sim_dir / "mixing_volume_tests.csv",
                             store_path=sim_dir / "mixing_volume.json",
                             persist=True)
    r13 = sim.run()
    assert r13.stopped_reason == "complete", \
        f"a simulate run should still complete, got {r13.stopped_reason!r}"
    assert len(r13.cycles) == 2, "the on-screen table should still fill in"
    assert not (sim_dir / "mixing_volume_tests.csv").exists(), \
        "a simulate run must not append to the shared CSV history"
    assert not (sim_dir / "mixing_volume.json").exists(), \
        "a simulate run must not overwrite the rig's stored factor"
    assert_all_closed(hw13, "simulate run")
    print("OK  a --simulate run completes and displays, but writes neither the "
          "CSV history nor the stored factor")

    # -- the lab-notes summary is built headlessly ---------------------------
    note = format_lab_note(r3, cfg3)
    assert "V_line/V_chamber" in note and "cycle 1" in note
    print("OK  lab-notes summary renders without any GUI")

    tmpdir.cleanup()
    print("\nOK -- mixing-line volume arithmetic, cycle loop, safety exits, CSV "
          "and persisted factor verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
