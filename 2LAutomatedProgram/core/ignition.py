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
import math
from dataclasses import dataclass, field
from pathlib import Path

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
    'A:0.600+B:0.400' (sorted). Fractions of the same fuel are summed."""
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


def _round_up(value: float, increment: float) -> float:
    if increment <= 0:
        return value
    return math.ceil(value / increment - 1e-9) * increment


@dataclass
class Capacitor:
    id: str
    capacitance_uf: float
    note: str = ""


@dataclass
class IgnitionRecord:
    conditions: dict          # {fuel, phi, total_pressure_torr, x_o2_ox, x_h2o_ox}
    energy_mj: float
    source: str = "original"  # 'original' (seed) | 'empirical' (measured)
    timestamp: str = None      # ISO-8601 on empirical rows
    note: str = ""


@dataclass
class LookupResult:
    energy_mj: float
    method: str               # 'exact' | 'interpolated' | 'extrapolated' | 'default'
    provenance: str           # e.g. 'empirical (interpolated)', 'original (exact)', 'default (no data)'
    contributing: list = field(default_factory=list)   # IgnitionRecords used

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
    def __init__(self, meta: dict, capacitors: list, records: list, path: Path = None):
        self.meta = meta
        self.capacitors = capacitors
        self.records = records
        self.path = path

    # -- load / save ---------------------------------------------------------
    @classmethod
    def load(cls, path=_TABLE_PATH) -> "IgnitionEnergyTable":
        path = Path(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        caps = [Capacitor(id=c["id"], capacitance_uf=float(c["capacitance_uf"]),
                          note=c.get("note", ""))
                for c in data.get("capacitors", [])]
        recs = [IgnitionRecord(conditions=r["conditions"], energy_mj=float(r["energy_mj"]),
                               source=r.get("source", "original"),
                               timestamp=r.get("timestamp"), note=r.get("note", ""))
                for r in data.get("records", [])]
        return cls(meta=data.get("meta", {}), capacitors=caps, records=recs, path=path)

    def save(self, path=None):
        path = Path(path or self.path)
        data = {
            "meta": self.meta,
            "capacitors": [{"id": c.id, "capacitance_uf": c.capacitance_uf, "note": c.note}
                           for c in self.capacitors],
            "records": [{"conditions": r.conditions, "energy_mj": r.energy_mj,
                         "source": r.source, "timestamp": r.timestamp, "note": r.note}
                        for r in self.records],
        }
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    # -- meta helpers --------------------------------------------------------
    def _m(self, key, default):
        return self.meta.get(key, default)

    @property
    def voltage_max_kv(self):
        return float(self._m("voltage_max_kv", 15.0))

    # -- lookup --------------------------------------------------------------
    def lookup(self, conditions: dict) -> LookupResult:
        """Target ignition energy (mJ) for a condition, interpolated + rounded up.

        conditions: {fuel, phi, total_pressure_torr, x_o2_ox, x_h2o_ox}. fuel must
        be a canonical_fuel_key. Returns a LookupResult carrying how the value was
        obtained and which records contributed (with their provenance)."""
        matched = self._matching_records(conditions)
        if not matched:
            return LookupResult(
                energy_mj=float(self._m("default_energy_mj", 1.0)),
                method="default",
                provenance="default (no matching data)",
                contributing=[])

        energy, method, contributing = _interpolate(
            matched, conditions["phi"], conditions["total_pressure_torr"],
            phi_scale=float(self._m("phi_scale", 1.0)),
            pressure_scale=float(self._m("pressure_scale_torr", 100.0)))

        energy = _round_up(energy, float(self._m("energy_round_up_mj", 0.0)))
        return LookupResult(energy_mj=energy, method=method,
                            provenance=_provenance(contributing, method),
                            contributing=contributing)

    def _matching_records(self, conditions):
        out = []
        for r in self.records:
            rc = r.conditions
            if rc.get("fuel") != conditions.get("fuel"):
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

    # -- write path (for the FUTURE minimum-ignition test) -------------------
    def record_measurement(self, conditions: dict, energy_mj: float, *,
                           timestamp: str = None, note: str = "", save: bool = True):
        """Append a measured ('empirical') ignition-energy point and (by default)
        save to disk. THIS is what the minimum-ignition test calls once it exists.

        conditions: {fuel, phi, total_pressure_torr, x_o2_ox, x_h2o_ox} -- fuel a
        canonical_fuel_key. timestamp defaults to now (ISO-8601). Returns the new
        IgnitionRecord. The original seed rows are never modified, so provenance
        (what was seeded vs measured, and when) is always recoverable."""
        rec = IgnitionRecord(
            conditions=dict(conditions), energy_mj=float(energy_mj),
            source="empirical",
            timestamp=timestamp or datetime.datetime.now().isoformat(timespec="seconds"),
            note=note)
        self.records.append(rec)
        if save:
            self.save()
        return rec


# ---------------------------------------------------------------------------
# Interpolation (isolated so it can be replaced without touching callers).
# ---------------------------------------------------------------------------
def _interpolate(records, phi, pressure, *, phi_scale, pressure_scale):
    """Inverse-distance-weighted energy over records matching the categorical
    conditions, using normalized (phi, pressure) distance. Returns
    (energy_mj, method, contributing_records).

    method is 'exact' (query coincides with a record), 'interpolated' (inside the
    bounding box of the records) or 'extrapolated' (outside it). The safety
    round-up that guarantees we never under-energize is applied by the caller /
    recommend_setpoint, NOT here -- this is a best-estimate interpolant."""
    def dist2(rc):
        return (((phi - rc["phi"]) / phi_scale) ** 2
                + ((pressure - rc["total_pressure_torr"]) / pressure_scale) ** 2)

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
