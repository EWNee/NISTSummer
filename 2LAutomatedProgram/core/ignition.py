"""Ignition-energy table: storage, resolution, and the capacitor/voltage solver.

WHAT THIS IS
------------
Every test condition -- (fuel, phi, total pressure, oxidizer O2 fraction, water
fraction) -- needs an ignition energy. We deliver it with a capacitor discharge:
coarse control by swapping the capacitor, fine by charge voltage (<= 15 kV):

    E[mJ] = 500 * C[uF] * V[kV]^2        (i.e. 0.5*C*V^2 in J, x1000)

HOW A FUEL'S ENERGY IS RESOLVED
-------------------------------
Not every fuel is characterised the same way, and the resolution path matters
more than the number when judging how far to trust it:

  * REFERENCE fuels (one hydrocarbon, one fluorinated) are swept as a full
    factorial grid over all four axes. Their energy comes straight off that
    measured 4-D space.
  * DERIVED fuels get 1 anchor (standard conditions) or 16 (the box corners).
    Their space is the reference space multiplied by a ratio field fitted to
    those anchors -- a rescale at 1 anchor, a varying warp at 16.
  * BLENDS need no testing: each component resolves on its own and the results
    are mixed by mole fraction.

The interpolation lives in core/mie_model.py. THIS module owns storage,
classification (which reference a fuel scales off), the safety factors, and the
setpoint solver.

TWO SAFETY FACTORS, STACKED
---------------------------
`safety_factor_reference` (1.2-5) covers the measured space and applies always.
`safety_factor_transform` (10-100) additionally covers warping that space onto a
fuel that wasn't densely tested, and applies to derived fuels and blends. Both
are applied AT LOOKUP: every stored energy_mj is a raw measurement, so changing
a factor never means re-testing. MIE has little effect on the experiment (which
runs up to ~1000x it), which is what makes factors this loose acceptable.

THE MIE TEST ITSELF IS NOT IMPLEMENTED. When it is, it calls
record_measurement(conditions, energy_mj=<measured>, shots=[...]) for each
condition it characterises -- see that method. The read path (sweeps) already
resolves through .lookup()/.recommend_setpoint() and needs no change.

The ROUND-UP guarantee (delivered energy >= target) lives in recommend_setpoint
and is independent of how the target was estimated.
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

from core import mie_model

logger = logging.getLogger(__name__)

_TABLE_PATH = Path(__file__).resolve().parent.parent / "config" / "ignition_energy.json"

# The four condition axes live in core/mie_model.AXES; all four are continuous
# and interpolated over. (They used to be two continuous + two matched within a
# tolerance, which the factorial sweep plan makes unnecessary.)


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

    Retained as a utility; the lookup no longer interpolates over composition.
    Blends are now resolved by evaluating each component on its own and mixing
    by mole fraction (see mie_model.blend), which needs no blend testing at
    all -- the old composition-distance interpolation required measured blend
    records to be useful and is superseded by the reference/derived model."""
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
    energy to apply: the safety factors are applied at lookup (and which ones
    apply depends on whether the fuel is a reference or derived), so changing a
    factor never means re-measuring. See IgnitionEnergyTable.lookup.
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
    """What to charge the bank to, and how that number was arrived at.

    energy_mj is the TARGET (what to deliver): the estimated MIE times whichever
    safety factors apply. measured_energy_mj is that estimate before any factor.
    Callers that drive hardware want energy_mj; the GUI shows the whole chain so
    no multiplier is invisible.

    `path` records HOW the fuel was resolved, which matters more than the number
    for judging how much to trust it:
        'reference'  -- straight off a densely-measured reference space
        'derived'    -- a reference space warped by a ratio field from anchors
        'blend'      -- mole-fraction combination of its components
        'default'    -- nothing matched; energy_mj is a placeholder
    """
    energy_mj: float                 # target, after factors
    method: str               # 'exact' | 'quadrilinear' | 'idw' | 'constant' | 'default'
    provenance: str           # human-readable summary of the whole chain
    contributing: list = field(default_factory=list)   # IgnitionRecords used
    measured_energy_mj: float = None   # estimated MIE, before factors
    safety_factor: float = 1.0         # the PRODUCT actually applied

    path: str = "default"              # reference | derived | blend | default
    reference_fuel: str = None         # which space it came from
    anchor_count: int = 0              # anchors behind a derived fuel's ratio field
    ratio: float = None                # k(x) for a derived fuel
    factor_reference: float = 1.0
    factor_transform: float = 1.0
    extrapolated: bool = False
    components: list = field(default_factory=list)   # per-component LookupResults (blend)

    @property
    def has_data(self) -> bool:
        return self.path != "default"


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

    def __init__(self, meta: dict, capacitors: list, records: list, path: Path = None,
                 references: dict = None, grid_axes: dict = None,
                 reference_overrides: dict = None, gamma_table=None):
        self.meta = meta
        self.capacitors = capacitors
        self.records = records
        self.path = path
        # {"hydrocarbon": <fuel>, "fluorinated": <fuel>} -- the densely-swept spaces.
        self.references = dict(references or {})
        # {axis: [levels]} -- the factorial grid a reference is swept over, and
        # (via its first/last levels) the 16-corner anchor box for derived fuels.
        self.grid_axes = dict(grid_axes or {})
        # {fuel: "hydrocarbon"|"fluorinated"} -- escape hatch when numF is wrong.
        self.reference_overrides = dict(reference_overrides or {})
        # Optional GammaTable, used to classify a fuel as fluorinated (numF > 0).
        self.gamma_table = gamma_table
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
        return cls(meta=data.get("meta", {}), capacitors=caps, records=recs, path=path,
                   references=data.get("references", {}),
                   grid_axes=data.get("grid_axes", {}),
                   reference_overrides=data.get("reference_overrides", {}))

    def save(self, path=None):
        """Atomically write the table. See the class docstring on why."""
        with self._lock:
            path = Path(path or self.path)
            data = {
                "meta": self.meta,
                "references": self.references,
                "reference_overrides": self.reference_overrides,
                "grid_axes": self.grid_axes,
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

    # -- safety factors ------------------------------------------------------
    # Two, and they STACK for anything that isn't a reference fuel. Both are
    # applied at LOOKUP so records stay raw measurements: changing either
    # never means re-testing.
    FACTOR_REFERENCE_RANGE = (1.2, 5.0)
    FACTOR_TRANSFORM_RANGE = (10.0, 100.0)

    @property
    def factor_reference(self) -> float:
        """Covers uncertainty in the measured reference space. Applies always."""
        return float(self._m("safety_factor_reference", 2.0))

    @property
    def factor_transform(self) -> float:
        """Additionally covers warping a reference space onto a fuel that was
        not densely tested. Applies to derived fuels and to blends."""
        return float(self._m("safety_factor_transform", 20.0))

    def factors_for(self, fuel: str):
        """(reference_factor, transform_factor) that a given fuel would receive.

        A reference fuel gets the reference factor alone; anything else -- a
        derived fuel or a blend -- also carries the transform factor. Exposed so
        displays can show a record's applied target without running a full
        lookup, and get the same answer the lookup would."""
        composition = parse_fuel_key(fuel)
        transformed = len(composition) > 1 or not (
            composition and self.is_reference(next(iter(composition))))
        return self.factor_reference, (self.factor_transform if transformed else 1.0)

    def total_factor_for(self, fuel: str) -> float:
        f_ref, f_tr = self.factors_for(fuel)
        return f_ref * f_tr

    def factor_warnings(self):
        """Factors outside their intended ranges, as human-readable strings.
        Not enforced -- the operator may have a reason -- but never silent."""
        out = []
        for name, value, (lo, hi) in (
                ("reference", self.factor_reference, self.FACTOR_REFERENCE_RANGE),
                ("transform", self.factor_transform, self.FACTOR_TRANSFORM_RANGE)):
            if not (lo <= value <= hi):
                out.append(f"{name} safety factor {value:g} is outside the "
                           f"intended {lo:g}-{hi:g} range")
        return out

    @property
    def standard_conditions(self) -> dict:
        return dict(self._m("standard_conditions",
                            {"phi": 1.0, "total_pressure_torr": 760.0,
                             "x_o2_ox": 0.21, "x_h2o_ox": 0.0}))

    # -- fuel classification -------------------------------------------------
    def reference_fuels(self):
        """{class: fuel} for the densely-swept spaces."""
        return dict(self.references)

    def is_reference(self, fuel: str) -> bool:
        return fuel in set(self.references.values())

    def fuel_class(self, fuel: str) -> str:
        """'fluorinated' if the fuel contains fluorine, else 'hydrocarbon'.

        Read from numF in the gamma table, with reference_overrides winning --
        the classification is a property of the molecule, so deriving it from
        the fuel data beats maintaining a second list that can drift."""
        if fuel in self.reference_overrides:
            return self.reference_overrides[fuel]
        for klass, ref in self.references.items():
            if ref == fuel:
                return klass
        num_f = None
        if self.gamma_table is not None:
            try:
                entry = self.gamma_table.get(fuel)
                num_f = getattr(entry, "numF", None) if entry else None
            except Exception:
                num_f = None
        if num_f is None:
            # No gamma entry: fall back to the name. Refrigerants are R-numbered.
            return "fluorinated" if fuel.upper().startswith("R") else "hydrocarbon"
        return "fluorinated" if float(num_f) > 0 else "hydrocarbon"

    def reference_for(self, fuel: str):
        """The reference fuel a derived fuel scales off, or None."""
        return self.references.get(self.fuel_class(fuel))

    # -- field construction --------------------------------------------------
    def _records_for(self, fuel: str):
        with self._lock:
            return [r for r in self.records if r.conditions.get("fuel") == fuel]

    def _points_for(self, fuel: str):
        return [mie_model.FieldPoint(coords=mie_model.coords_of(r.conditions),
                                     value=r.energy_mj, ref=r)
                for r in self._records_for(fuel)]

    def _grid_levels(self):
        return {axis: sorted(float(v) for v in levels)
                for axis, levels in self.grid_axes.items() if levels}

    def _evaluate_reference(self, fuel, x):
        """Raw (pre-factor) MIE from a reference space. Returns FieldResult."""
        points = self._points_for(fuel)
        if not points:
            return None
        return mie_model.evaluate(points, x, grid_levels=self._grid_levels())

    # -- lookup --------------------------------------------------------------
    def lookup(self, conditions: dict) -> LookupResult:
        """Target ignition energy (mJ) for a condition.

        Resolution depends on what the fuel is:
          * a REFERENCE fuel      -> straight off its measured 4-D space
          * a DERIVED fuel        -> reference space x a ratio field from anchors
          * a BLEND               -> mole-fraction mix of its components
        See core/mie_model.py for the interpolation itself.

        conditions: {fuel, phi, total_pressure_torr, x_o2_ox, x_h2o_ox}; fuel a
        canonical_fuel_key."""
        fuel_key = conditions.get("fuel", "")
        composition = parse_fuel_key(fuel_key)
        x = mie_model.coords_of(conditions)

        if not composition:
            return self._default_result()

        if len(composition) > 1:
            return self._lookup_blend(composition, conditions, x)

        fuel = next(iter(composition))
        raw = self._raw_for_fuel(fuel, x)
        if raw is None:
            return self._default_result()
        return self._finalize(raw, conditions)

    def _default_result(self):
        default = float(self._m("default_energy_mj", 1.0))
        return LookupResult(
            energy_mj=default,          # already a target; NOT multiplied
            method="default", path="default",
            provenance="default (no matching data)",
            contributing=[], measured_energy_mj=None,
            safety_factor=1.0)

    def make_evaluator(self, fuel):
        """Build a reusable evaluator for one (non-blend) fuel.

        All the per-fuel setup -- fetching the reference points, fitting the
        ratio field -- happens ONCE here rather than per query. That matters for
        plotting: drawing a model surface evaluates thousands of points, and
        refitting a 16-anchor ratio field at every one of them would make the
        Ignition Energy tab crawl.

        Returns callable(coords) -> dict of the pieces a LookupResult needs, or
        None if the fuel can't be resolved at all."""
        if self.is_reference(fuel):
            points = self._points_for(fuel)
            if not points:
                return None
            grid = self._grid_levels()
            index = mie_model.build_index(points)

            def eval_reference(x):
                res = mie_model.evaluate(points, x, grid_levels=grid, index=index)
                return {"energy": res.value, "method": res.method,
                        "extrapolated": res.extrapolated,
                        "contributing": [p.ref for p in res.contributing if p.ref],
                        "path": "reference", "reference_fuel": fuel,
                        "anchor_count": 0, "ratio": None}
            return eval_reference

        ref = self.reference_for(fuel)
        anchors = self._points_for(fuel)
        if not ref or not anchors:
            return None
        ref_points = self._points_for(ref)
        if not ref_points:
            return None
        grid = self._grid_levels()
        ref_index = mie_model.build_index(ref_points)

        def ref_at(coords):
            return mie_model.evaluate(ref_points, coords, grid_levels=grid,
                                      index=ref_index).value

        try:
            ratios = mie_model.ratio_field(anchors, ref_at)
        except ValueError as e:
            logger.warning("Could not build a ratio field for %s: %s", fuel, e)
            return None
        # The ratio field's grid is the ANCHOR box, not the reference grid: 16
        # corner anchors give 2 levels per axis, which is exactly one complete
        # cell and interpolates quadrilinearly. Handing it the reference's finer
        # levels would leave every interior cell missing corners and drop it to
        # IDW for no reason.
        ratio_grid = mie_model.levels_from_points(ratios)
        ratio_index = mie_model.build_index(ratios)
        contributing = [p.ref for p in ratios if p.ref]
        n_anchors = len(anchors)

        def eval_derived(x):
            # Ratios are multiplicative -> interpolate geometrically.
            k = mie_model.evaluate(ratios, x, grid_levels=ratio_grid,
                                   geometric=True, index=ratio_index)
            base = mie_model.evaluate(ref_points, x, grid_levels=grid,
                                      index=ref_index)
            return {"energy": base.value * k.value,
                    "method": k.method if n_anchors > 1 else "constant",
                    "extrapolated": base.extrapolated or k.extrapolated,
                    "contributing": contributing,
                    "path": "derived", "reference_fuel": ref,
                    "anchor_count": n_anchors, "ratio": k.value}
        return eval_derived

    def _raw_for_fuel(self, fuel, x):
        """Pre-factor MIE for a single (non-blend) fuel at one point."""
        evaluator = self.make_evaluator(fuel)
        return evaluator(x) if evaluator is not None else None

    # -- surfaces (for plotting) ---------------------------------------------
    def surface(self, fuel, phi_values, pressure_values, *, x_o2_ox, x_h2o_ox,
                apply_factors=True):
        """MIE over a phi x pressure mesh at fixed XO2/XH2O.

        Returns (grid, extrapolated) where grid[i][j] corresponds to
        pressure_values[i] and phi_values[j], or (None, None) if the fuel can't
        be resolved. `apply_factors` multiplies by the safety factors that
        lookup() would apply, so a plot can show either the raw estimate or the
        energy that would actually be delivered.

        Blends resolve each component once and mix per point."""
        composition = parse_fuel_key(fuel)
        if not composition:
            return None, None

        evaluators = {}
        for name in composition:
            ev = self.make_evaluator(name)
            if ev is None:
                return None, None
            evaluators[name] = ev

        factor = self.total_factor_for(fuel) if apply_factors else 1.0
        grid, any_extrap = [], False
        for p in pressure_values:
            row = []
            for phi in phi_values:
                coords = (float(phi), float(p), float(x_o2_ox), float(x_h2o_ox))
                if len(evaluators) == 1:
                    res = next(iter(evaluators.values()))(coords)
                    value = res["energy"]
                    any_extrap = any_extrap or res["extrapolated"]
                else:
                    values = {}
                    for name, ev in evaluators.items():
                        res = ev(coords)
                        values[name] = res["energy"]
                        any_extrap = any_extrap or res["extrapolated"]
                    value = mie_model.blend(values, composition)
                row.append(value * factor)
            grid.append(row)
        return grid, any_extrap

    def _lookup_blend(self, composition, conditions, x):
        """Mole-fraction mix of the components' MIEs.

        A deliberate approximation (real blend ignition isn't linear in
        composition) that needs no extra testing; the transform factor covers
        the error. A blend is always a transformed value, so it always carries
        that factor even if every component is a reference fuel."""
        values, contributing, parts = {}, [], []
        worst_method, extrapolated = "exact", False
        refs = set()
        for name in composition:
            raw = self._raw_for_fuel(name, x)
            if raw is None:
                return self._default_result()
            values[name] = raw["energy"]
            contributing.extend(raw["contributing"])
            extrapolated = extrapolated or raw["extrapolated"]
            if raw["reference_fuel"]:
                refs.add(raw["reference_fuel"])
            if raw["method"] != "exact":
                worst_method = raw["method"]
            parts.append(f"{name}x{composition[name]:.3g}")

        energy = mie_model.blend(values, composition)
        raw = {"energy": energy, "method": worst_method, "extrapolated": extrapolated,
               "contributing": contributing, "path": "blend",
               "reference_fuel": "+".join(sorted(refs)) if refs else None,
               "anchor_count": 0, "ratio": None}
        return self._finalize(raw, conditions)

    def _finalize(self, raw, conditions):
        """Apply the safety factors and describe the whole chain."""
        f_ref = self.factor_reference
        f_tr = self.factor_transform if raw["path"] in ("derived", "blend") else 1.0
        total = f_ref * f_tr

        measured = raw["energy"]
        target = _round_up(measured * total, float(self._m("energy_round_up_mj", 0.0)))

        contributing = raw["contributing"]
        sources = {r.source for r in contributing if r is not None}
        if sources == {"empirical"}:
            base = "measured"
        elif sources == {"original"}:
            base = "seeded"
        elif sources:
            base = "mixed seeded+measured"
        else:
            base = "unknown"

        if raw["path"] == "reference":
            desc = f"{raw['reference_fuel']} reference space ({base}, {raw['method']})"
        elif raw["path"] == "derived":
            n = raw["anchor_count"]
            kind = "1-anchor rescale" if n == 1 else f"{n}-anchor transform"
            desc = (f"derived from {raw['reference_fuel']} via {kind} "
                    f"(k={raw['ratio']:.4g}, {base})")
        elif raw["path"] == "blend":
            desc = f"blend of components ({base})"
        else:
            desc = base
        if raw["extrapolated"]:
            desc += ", EXTRAPOLATED"

        return LookupResult(
            energy_mj=target, method=raw["method"], provenance=desc,
            contributing=contributing, measured_energy_mj=measured,
            safety_factor=total, path=raw["path"],
            reference_fuel=raw["reference_fuel"], anchor_count=raw["anchor_count"],
            ratio=raw["ratio"], factor_reference=f_ref, factor_transform=f_tr,
            extrapolated=raw["extrapolated"])

    # -- test planning -------------------------------------------------------
    def reference_plan(self):
        """Every node of the factorial grid -- a reference fuel's test plan."""
        return mie_model.grid_conditions(self._grid_levels())

    def anchor_plan(self, n_anchors=16):
        """Conditions to test for a NEW fuel: 1 (standard) or 16 (box corners)."""
        if n_anchors == 1:
            return [self.standard_conditions]
        return mie_model.corner_conditions(self._grid_levels())

    def missing_conditions(self, fuel, plan):
        """Which planned conditions this fuel has no record for yet."""
        have = {mie_model.coords_of(r.conditions) for r in self._records_for(fuel)}
        return [c for c in plan
                if not any(all(abs(a - b) < 1e-6
                               for a, b in zip(mie_model.coords_of(c), h))
                           for h in have)]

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
                   "measured_energy_mj", "target_energy_mj", "role", "source",
                   "timestamp", "n_shots", "note"]

    def export_csv(self, path):
        """Flatten the records to CSV for external analysis.

        JSON is the source of truth (it nests the shot logs); this is the shape
        you actually want in a plotting script or spreadsheet at 1000 points.
        Both the measured energy and the safety-factored target are written, so
        the factor is explicit in the export rather than implied."""
        import csv as _csv
        path = Path(path)
        with self._lock:
            records = list(self.records)
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = _csv.writer(f)
            w.writerow(self.CSV_COLUMNS)
            for r in records:
                c = r.conditions
                fuel = c.get("fuel", "")
                # The factor is per-fuel: a reference fuel gets the reference
                # factor only, everything else also carries the transform one.
                w.writerow([
                    fuel, c.get("phi", ""), c.get("total_pressure_torr", ""),
                    c.get("x_o2_ox", ""), c.get("x_h2o_ox", ""),
                    r.energy_mj, r.energy_mj * self.total_factor_for(fuel),
                    "reference" if self.is_reference(fuel) else "derived",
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


# The interpolation itself lives in core/mie_model.py -- swapping quadrilinear
# or IDW for something fancier touches only that module.
