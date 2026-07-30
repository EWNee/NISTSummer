"""Check the ignition-energy model: resolution paths, safety factors, storage.

No hardware, no Qt. Runs against temp copies so the tracked table is untouched.

The model under test (see core/ignition.py and core/mie_model.py):
  * REFERENCE fuels are swept as a factorial grid -> a measured 4-D space
  * DERIVED fuels get 1 or 16 anchors -> reference space x a ratio field
  * BLENDS mix their components by mole fraction
  * two safety factors, STACKED for anything that isn't a reference fuel

Run:  python -m tests_manual.check_ignition
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import threading
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core import mie_model                                    # noqa: E402
from core.combustion import GammaTable                        # noqa: E402
from core.ignition import (                                   # noqa: E402
    IgnitionEnergyTable,
    Shot,
    StaleTableError,
    canonical_fuel_key,
    energy_mj,
    parse_fuel_key,
    voltage_for_energy_kv,
)

_TABLE = _ROOT / "config" / "ignition_energy.json"
_GAMMA = _ROOT / "config" / "fuels_gamma.csv"

STD = {"phi": 1.0, "total_pressure_torr": 760.0, "x_o2_ox": 0.21, "x_h2o_ox": 0.0}


def _approx(a, b, tol=1e-6):
    assert abs(a - b) <= tol, f"{a} != {b}"


def _fresh(tmpdir, name="ign.json", seed_references=True):
    """A scratch copy of the real table, optionally with synthetic reference data.

    The tests SEED THEIR OWN reference grids rather than relying on whatever
    placeholder records the shipped config happens to contain -- those are meant
    to be replaced with real measurements, and a test that breaks when someone
    edits them is testing the wrong thing."""
    scratch = Path(tmpdir) / name
    shutil.copy(_TABLE, scratch)
    t = IgnitionEnergyTable.load(scratch)
    try:
        t.gamma_table = GammaTable.load(_GAMMA)
    except Exception:
        pass
    if seed_references:
        _seed_reference_grid(t, t.references["hydrocarbon"], base=0.30)
        _seed_reference_grid(t, t.references["fluorinated"], base=30.0)
    return t


def _seed_reference_grid(table, fuel, *, base):
    """Fill a reference fuel's full factorial grid with a smooth synthetic
    surface: energy rises as pressure falls and as the mixture goes lean."""
    existing = {tuple(mie_model.coords_of(r.conditions))
                for r in table.records if r.conditions.get("fuel") == fuel}
    for c in table.reference_plan():
        if tuple(mie_model.coords_of(c)) in existing:
            continue
        energy = (base
                  * (760.0 / c["total_pressure_torr"]) ** 0.5
                  * (1.0 + 0.5 * abs(c["phi"] - 1.1))
                  * (1.0 + c["x_h2o_ox"]))
        table.record_measurement(c | {"fuel": fuel}, energy_mj=energy,
                                 note="synthetic reference grid", save=False)
    table.save()


def main():
    # -- energy <-> voltage --------------------------------------------------
    _approx(energy_mj(1.0, 10.0), 50000.0)
    _approx(voltage_for_energy_kv(1.0, energy_mj(1.0, 7.3)), 7.3)

    # -- fuel keys -----------------------------------------------------------
    assert canonical_fuel_key({"METHANE": 1.0}) == "METHANE"
    assert canonical_fuel_key({"PROPANE": 0.4, "METHANE": 0.6}) == \
        "METHANE:0.600+PROPANE:0.400"
    assert parse_fuel_key("METHANE") == {"METHANE": 1.0}
    p = parse_fuel_key("METHANE:0.600+PROPANE:0.400")
    _approx(p["METHANE"], 0.6)
    _approx(p["PROPANE"], 0.4)
    print("OK  energy/voltage math and fuel keys")

    # -- interpolation primitives -------------------------------------------
    pts = [mie_model.FieldPoint(coords=(phi, pr, 0.21, 0.0), value=v)
           for phi, pr, v in [(0.7, 380, 1.0), (0.7, 760, 2.0),
                              (1.3, 380, 4.0), (1.3, 760, 8.0)]]
    levels = {"phi": [0.7, 1.3], "total_pressure_torr": [380, 760],
              "x_o2_ox": [0.21], "x_h2o_ox": [0.0]}
    node = mie_model.evaluate(pts, (0.7, 380, 0.21, 0.0), grid_levels=levels)
    assert node.method == "exact" and node.value == 1.0
    mid = mie_model.evaluate(pts, (1.0, 570, 0.21, 0.0), grid_levels=levels)
    assert mid.method == "quadrilinear", mid.method
    _approx(mid.value, 3.75)          # plain mean of the 4 corners at the centre

    # geometric interpolation is the geometric mean, not the arithmetic one
    geo = mie_model.evaluate(
        [mie_model.FieldPoint(coords=(0.7, 380, 0.21, 0.0), value=2.0),
         mie_model.FieldPoint(coords=(1.3, 380, 0.21, 0.0), value=8.0)],
        (1.0, 380, 0.21, 0.0),
        grid_levels={"phi": [0.7, 1.3], "total_pressure_torr": [380],
                     "x_o2_ox": [0.21], "x_h2o_ox": [0.0]},
        geometric=True)
    _approx(geo.value, 4.0)           # sqrt(2*8), not (2+8)/2 = 5
    print(f"OK  quadrilinear exact at nodes, {mid.value:g} at cell centre; "
          f"geometric mean {geo.value:g} (arithmetic would be 5)")

    # outside the grid clamps and is flagged rather than extrapolating a
    # measured surface into territory it says nothing about
    out = mie_model.evaluate(pts, (5.0, 380, 0.21, 0.0), grid_levels=levels)
    assert out.extrapolated, "beyond the grid must be flagged as extrapolated"
    print("OK  beyond-grid queries clamp and report extrapolation")

    with tempfile.TemporaryDirectory() as d:
        t = _fresh(d)

        # -- classification --------------------------------------------------
        assert t.fuel_class("METHANE") == "hydrocarbon"
        assert t.fuel_class("R32") == "fluorinated"
        assert t.fuel_class("R125") == "fluorinated", "numF > 0 should be fluorinated"
        assert t.reference_for("R125") == t.references["fluorinated"]
        assert t.reference_for("PROPANE") == t.references["hydrocarbon"]
        assert t.is_reference("METHANE") and not t.is_reference("R125")
        print(f"OK  classification: R125 -> {t.reference_for('R125')}, "
              f"PROPANE -> {t.reference_for('PROPANE')}")

        # -- reference fuel: factor A only -----------------------------------
        hc = t.references["hydrocarbon"]
        ref = t.lookup({**STD, "fuel": hc})
        assert ref.path == "reference", ref.path
        assert ref.factor_transform == 1.0, "a reference fuel must not carry the transform factor"
        _approx(ref.energy_mj, ref.measured_energy_mj * t.factor_reference)
        stored = [r for r in t.records
                  if r.conditions["fuel"] == hc
                  and r.conditions["phi"] == 1.0
                  and r.conditions["total_pressure_torr"] == 760.0][0]
        _approx(stored.energy_mj, ref.measured_energy_mj)
        print(f"OK  reference lookup: {ref.measured_energy_mj:g} measured -> "
              f"{ref.energy_mj:g} mJ (x{ref.safety_factor:g})")

        # -- derived, 1 anchor: constant rescale, factors stack ---------------
        r32_std = t.lookup({**STD, "fuel": "R32"}).measured_energy_mj
        t.record_measurement({**STD, "fuel": "R125"}, energy_mj=r32_std * 2.0)
        d1 = t.lookup({**STD, "fuel": "R125"})
        assert d1.path == "derived" and d1.anchor_count == 1
        _approx(d1.ratio, 2.0)
        _approx(d1.safety_factor, t.factor_reference * t.factor_transform)
        assert d1.factor_transform == t.factor_transform, "factors must STACK"

        # a 1-anchor fuel inherits the reference's SHAPE exactly
        for phi in (0.7, 1.3):
            q = {**STD, "phi": phi}
            a = t.lookup({**q, "fuel": "R32"}).measured_energy_mj
            b = t.lookup({**q, "fuel": "R125"}).measured_energy_mj
            _approx(b / a, 2.0, tol=1e-6)
        print(f"OK  1-anchor derived: k={d1.ratio:g} everywhere, "
              f"factors x{d1.factor_reference:g} * x{d1.factor_transform:g} "
              f"= x{d1.safety_factor:g}")

        # -- derived, 16 anchors: ratio varies across the box -----------------
        corners = t.anchor_plan(16)
        assert len(corners) == 16, f"expected 16 corners, got {len(corners)}"
        phi_lo = min(c["phi"] for c in corners)
        phi_hi = max(c["phi"] for c in corners)
        for c in corners:
            base = t.lookup({**c, "fuel": "R32"}).measured_energy_mj
            k = 2.0 if c["phi"] == phi_lo else 4.0
            t.record_measurement({**c, "fuel": "R134A"}, energy_mj=base * k, save=False)
        t.save()

        corner0 = corners[0]
        def at(phi):
            return t.lookup({**corner0, "phi": phi, "fuel": "R134A"})

        _approx(at(phi_lo).ratio, 2.0, tol=1e-6)
        _approx(at(phi_hi).ratio, 4.0, tol=1e-6)
        mid_k = at((phi_lo + phi_hi) / 2)
        assert mid_k.method == "quadrilinear", \
            f"16 corner anchors should interpolate quadrilinearly, got {mid_k.method}"
        _approx(mid_k.ratio, (2.0 * 4.0) ** 0.5, tol=1e-6)   # geometric, not 3.0
        assert mid_k.anchor_count == 16
        print(f"OK  16-anchor derived: k goes 2 -> {mid_k.ratio:.4g} -> 4 "
              f"({mid_k.method}, geometric)")

        # 16 anchors that all agree must reproduce the 1-anchor behaviour
        for c in corners:
            base = t.lookup({**c, "fuel": "R32"}).measured_energy_mj
            t.record_measurement({**c, "fuel": "R143A"}, energy_mj=base * 3.0, save=False)
        t.save()
        for phi in (phi_lo, (phi_lo + phi_hi) / 2, phi_hi):
            _approx(t.lookup({**corner0, "phi": phi, "fuel": "R143A"}).ratio, 3.0, tol=1e-6)
        print("OK  16 equal anchors degenerate exactly to the 1-anchor rescale")

        # -- blends -----------------------------------------------------------
        key = canonical_fuel_key({"R32": 0.5, "R125": 0.5})
        b = t.lookup({**STD, "fuel": key})
        a1 = t.lookup({**STD, "fuel": "R32"}).measured_energy_mj
        a2 = t.lookup({**STD, "fuel": "R125"}).measured_energy_mj
        assert b.path == "blend"
        _approx(b.measured_energy_mj, (a1 + a2) / 2)
        assert b.factor_transform == t.factor_transform, \
            "a blend is a transformed value and must carry the transform factor"

        # an uneven blend leans toward the heavier component
        key2 = canonical_fuel_key({"R32": 0.25, "R125": 0.75})
        b2 = t.lookup({**STD, "fuel": key2})
        _approx(b2.measured_energy_mj, a1 * 0.25 + a2 * 0.75)
        print(f"OK  blends mix by mole fraction ({b.measured_energy_mj:g} at 50/50, "
              f"{b2.measured_energy_mj:g} at 25/75) and carry the transform factor")

        # -- factors are applied at lookup, never stored ----------------------
        before = [r.energy_mj for r in t.records]
        t.meta["safety_factor_reference"] = 4.0
        after = t.lookup({**STD, "fuel": "METHANE"})
        _approx(after.energy_mj, after.measured_energy_mj * 4.0)
        assert [r.energy_mj for r in t.records] == before, \
            "changing a factor must not rewrite stored measurements"
        t.meta["safety_factor_reference"] = 2.0

        # out-of-range factors are reported, not silently accepted
        t.meta["safety_factor_transform"] = 500.0
        assert t.factor_warnings(), "a factor outside its range should warn"
        t.meta["safety_factor_transform"] = 20.0
        assert not t.factor_warnings()
        print("OK  factors apply at lookup only; out-of-range values warn")

        # -- unknown fuel -> default, unmultiplied ----------------------------
        nod = t.lookup({**STD, "fuel": "NOSUCHFUEL"})
        assert nod.path == "default" and not nod.has_data
        _approx(nod.energy_mj, float(t.meta["default_energy_mj"]))
        assert nod.measured_energy_mj is None
        print("OK  unknown fuel returns the unmultiplied default")

        # -- setpoint solver --------------------------------------------------
        for target in [0.05, 0.3, 5.0, 500.0, energy_mj(0.01, 10.0)]:
            sp = t.recommend_setpoint(target)
            assert sp.feasible and sp.delivered_energy_mj >= target - 1e-9
            assert sp.voltage_kv <= t.voltage_max_kv + 1e-9
        assert not t.recommend_setpoint(energy_mj(1.0, 15.0) * 2).feasible
        print("OK  setpoint solver rounds up and flags infeasible targets")

        # -- test plans -------------------------------------------------------
        plan = t.reference_plan()
        levels_n = [len(v) for v in t._grid_levels().values()]
        expected = 1
        for n in levels_n:
            expected *= n
        assert len(plan) == expected, f"grid plan should be {expected}, got {len(plan)}"
        assert len(t.anchor_plan(1)) == 1
        # a fully-seeded reference has nothing outstanding...
        assert not t.missing_conditions(hc, plan), \
            "the seeded reference grid should be complete"
        assert not t.missing_conditions("R134A", t.anchor_plan(16)), \
            "R134A was given every corner"
        # ...an untested fuel needs the whole plan. ETHANE is in the gamma table
        # but deliberately has no records; don't use a fuel the shipped config
        # might carry sample data for.
        untested = "ETHANE"
        assert not [r for r in t.records if r.conditions.get("fuel") == untested], \
            f"{untested} was supposed to have no records"
        assert len(t.missing_conditions(untested, plan)) == len(plan)
        # ...and a 1-anchor fuel has its anchor but none of the 16 corners.
        # The two strategies are ALTERNATIVES, not nested: standard conditions
        # sit mid-range on phi (1.0, between the 0.7/1.3 corners), so upgrading
        # a 1-anchor fuel to 16 anchors means 16 more tests, not 15.
        assert not t.missing_conditions("R125", t.anchor_plan(1))
        std_is_corner = any(
            all(abs(c[a] - t.standard_conditions[a]) < 1e-9 for a in c)
            for c in t.anchor_plan(16))
        assert not std_is_corner, \
            "standard conditions unexpectedly coincide with a box corner"
        assert len(t.missing_conditions("R125", t.anchor_plan(16))) == 16
        print(f"OK  test plans: {len(plan)}-node reference sweep complete; "
              f"1-anchor and 16-anchor plans are disjoint (16 more tests to upgrade)")

    # -- storage: shots, CSV, concurrency, stale guard -----------------------
    with tempfile.TemporaryDirectory() as d:
        t = _fresh(d)
        rec = t.record_measurement(
            {**STD, "fuel": "R125", "total_pressure_torr": 640.0}, energy_mj=0.21,
            shots=[Shot(0.10, False), Shot(0.15, False), Shot(0.21, True)])
        assert rec.n_shots == 3 and len(rec.ignited_shots) == 1
        back = IgnitionEnergyTable.load(t.path)
        got = [r for r in back.records if r.n_shots == 3][0]
        assert [s.ignited for s in got.shots] == [False, False, True]
        assert all(r.n_shots == 0 for r in back.records if r.source == "original"), \
            "records predating shot logs must still load"

        recs_csv = Path(d) / "recs.csv"
        back.gamma_table = t.gamma_table
        back.export_csv(recs_csv)
        lines = recs_csv.read_text().splitlines()
        assert len(lines) == len(back.records) + 1
        assert "role" in lines[0] and "target_energy_mj" in lines[0]
        shots_csv = Path(d) / "shots.csv"
        back.export_shots_csv(shots_csv)
        assert len(shots_csv.read_text().splitlines()) == \
            sum(r.n_shots for r in back.records) + 1
        print("OK  shot logs round-trip; CSV exports flatten records and shots")

        fired = []
        t.add_listener(lambda: fired.append(1))
        t.record_measurement({**STD, "fuel": "R125", "phi": 1.1}, energy_mj=0.5)
        assert len(fired) == 1
        t.delete_records([len(t.records) - 1])
        assert len(fired) == 2
        assert not t.path.with_name(t.path.name + ".tmp").exists(), \
            "atomic save left a .tmp behind"

        start = len(t.records)
        def writer(k):
            for i in range(10):
                t.record_measurement({**STD, "fuel": "R125", "phi": 1.0 + k + i / 100},
                                     energy_mj=0.1 + i / 100, save=False)
        threads = [threading.Thread(target=writer, args=(k,)) for k in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert len(t.records) == start + 40, "concurrent appends lost records"

        snap_records, snap_caps = t.snapshot()
        rev = t.revision
        t.record_measurement({**STD, "fuel": "R125", "phi": 1.9}, energy_mj=9.99)
        try:
            t.replace_all(records=snap_records, capacitors=snap_caps, expect_revision=rev)
        except StaleTableError:
            pass
        else:
            raise AssertionError("a stale edit should have been refused")
        assert any(r.energy_mj == 9.99 for r in t.records), \
            "the measurement was clobbered by a stale edit"
        print("OK  listeners, atomic save, 40 concurrent appends, stale-edit guard")

    print("\nOK -- ignition-energy model verified "
          "(reference / derived / blend, stacked safety factors, storage).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
