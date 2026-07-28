"""Headless checks for core/ignition.py (ignition-energy lookup + setpoint solver).

    python -m tests_manual.check_ignition

No hardware, no Qt. Verifies the energy math, interpolation/extrapolation,
provenance, the round-up safety guarantee (delivered >= target), and the
measurement write-path the future minimum-ignition test will use.
"""

from __future__ import annotations

import shutil
import threading
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core.ignition import (  # noqa: E402
    IgnitionEnergyTable,
    Shot,
    StaleTableError,
    composition_distance,
    parse_fuel_key,
    canonical_fuel_key,
    energy_mj,
    voltage_for_energy_kv,
)

_TABLE = _ROOT / "config" / "ignition_energy.json"


def _approx(a, b, tol=1e-6):
    assert abs(a - b) <= tol, f"{a} != {b}"


def main():
    # energy <-> voltage (E_mJ = 500*C*V^2)
    _approx(energy_mj(1.0, 10.0), 50000.0)
    _approx(voltage_for_energy_kv(1.0, energy_mj(1.0, 7.3)), 7.3)

    # canonical fuel keys
    assert canonical_fuel_key({"METHANE": 1.0}) == "METHANE"
    assert canonical_fuel_key({"PROPANE": 0.4, "METHANE": 0.6}) == "METHANE:0.600+PROPANE:0.400"

    t = IgnitionEnergyTable.load(_TABLE)
    C = {"fuel": "METHANE", "phi": 1.0, "total_pressure_torr": 760.0,
         "x_o2_ox": 0.21, "x_h2o_ox": 0.0}

    # exact / interpolated / extrapolated / default
    assert t.lookup(C).method == "exact"
    assert t.lookup({**C, "total_pressure_torr": 570.0}).method == "interpolated"
    assert t.lookup({**C, "total_pressure_torr": 1500.0}).method == "extrapolated"
    nodata = t.lookup({**C, "fuel": "PROPANE"})
    assert nodata.method == "default" and "default" in nodata.provenance

    # setpoint: delivered >= target (round up), voltage within max, feasibility flagged
    for target in [0.05, 0.3, 5.0, 500.0, energy_mj(0.01, 10.0)]:
        sp = t.recommend_setpoint(target)
        assert sp.feasible and sp.delivered_energy_mj >= target - 1e-9
        assert sp.voltage_kv <= t.voltage_max_kv + 1e-9
    over = t.recommend_setpoint(energy_mj(1.0, 15.0) * 2)   # beyond the whole bank
    assert not over.feasible

    # write-path (what the future minimum-ignition test calls): appends an
    # 'empirical', timestamped record; original seeds are left intact.
    with tempfile.TemporaryDirectory() as d:
        scratch = Path(d) / "ign.json"
        shutil.copy(_TABLE, scratch)
        tw = IgnitionEnergyTable.load(scratch)
        n_original = sum(1 for r in tw.records if r.source == "original")
        rec = tw.record_measurement({**C, "total_pressure_torr": 600.0},
                                    energy_mj=0.42, note="MIE test")
        assert rec.source == "empirical" and rec.timestamp
        reloaded = IgnitionEnergyTable.load(scratch)   # persisted to disk
        assert sum(1 for r in reloaded.records if r.source == "original") == n_original
        res = reloaded.lookup({**C, "total_pressure_torr": 600.0})
        assert "empirical" in res.provenance
        # The RECORD holds the raw measurement; the LOOKUP returns it scaled by
        # the safety factor. Both must be visible and consistent.
        _approx(rec.energy_mj, 0.42)                       # stored raw
        _approx(res.measured_energy_mj, 0.42)              # interpolated raw
        _approx(res.energy_mj, 0.42 * reloaded.safety_factor)   # applied target
        assert res.safety_factor == reloaded.safety_factor

    # -- safety factor is applied at lookup, never stored --------------------
    with tempfile.TemporaryDirectory() as d:
        scratch = Path(d) / "ign.json"
        shutil.copy(_TABLE, scratch)
        tf = IgnitionEnergyTable.load(scratch)
        assert tf.safety_factor == 2.0, "default safety factor should be x2"

        exact = tf.lookup(C)
        _approx(exact.energy_mj, exact.measured_energy_mj * 2.0)
        # the record on disk must still be the raw measurement
        raw = [r for r in tf.records
               if abs(r.conditions["total_pressure_torr"] - 760.0) < 1e-9
               and r.conditions["fuel"] == "METHANE" and r.conditions["phi"] == 1.0][0]
        _approx(raw.energy_mj, exact.measured_energy_mj)

        # changing the factor must change the target WITHOUT touching records
        before = [r.energy_mj for r in tf.records]
        tf.meta["safety_factor"] = 3.0
        after = tf.lookup(C)
        _approx(after.energy_mj, after.measured_energy_mj * 3.0)
        assert [r.energy_mj for r in tf.records] == before, \
            "changing the safety factor must not rewrite stored measurements"

        # the no-data default is already a target and must NOT be multiplied
        nod = tf.lookup({**C, "fuel": "NOSUCHFUEL"})
        _approx(nod.energy_mj, float(tf.meta["default_energy_mj"]))
        assert nod.measured_energy_mj is None

    # -- shot log round-trips -------------------------------------------------
    with tempfile.TemporaryDirectory() as d:
        scratch = Path(d) / "ign.json"
        shutil.copy(_TABLE, scratch)
        ts = IgnitionEnergyTable.load(scratch)

        # records predating the shot log must still load
        assert all(r.n_shots == 0 for r in ts.records), \
            "seeded records should have no shots"

        rec = ts.record_measurement(
            {**C, "total_pressure_torr": 640.0}, energy_mj=0.21, note="bracket",
            shots=[Shot(0.10, False), Shot(0.15, False), Shot(0.21, True)])
        assert rec.n_shots == 3 and len(rec.ignited_shots) == 1

        back = IgnitionEnergyTable.load(scratch)
        got = [r for r in back.records if r.n_shots == 3][0]
        assert [s.ignited for s in got.shots] == [False, False, True]
        _approx(min(s.energy_mj for s in got.ignited_shots), 0.21)

        # CSV exports: one row per condition, one row per shot
        recs_csv = Path(d) / "recs.csv"
        back.export_csv(recs_csv)
        lines = recs_csv.read_text().splitlines()
        assert len(lines) == len(back.records) + 1, "one CSV row per record + header"
        assert "measured_energy_mj" in lines[0] and "target_energy_mj" in lines[0]

        shots_csv = Path(d) / "shots.csv"
        back.export_shots_csv(shots_csv)
        n_shots = sum(r.n_shots for r in back.records)
        assert len(shots_csv.read_text().splitlines()) == n_shots + 1

    # -- runtime-write behaviour (the table is now edited while the app runs) --
    with tempfile.TemporaryDirectory() as d:
        scratch = Path(d) / "ign.json"
        shutil.copy(_TABLE, scratch)
        tw = IgnitionEnergyTable.load(scratch)

        # listeners fire on every mutation -- this is what refreshes the GUI when
        # a procedure step records a measurement.
        fired = []
        tw.add_listener(lambda: fired.append(1))
        tw.record_measurement({**C, "total_pressure_torr": 610.0}, energy_mj=0.5)
        assert len(fired) == 1, f"listener should fire once, fired {len(fired)}"
        tw.delete_records([len(tw.records) - 1])
        assert len(fired) == 2, "delete should notify too"

        # save() is atomic: no .tmp survives, and the file always parses.
        tmp_sidecar = scratch.with_name(scratch.name + ".tmp")
        assert not tmp_sidecar.exists(), "atomic save left a .tmp behind"
        IgnitionEnergyTable.load(scratch)      # must still parse

        # deleting by index removes exactly those rows
        before = len(tw.records)
        removed = tw.delete_records([0])
        assert removed == 1 and len(tw.records) == before - 1

        # coverage counts measured vs seeded, which is the "how far along" number
        tw.record_measurement({**C, "total_pressure_torr": 620.0}, energy_mj=0.7)
        cov = tw.coverage()
        assert cov, "coverage should be non-empty"
        total_emp = sum(e for _n, e in cov.values())
        assert total_emp >= 1, f"expected >=1 measured row, got {total_emp}"

        # concurrent writers must not lose records (the MIE test writes from the
        # engine thread while the GUI reads)
        tw2 = IgnitionEnergyTable.load(scratch)
        start = len(tw2.records)
        n_threads, per_thread = 4, 10

        def writer(k):
            for i in range(per_thread):
                tw2.record_measurement(
                    {**C, "total_pressure_torr": 700.0 + k * 100 + i},
                    energy_mj=0.1 + i / 100.0, save=False)

        threads = [threading.Thread(target=writer, args=(k,)) for k in range(n_threads)]
        for t_ in threads:
            t_.start()
        for t_ in threads:
            t_.join()
        expected = start + n_threads * per_thread
        assert len(tw2.records) == expected, \
            f"concurrent appends lost records: {len(tw2.records)} != {expected}"
        tw2.save()
        assert len(IgnitionEnergyTable.load(scratch).records) == expected

    # -- stale-edit guard ----------------------------------------------------
    # A GUI edit built against revision N must NOT be able to overwrite a
    # measurement recorded after N. Measured data is irreplaceable; the pending
    # edit is not, so the write is refused rather than silently winning.
    with tempfile.TemporaryDirectory() as d:
        scratch = Path(d) / "ign.json"
        shutil.copy(_TABLE, scratch)
        tw = IgnitionEnergyTable.load(scratch)

        snapshot_records, snapshot_caps = tw.snapshot()
        editing_at = tw.revision                       # what the editor loaded

        tw.record_measurement({**C, "total_pressure_torr": 999.0},
                              energy_mj=9.99, note="landed mid-edit")
        assert tw.revision != editing_at, "a mutation must bump the revision"

        try:
            tw.replace_all(records=snapshot_records, capacitors=snapshot_caps,
                           expect_revision=editing_at)
        except StaleTableError:
            pass
        else:
            raise AssertionError("stale replace_all should have been refused")

        assert any(r.energy_mj == 9.99 for r in tw.records), \
            "the measurement was clobbered by a stale edit"
        assert any(r.energy_mj == 9.99 for r in IgnitionEnergyTable.load(scratch).records)

        # ...and a save at the CURRENT revision still goes through.
        fresh_records, fresh_caps = tw.snapshot()
        tw.replace_all(records=fresh_records, capacitors=fresh_caps,
                       expect_revision=tw.revision)
        assert any(r.energy_mj == 9.99 for r in tw.records)

    # -- blends interpolate over composition ---------------------------------
    # The failure this guards against: composition used to be an exact-match
    # key, so a 0.601/0.399 blend was a DIFFERENT FUEL from a 0.600/0.400
    # record and silently fell through to the table default.
    with tempfile.TemporaryDirectory() as d:
        scratch = Path(d) / "ign.json"
        shutil.copy(_TABLE, scratch)
        tb = IgnitionEnergyTable.load(scratch)
        BASE = {"phi": 1.0, "total_pressure_torr": 760.0, "x_o2_ox": 0.21, "x_h2o_ox": 0.0}

        assert parse_fuel_key("METHANE") == {"METHANE": 1.0}
        blend = canonical_fuel_key({"METHANE": 0.6, "PROPANE": 0.4})
        parsed = parse_fuel_key(blend)
        _approx(parsed["METHANE"], 0.6)
        _approx(parsed["PROPANE"], 0.4)
        _approx(composition_distance({"A": 1.0}, {"A": 1.0}), 0.0)
        _approx(composition_distance({"A": 1.0}, {"B": 1.0}), 2 ** 0.5)

        # pure-component records must now inform a blend
        res = tb.lookup({**BASE, "fuel": blend})
        assert res.has_data, "a blend should draw on pure-component records"
        assert res.contributing, "blend lookup contributed nothing"

        # neighbouring blend ratios must be neighbours, not unrelated keys
        tb.record_measurement({**BASE, "fuel": blend}, energy_mj=0.55, note="measured blend")
        exact = tb.lookup({**BASE, "fuel": blend})
        _approx(exact.measured_energy_mj, 0.55)     # compare the RAW measurement
        assert exact.method == "exact"
        for m, p in [(0.601, 0.399), (0.61, 0.39), (0.65, 0.35)]:
            k = canonical_fuel_key({"METHANE": m, "PROPANE": p})
            r = tb.lookup({**BASE, "fuel": k})
            assert r.has_data, f"blend {k} fell through to the default"
            assert abs(r.measured_energy_mj - 0.55) < 0.1, \
                f"blend {k} gave {r.measured_energy_mj}, expected near the 0.55 neighbour"

        # a fuel the query doesn't contain must NOT contribute.
        # NB: compare PARSED COMPONENTS, never substrings -- "ETHANE" is a
        # substring of "METHANE", which is exactly the kind of bug this style of
        # check invites.
        tb.record_measurement({**BASE, "fuel": "ETHANE"}, energy_mj=42.0, note="unrelated")
        r = tb.lookup({**BASE, "fuel": blend})
        for rc in r.contributing:
            comps = set(parse_fuel_key(rc.conditions["fuel"]))
            assert comps.issubset({"METHANE", "PROPANE"}), \
                f"unrelated fuel {comps} leaked into a blend lookup"
        assert r.energy_mj < 5.0, "unrelated ETHANE data skewed the blend estimate"

        # ...and a pure query still doesn't pick up blends containing other fuels
        r_pure = tb.lookup({**BASE, "fuel": "METHANE"})
        assert all(set(parse_fuel_key(rc.conditions["fuel"])).issubset({"METHANE"})
                   for rc in r_pure.contributing), \
            "a pure-fuel lookup pulled in blend records"

    print("OK -- ignition energy lookup, setpoint round-up, safety factor, shot log, "
          "CSV export, write-path, listeners, atomic save, concurrent appends, "
          "stale-edit guard and blend composition interpolation verified.")


if __name__ == "__main__":
    main()
