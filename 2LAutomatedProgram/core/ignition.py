"""Ignition-energy lookup table + capacitor/voltage setpoint solver.

WHAT THIS IS
------------
Each test condition -- (fuel, equivalence ratio phi, total pressure, oxidizer O2
fraction, water fraction) -- has a desired ignition energy. We deliver that
energy with a capacitor discharge: coarse control by swapping the capacitor,
fine control by the charge voltage (<= 15 kV):

    E[mJ] = 500 * C[uF] * V[kV]^2        (i.e. 0.5*C*V^2 in J, x1000)

This module owns:
  * IgnitionEnergyTable  -- the lookup table (config/ignition_energy.json), with
                            provenance ('original' seed vs 'empirical' measured)
                            and timestamps on measured rows.
  * .lookup(...)          -- returns a target energy for a condition, INTERPOLATED
                            (and EXTRAPOLATED) from the table and ROUNDED UP, so we
                            never under-energize. Reports how it got the value.
  * .recommend_setpoint() -- turns a target energy into a (capacitor, voltage)
                            pair whose DELIVERED energy is >= the target (round up).
  * .record_measurement() -- the write path the FUTURE minimum-ignition test calls
                            to save a measured point (source='empirical', timestamped).

WHAT IS NOT HERE YET (future integration)
-----------------------------------------
The minimum-ignition-energy (MIE) TEST itself is not implemented. When it is, it
should, for each condition it characterises, call:

    table.record_measurement(conditions, energy_mj=<measured MIE>, note=<how>)

which appends an 'empirical', timestamped record and saves. Subsequent sweeps
that query near that condition will then interpolate from the measured value
instead of the seeded placeholder. The equivalence-sweep read path
(gui/sweep_builder_panel.py) is already wired to .lookup()/.recommend_setpoint();
nothing there needs to change when real data lands.

The interpolation (inverse-distance weighting over phi/pressure among records
matching fuel + oxidizer) is intentionally simple and isolated in
_interpolate() -- swap it for something fancier (bilinear on a regular grid,
kriging, ...) without touching callers. The ROUND-UP safety guarantee lives in
recommend_setpoint (delivered energy >= target) and does not depend on the
interpolation method.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

_TABLE_PATH = Path(__file__).resolve().parent.parent / "config" / "ignition_energy.json"

# Condition axes. 'fuel' is a canonical string key (see canonical_fuel_key).
_CONTINUOUS = ("phi", "total_pressure_torr")
_CATEGORICAL_TOL = {"x_o2_ox": "x_o2_match_tol", "x_h2o_ox": "x_h2o_match_tol"}


def energy_mj(capacitance_uf: float, voltage_kv: float) -> float:
    """Stored capacitor energy in mJ: 0.5*C*V^2 (J) x1000."""
    return 500.0 * capacitance_uf * voltage_kv ** 2


def voltage_for_energy_kv(capacitance_uf: float, target_energy_mj: float) -> float:
    """Charge voltage (kV) to store target_energy_mj on capacitance_uf."""
    if capacitance_uf <= 0:
        raise ValueError("Capacitance must be > 0.")
    return math.sqrt(target_energy_mj / (500.0 * capacitance_uf))


def canonical_fuel_key(fuel_fractions: dict) -> str:
    """Stable key for a fuel or fuel blend. Single fuel -> its name; blend ->
    'A:0.600+B:0.400' (sorted). Fractions of the same fuel are summed.

    This is the STORAGE format. It is not used for matching -- see
    parse_fuel_key / composition_distance, which treat composition as a
    continuous axis so a 0.601/0.399 blend is near a 0.600/0.400 record rather
    than a different fuel entirely."""
    combined = {}
    for name, frac in fuel_fractions.items():
        if frac > 0:
            combined[name] = combined.get(name, 0.0) + float(frac)
    items = sorted(combined.items())
    if not items:
        raise ValueError("No fuel provided for the ignition-energy key.")
    if len(items) == 1:
        return items[0][0]
    return "+".join(f"{n}:{x:.3f}" for n, x in items)


def parse_fuel_key(key: str) -> dict:
    """Inverse of canonical_fuel_key: 'A:0.6+B:0.4' -> {'A': 0.6, 'B': 0.4}.

    A bare name is the pure fuel, {'NAME': 1.0}. Normalizes so the fractions
    sum to 1, which makes a pure component and a blend directly comparable as
    points in composition space."""
    key = (key or "").strip()
    if not key:
        return {}
    out = {}
    for part in key.split("+"):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            name, _, frac = part.rpartition(":")
            try:
                out[name.strip()] = out.get(name.strip(), 0.0) + float(frac)
            except ValueError:
                out[part] = out.get(part, 0.0) + 1.0     # malformed -> treat as pure
        else:
            out[part] = out.get(part, 0.0) + 1.0
    total = sum(out.values())
    if total > 0:
        out = {n: v / total for n, v in out.items()}
    return out


def composition_distance(a: dict, b: dict) -> float:
    """Euclidean distance between two normalized compositions.

    Pure METHANE vs pure PROPANE is sqrt(2) ~ 1.414 (the maximum for two
    components); a 60/40 blend sits between them. This is what lets pure-
    component records inform a blend, and what makes neighbouring blend ratios
    neighbours instead of unrelated keys."""
    names = set(a) | set(b)
    return math.sqrt(sum((a.get(n, 0.0) - b.get(n, 0.0)) ** 2 for n in names))


def _round_up(value: float, increment: float) -> float:
    if increment <= 0:
        return value
    return math.ceil(value / increment - 1e-9) * increment


class StaleTableError(RuntimeError):
    """An edit was built against a table revision that has since changed."""


@dataclass
class Capacitor:
    id: str
    capacitance_uf: float
    note: str = ""


@dataclass
class Shot:
    """One firing during an MIE bracketing run.

    Kept because the derived MIE is one number squeezed out of several shots --
    if the derivation rule ever changes, the shots let it be recomputed instead
    of re-tested. Storage is cheap; a firing on the rig is not."""
    energy_mj: float
    ignited: bool
    timestamp: str = None
    note: str = ""

    def as_dict(self):
        return {"energy_mj": self.energy_mj, "ignited": self.ignited,
                "timestamp": self.timestamp, "note": self.note}

    @classmethod
    def from_dict(cls, d):
        return cls(energy_mj=float(d.get("energy_mj", 0.0)),
                   ignited=bool(d.get("ignited", False)),
                   timestamp=d.get("timestamp"), note=d.get("note", ""))


@dataclass
class IgnitionRecord:
    """One characterised condition.

    energy_mj is the MEASURED ignition energy -- the raw datum. It is NOT the
    energy to apply: the safety factor (meta.safety_factor, x2 by default) is
    applied at lookup, so changing the factor never means re-measuring. See
    IgnitionEnergyTable.lookup.
    """
    conditions: dict          # {fuel, phi, total_pressure_torr, x_o2_ox, x_h2o_ox}
    energy_mj: float          # measured ignition energy, pre-safety-factor
    source: str = "original"  # 'original' (seed) | 'empirical' (measured)
    timestamp: str = None      # ISO-8601 on empirical rows
    note: str = ""
    shots: list = field(default_factory=list)   # [Shot] -- the bracketing run

    @property
    def n_shots(self):
        return len(self.shots)

    @property
    def ignited_shots(self):
        return [s for s in self.shots if s.ignited]


@dataclass
class LookupResult:
    """What to charge the bank to, and where the number came from.

    energy_mj is the TARGET (what to deliver) -- i.e. the interpolated measured
    energy times the safety factor. measured_energy_mj is that interpolated
    measurement before the factor. Callers that drive hardware want energy_mj;
    the GUI shows both so the factor is never invisible."""
    energy_mj: float                 # target = measured x safety_factor
    method: str               # 'exact' | 'interpolated' | 'extrapolated' | 'default'
    provenance: str           # e.g. 'empirical (interpolated)', 'original (exact)', 'default (no data)'
    contributing: list = field(default_factory=list)   # IgnitionRecords used
    measured_energy_mj: float = None   # pre-safety-factor
    safety_factor: float = 1.0

    @property
    def has_data(self) -> bool:
        return self.method != "default"


@dataclass
class Setpoint:
    target_energy_mj: float
    capacitor: Capacitor
    voltage_kv: float
    delivered_energy_mj: float
    feasible: bool
    note: str = ""


class IgnitionEnergyTable:
    """The condition -> ignition-energy map.

    THREAD SAFETY. This object is shared: the GUI reads it to populate the
    Ignition Energy tab and the sweep preview, while the engine's worker thread
    may append a measurement mid-run (the future MIE test). Every mutation and
    every save is therefore taken under a lock, and save() is atomic (write to a
    temp file, then os.replace) so a crash or a concurrent read can never see a
    half-written table -- this file is accumulated measurement data, not a cache
    that can be regenerated.
    """

    def __init__(self, meta: dict, capacitors: list, records: list, path: Path = None):
        self.meta = meta
        self.capacitors = capacitors
        self.records = records
        self.path = path
        self._lock = threading.RLock()
        self._listeners = []
        # Bumped on every mutation. An editor that loaded at revision N can
        # detect that someone else (a procedure step recording a measurement)
        # changed the table underneath it, and refuse to overwrite -- see
        # replace_all(expect_revision=...).
        self._revision = 0

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    # -- change notification -------------------------------------------------
    def add_listener(self, callback):
        """Register callback() to fire after any change to records/capacitors.

        This is what lets a measurement recorded by a procedure step show up in
        the GUI without a reload. Callbacks may arrive on the ENGINE THREAD, so
        a Qt listener must marshal to the GUI thread (the panel uses a signal)."""
        self._listeners.append(callback)
        return callback

    def remove_listener(self, callback):
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _notify(self):
        with self._lock:
            self._revision += 1
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                logger.exception("Ignition-table listener raised; continuing.")

    # -- load / save ---------------------------------------------------------
    @classmethod
    def load(cls, path=_TABLE_PATH) -> "IgnitionEnergyTable":
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        caps = [Capacitor(id=c["id"], capacitance_uf=float(c["capacitance_uf"]),
                          note=c.get("note", ""))
                for c in data.get("capacitors", [])]
        # `shots` is optional -- records written before the shot log existed
        # simply have none, which is different from "a test with zero shots"
        # only in that we can't re-derive their MIE. Nothing else changes.
        recs = [IgnitionRecord(conditions=r["conditions"], energy_mj=float(r["energy_mj"]),
                               source=r.get("source", "original"),
                               timestamp=r.get("timestamp"), note=r.get("note", ""),
                               shots=[Shot.from_dict(s) for s in (r.get("shots") or [])])
                for r in data.get("records", [])]
        return cls(meta=data.get("meta", {}), capacitors=caps, records=recs, path=path)

    def save(self, path=None):
        """Atomically write the table. See the class docstring on why."""
        with self._lock:
            path = Path(path or self.path)
            data = {
                "meta": self.meta,
                "capacitors": [{"id": c.id, "capacitance_uf": c.capacitance_uf, "note": c.note}
                               for c in self.capacitors],
                "records": [{"conditions": r.conditions, "energy_mj": r.energy_mj,
                             "source": r.source, "timestamp": r.timestamp,
                             "note": r.note,
                             **({"shots": [s.as_dict() for s in r.shots]} if r.shots else {})}
                            for r in self.records],
            }
            payload = json.dumps(data, indent=2)

        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)     # atomic on Windows and POSIX
        return path

    # -- meta helpers --------------------------------------------------------
    def _m(self, key, default):
        return self.meta.get(key, default)

    @property
    def voltage_max_kv(self):
        return float(self._m("voltage_max_kv", 15.0))

    @property
    def safety_factor(self) -> float:
        """Multiplier from MEASURED ignition energy to the energy actually
        applied. The lab's rule is "whatever ignited it, times two".

        Applied at LOOKUP, never at record time, so records stay raw
        measurements and changing this number never means re-testing."""
        return float(self._m("safety_factor", 2.0))

    # -- lookup --------------------------------------------------------------
    def lookup(self, conditions: dict) -> LookupResult:
        """Target ignition energy (mJ) for a condition, interpolated + rounded up.

        conditions: {fuel, phi, total_pressure_torr, x_o2_ox, x_h2o_ox}. fuel must
        be a canonical_fuel_key. Returns a LookupResult carrying how the value was
        obtained and which records contributed (with their provenance)."""
        factor = self.safety_factor
        matched = self._matching_records(conditions)
        if not matched:
            default = float(self._m("default_energy_mj", 1.0))
            return LookupResult(
                energy_mj=default,          # the default is already a target
                method="default",
                provenance="default (no matching data)",
                contributing=[],
                measured_energy_mj=None,
                safety_factor=factor)

        energy, method, contributing = _interpolate(
            matched, conditions["phi"], conditions["total_pressure_torr"],
            parse_fuel_key(conditions.get("fuel", "")),
            phi_scale=float(self._m("phi_scale", 1.0)),
            pressure_scale=float(self._m("pressure_scale_torr", 100.0)),
            composition_scale=float(self._m("composition_scale", 0.25)))

        # Records hold MEASURED ignition energy; the applied target is that
        # times the safety factor. Interpolate first, then scale -- the scaling
        # is linear so the order doesn't change the number, but doing it here
        # keeps `measured_energy_mj` meaningful for display.
        measured = energy
        target = _round_up(energy * factor, float(self._m("energy_round_up_mj", 0.0)))
        return LookupResult(energy_mj=target, method=method,
                            provenance=_provenance(contributing, method),
                            contributing=contributing,
                            measured_energy_mj=measured,
                            safety_factor=factor)

    def _matching_records(self, conditions):
        """Records eligible to inform this query.

        FUEL MATCHING IS BY COMPONENT SET, NOT BY KEY STRING. A record is
        eligible if its components are a subset of the query's, so a
        METHANE/PROPANE blend draws on pure-METHANE records, pure-PROPANE
        records, and any other METHANE/PROPANE ratio -- the pure components are
        the endpoints of the composition axis. A record containing a fuel the
        query doesn't have is excluded: ETHANE data says nothing about a
        methane/propane blend.

        Oxidizer axes stay categorical (matched within a tolerance); only
        composition, phi and pressure are interpolated over."""
        query_comp = parse_fuel_key(conditions.get("fuel", ""))
        query_names = set(query_comp)
        out = []
        for r in self.records:
            rc = r.conditions
            rec_names = set(parse_fuel_key(rc.get("fuel", "")))
            if not rec_names or not rec_names.issubset(query_names):
                continue
            ok = True
            for axis, tol_key in _CATEGORICAL_TOL.items():
                tol = float(self._m(tol_key, 0.02))
                if abs(float(rc.get(axis, 0.0)) - float(conditions.get(axis, 0.0))) > tol:
                    ok = False
                    break
            if ok:
                out.append(r)
        return out

    # -- setpoint solver -----------------------------------------------------
    def recommend_setpoint(self, target_energy_mj: float) -> Setpoint:
        """Pick a capacitor + charge voltage whose DELIVERED energy is >= target
        (round up), preferring the highest usable voltage (best fine resolution).

        Coarse control is a manual capacitor swap, so this is advisory: it tells
        the operator which bank + voltage to use. If the target exceeds the whole
        bank at max voltage, returns the best effort with feasible=False."""
        v_max = self.voltage_max_kv
        v_res = float(self._m("voltage_resolution_kv", 0.01))
        if target_energy_mj <= 0 or not self.capacitors:
            cap = self.capacitors[0] if self.capacitors else Capacitor("none", 1.0)
            return Setpoint(target_energy_mj, cap, 0.0, 0.0,
                            feasible=(target_energy_mj <= 0),
                            note="No energy required." if target_energy_mj <= 0
                                 else "No capacitors configured.")

        # A capacitor can reach the target within v_max iff 500*C*v_max^2 >= E.
        feasible_caps = [c for c in self.capacitors
                         if energy_mj(c.capacitance_uf, v_max) >= target_energy_mj]
        if feasible_caps:
            # smallest feasible C -> highest voltage -> best resolution
            cap = min(feasible_caps, key=lambda c: c.capacitance_uf)
            v = voltage_for_energy_kv(cap.capacitance_uf, target_energy_mj)
            v = min(_round_up(v, v_res), v_max)      # round up, then clamp
            return Setpoint(target_energy_mj, cap, v,
                            energy_mj(cap.capacitance_uf, v), feasible=True)

        # target exceeds the bank: best effort on the largest capacitor at v_max
        cap = max(self.capacitors, key=lambda c: c.capacitance_uf)
        delivered = energy_mj(cap.capacitance_uf, v_max)
        return Setpoint(target_energy_mj, cap, v_max, delivered, feasible=False,
                        note=f"Target {target_energy_mj:.3g} mJ exceeds the bank "
                             f"(max {delivered:.3g} mJ at {v_max} kV on "
                             f"{cap.capacitance_uf} uF). Add a larger capacitor.")

    # -- write path ----------------------------------------------------------
    def record_measurement(self, conditions: dict, energy_mj: float, *,
                           timestamp: str = None, note: str = "", save: bool = True,
                           shots=None):
        """Append a measured ('empirical') ignition-energy point and (by default)
        save to disk.

        THIS IS THE MIE INTEGRATION POINT. The minimum-ignition test, once it
        exists, calls exactly this for each condition it characterises:

            ctx.ignition_table.record_measurement(
                {"fuel": canonical_fuel_key({...}), "phi": ...,
                 "total_pressure_torr": ..., "x_o2_ox": ..., "x_h2o_ox": ...},
                energy_mj=<measured MIE>,
                note="MIE bracketing, 5 shots, go/no-go by DPT")

        The table reaches procedure code through the RunContext, and listeners
        fire so the GUI updates without a reload. Nothing else needs changing
        when the test lands -- the read path (sweeps) already interpolates over
        whatever is here.

        conditions: {fuel, phi, total_pressure_torr, x_o2_ox, x_h2o_ox} -- fuel a
        canonical_fuel_key. timestamp defaults to now (ISO-8601). Returns the new
        IgnitionRecord. Seed rows are never modified, so provenance (what was
        seeded vs measured, and when) is always recoverable."""
        rec = IgnitionRecord(
            conditions=dict(conditions), energy_mj=float(energy_mj),
            source="empirical",
            timestamp=timestamp or datetime.datetime.now().isoformat(timespec="seconds"),
            note=note,
            shots=list(shots or []))
        with self._lock:
            self.records.append(rec)
        if save:
            self.save()
        self._notify()
        logger.info("Recorded empirical ignition energy: %s -> %.4g mJ",
                    conditions, energy_mj)
        return rec

    # -- editing (Ignition Energy tab) ---------------------------------------
    def replace_all(self, records=None, capacitors=None, *, save=True,
                    expect_revision=None):
        """Swap in a whole edited set from the GUI grid.

        Wholesale replacement rather than per-cell mutation, because the editor
        works against a snapshot -- committing it is one step.

        THE HAZARD that makes `expect_revision` necessary: the editor's snapshot
        goes stale the moment a procedure step records a measurement. Saving a
        stale snapshot would delete that measurement with no trace -- and
        measurements are irreplaceable bench data, unlike the edit being saved.
        Pass the revision the snapshot was taken at and this raises
        StaleTableError instead of clobbering; pass None to force."""
        with self._lock:
            if expect_revision is not None and expect_revision != self._revision:
                raise StaleTableError(
                    f"The ignition table changed since you started editing "
                    f"(revision {expect_revision} -> {self._revision}). Saving now "
                    f"would discard whatever was recorded in the meantime.")
            if records is not None:
                self.records = list(records)
            if capacitors is not None:
                self.capacitors = list(capacitors)
        if save:
            self.save()
        self._notify()

    def delete_records(self, indices, *, save=True):
        """Remove records by index. Returns how many were removed."""
        with self._lock:
            keep = [r for i, r in enumerate(self.records) if i not in set(indices)]
            removed = len(self.records) - len(keep)
            self.records = keep
        if save:
            self.save()
        self._notify()
        return removed

    def snapshot(self):
        """A consistent (records, capacitors) copy for the GUI to edit against."""
        with self._lock:
            return list(self.records), list(self.capacitors)

    # -- export --------------------------------------------------------------
    CSV_COLUMNS = ["fuel", "phi", "total_pressure_torr", "x_o2_ox", "x_h2o_ox",
                   "measured_energy_mj", "target_energy_mj", "source", "timestamp",
                   "n_shots", "note"]

    def export_csv(self, path):
        """Flatten the records to CSV for external analysis.

        JSON is the source of truth (it nests the shot logs); this is the shape
        you actually want in a plotting script or spreadsheet at 1000 points.
        Both the measured energy and the safety-factored target are written, so
        the factor is explicit in the export rather than implied."""
        import csv as _csv
        path = Path(path)
        factor = self.safety_factor
        with self._lock:
            records = list(self.records)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = _csv.writer(f)
            w.writerow(self.CSV_COLUMNS)
            for r in records:
                c = r.conditions
                w.writerow([
                    c.get("fuel", ""), c.get("phi", ""), c.get("total_pressure_torr", ""),
                    c.get("x_o2_ox", ""), c.get("x_h2o_ox", ""),
                    r.energy_mj, r.energy_mj * factor,
                    r.source, r.timestamp or "", r.n_shots, r.note or "",
                ])
        return path

    def export_shots_csv(self, path):
        """One row per SHOT, joined to its condition -- the raw firing log."""
        import csv as _csv
        path = Path(path)
        with self._lock:
            records = list(self.records)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = _csv.writer(f)
            w.writerow(["fuel", "phi", "total_pressure_torr", "x_o2_ox", "x_h2o_ox",
                        "shot_energy_mj", "ignited", "shot_timestamp", "shot_note"])
            for r in records:
                c = r.conditions
                for s in r.shots:
                    w.writerow([c.get("fuel", ""), c.get("phi", ""),
                                c.get("total_pressure_torr", ""), c.get("x_o2_ox", ""),
                                c.get("x_h2o_ox", ""),
                                s.energy_mj, s.ignited, s.timestamp or "", s.note or ""])
        return path

    # -- coverage ------------------------------------------------------------
    def fuels(self):
        """Distinct fuel keys present, sorted -- what the map actually covers."""
        with self._lock:
            return sorted({r.conditions.get("fuel", "") for r in self.records})

    def condition_groups(self):
        """[(fuel, x_o2_ox, x_h2o_ox)] present, sorted.

        Each is one selectable phi-vs-pressure surface on the coverage map --
        the unit you actually browse at 1000 records, since you never look at
        every fuel at once."""
        with self._lock:
            seen = {(r.conditions.get("fuel", ""),
                     round(float(r.conditions.get("x_o2_ox", 0.0)), 4),
                     round(float(r.conditions.get("x_h2o_ox", 0.0)), 4))
                    for r in self.records}
        return sorted(seen)

    def records_in_group(self, fuel, x_o2_ox, x_h2o_ox, *, tol=1e-4):
        with self._lock:
            return [r for r in self.records
                    if r.conditions.get("fuel") == fuel
                    and abs(float(r.conditions.get("x_o2_ox", 0.0)) - x_o2_ox) <= tol
                    and abs(float(r.conditions.get("x_h2o_ox", 0.0)) - x_h2o_ox) <= tol]

    def coverage(self):
        """{fuel: (n_records, n_empirical)} -- how much of the map is measured
        rather than seeded. This is the "how far along am I" number."""
        out = {}
        with self._lock:
            for r in self.records:
                fuel = r.conditions.get("fuel", "")
                total, emp = out.get(fuel, (0, 0))
                out[fuel] = (total + 1, emp + (1 if r.source == "empirical" else 0))
        return out


# ---------------------------------------------------------------------------
# Interpolation (isolated so it can be replaced without touching callers).
# ---------------------------------------------------------------------------
def _interpolate(records, phi, pressure, composition, *,
                 phi_scale, pressure_scale, composition_scale):
    """Inverse-distance-weighted energy over eligible records. Returns
    (energy_mj, method, contributing_records).

    THREE continuous axes, each normalized by its own scale so they're
    commensurable: equivalence ratio, total pressure, and BLEND COMPOSITION.
    Composition is what makes a 60/40 blend a near neighbour of a 61/39 record
    (and a more distant neighbour of the pure components) instead of an
    unrelated key -- see composition_distance.

    composition_scale is the composition distance considered "as different as"
    one phi unit. The default (0.25) means swapping a quarter of the blend
    weighs about like moving phi by 1.0. Pure-vs-pure distance is sqrt(2), so
    pure endpoints stay well separated but still contribute.

    method is 'exact' (query coincides with a record on all three axes),
    'interpolated' (inside the bounding box) or 'extrapolated' (outside it).
    The safety round-up that guarantees we never under-energize is applied by
    the caller / recommend_setpoint, NOT here -- this is a best estimate."""
    def dist2(rc):
        d_comp = composition_distance(composition, parse_fuel_key(rc.get("fuel", "")))
        return (((phi - rc["phi"]) / phi_scale) ** 2
                + ((pressure - rc["total_pressure_torr"]) / pressure_scale) ** 2
                + (d_comp / composition_scale) ** 2)

    # exact / coincident
    for r in records:
        if dist2(r.conditions) < 1e-12:
            return r.energy_mj, "exact", [r]

    weights = [(1.0 / dist2(r.conditions), r) for r in records]
    wsum = sum(w for w, _ in weights)
    energy = sum(w * r.energy_mj for w, r in weights) / wsum

    phis = [r.conditions["phi"] for r in records]
    press = [r.conditions["total_pressure_torr"] for r in records]
    inside = (min(phis) <= phi <= max(phis)) and (min(press) <= pressure <= max(press))
    # A blend outside the convex range of the recorded compositions is an
    # extrapolation even when phi/pressure are bracketed -- say so, because
    # composition extrapolation is the shakiest of the three.
    comp_dists = [composition_distance(composition, parse_fuel_key(r.conditions.get("fuel", "")))
                  for r in records]
    if min(comp_dists) > composition_scale:
        inside = False
    method = "interpolated" if inside else "extrapolated"
    contributing = [r for _, r in sorted(weights, key=lambda wr: -wr[0])]
    return energy, method, contributing


def _provenance(contributing, method):
    if not contributing:
        return f"default ({method})"
    sources = {r.source for r in contributing}
    if sources == {"empirical"}:
        base = "empirical"
    elif sources == {"original"}:
        base = "original"
    else:
        base = "mixed original+empirical"
    return f"{base} ({method})"
