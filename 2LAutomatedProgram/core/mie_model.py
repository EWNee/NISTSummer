"""The 4-D minimum-ignition-energy model: interpolation over (phi, P, XO2, XH2O).

THE TESTING PLAN THIS IMPLEMENTS
--------------------------------
Two fuels get characterised properly -- one hydrocarbon, one fluorinated. Each
is swept as a full factorial grid over the four axes, giving a dense 4-D MIE
space, R(x).

Every other fuel is characterised by ANCHORS instead, and its space is the
reference space warped to fit them:

    MIE_new(x) = R(x) * k(x)

  * 1 anchor  (standard conditions only) -> k is a single constant. The new fuel
    inherits the reference's entire shape, rescaled.
  * 16 anchors (the corners of the 4-D box) -> k is itself a field, interpolated
    across the box. The extra 15 tests buy a ratio that VARIES with condition,
    which is where the non-linearity comes from.

Those are one code path, not two: a 1-anchor ratio field is just a 16-anchor one
whose corners all agree, so going from 1 to 16 anchors is a refinement rather
than a different model.

Blends need no testing at all: each component is resolved on its own, then
combined by mole fraction.

WHY RATIOS ARE INTERPOLATED IN LOG SPACE
----------------------------------------
MIE ratios are multiplicative and span orders of magnitude. Averaging k=0.1 and
k=10 linearly gives 5.05 -- nearly the larger value, because linear averaging is
dominated by whichever corner is biggest. Geometrically it gives 1.0, which is
the sensible "these disagree in opposite directions, so land in the middle".
Log space also keeps k strictly positive, which a negative-weight interpolation
scheme could otherwise violate.

The energy field R(x) itself is interpolated LINEARLY, because it is a directly
measured quantity on a grid, not a ratio of two of them.

GRID VS SCATTERED
-----------------
When the query's surrounding cell has all 16 corners present, this uses proper
quadrilinear interpolation (a tensor product of linear interpolation on each
axis): exact at nodes, well-behaved between them. While the grid is still
filling in, it falls back to inverse-distance weighting over whatever exists,
and says which it used -- a half-built grid degrades in accuracy, never in
availability.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# The four condition axes, in a fixed order used for every coordinate tuple.
AXES = ("phi", "total_pressure_torr", "x_o2_ox", "x_h2o_ox")

# Default normalization for inverse-distance weighting: how much of each axis
# counts as "one unit of distance". Only used on the scattered fallback path.
DEFAULT_SCALES = {
    "phi": 1.0,
    "total_pressure_torr": 100.0,
    "x_o2_ox": 0.2,
    "x_h2o_ox": 0.05,
}

_EPS = 1e-12


def coords_of(conditions: dict) -> tuple:
    """Pull the 4 axis values out of a conditions dict, in AXES order."""
    return tuple(float(conditions.get(a, 0.0)) for a in AXES)


@dataclass
class FieldPoint:
    coords: tuple          # (phi, P, XO2, XH2O)
    value: float
    ref: object = None     # the originating record, for provenance


@dataclass
class FieldResult:
    value: float
    method: str            # 'constant'|'exact'|'quadrilinear'|'idw'
    extrapolated: bool = False
    contributing: list = field(default_factory=list)   # FieldPoints used

    @property
    def detail(self) -> str:
        base = self.method
        if self.extrapolated:
            base += ", extrapolated"
        return base


def _norm_scales(scales=None):
    s = dict(DEFAULT_SCALES)
    if scales:
        s.update(scales)
    return [max(float(s.get(a, 1.0)), _EPS) for a in AXES]


def _dist2(a, b, scales):
    return sum(((a[i] - b[i]) / scales[i]) ** 2 for i in range(len(AXES)))


def build_index(points) -> dict:
    """Coordinate -> FieldPoint map for quadrilinear corner lookups.

    Hoisted out of evaluate() because drawing a surface calls it thousands of
    times against the SAME point set: rebuilding this dict per call made the
    index construction, not the interpolation, the dominant cost."""
    return {tuple(round(c, 9) for c in p.coords): p for p in points}


def evaluate(points, x, *, grid_levels=None, scales=None, geometric=False,
             index=None):
    """Interpolate a scalar field defined by `points` at coordinate `x`.

    :param points: [FieldPoint]
    :param x: 4-tuple in AXES order
    :param grid_levels: {axis: [sorted levels]} enabling quadrilinear interpolation
    :param geometric: interpolate in log space (for RATIO fields; see module docstring)
    :param index: optional build_index(points) result, reused across many calls
    :returns: FieldResult

    Values must be > 0 when geometric=True. A non-positive value there means a
    ratio was computed from a zero or negative energy, which is a data error
    worth surfacing rather than silently working around.
    """
    if not points:
        raise ValueError("Cannot evaluate an empty field.")

    if len(points) == 1:
        p = points[0]
        return FieldResult(p.value, "constant", extrapolated=False, contributing=[p])

    scales_v = _norm_scales(scales)

    # exact hit
    for p in points:
        if _dist2(p.coords, x, scales_v) < 1e-14:
            return FieldResult(p.value, "exact", contributing=[p])

    if grid_levels:
        result = _quadrilinear(points, x, grid_levels, geometric,
                               index if index is not None else build_index(points))
        if result is not None:
            return result

    return _idw(points, x, scales_v, geometric)


# ---------------------------------------------------------------------------
# Quadrilinear (complete-cell) path
# ---------------------------------------------------------------------------
def _bracket(levels, v):
    """Return (lo, hi, t, clamped) for value v within sorted `levels`.

    t is the 0..1 position between lo and hi. Outside the range we CLAMP to the
    edge rather than extrapolating the grid: extrapolating a measured energy
    surface beyond where it was measured is a stronger claim than saying "we
    only know it up to the edge", and the caller is told via `clamped`."""
    if not levels:
        return None
    if len(levels) == 1:
        return levels[0], levels[0], 0.0, not math.isclose(v, levels[0], rel_tol=1e-9)
    if v <= levels[0]:
        return levels[0], levels[0], 0.0, v < levels[0] - _EPS
    if v >= levels[-1]:
        return levels[-1], levels[-1], 0.0, v > levels[-1] + _EPS
    for i in range(len(levels) - 1):
        lo, hi = levels[i], levels[i + 1]
        if lo <= v <= hi:
            span = hi - lo
            t = 0.0 if span <= _EPS else (v - lo) / span
            return lo, hi, t, False
    return levels[-1], levels[-1], 0.0, True


def _quadrilinear(points, x, grid_levels, geometric, lookup):
    """Tensor-product linear interpolation over the cell containing x.

    Returns None if the cell isn't fully populated, so the caller can fall back
    to IDW while the grid is still being filled in."""
    brackets = []
    clamped = False
    for i, axis in enumerate(AXES):
        levels = sorted(grid_levels.get(axis, []))
        b = _bracket(levels, x[i])
        if b is None:
            return None
        lo, hi, t, cl = b
        clamped = clamped or cl
        brackets.append((lo, hi, t))

    total = 0.0
    used = []
    for corner in range(16):
        weight = 1.0
        coord = []
        for axis_i, (lo, hi, t) in enumerate(brackets):
            take_hi = bool(corner >> axis_i & 1)
            if lo == hi:
                # degenerate axis (single level, or clamped to an edge): only
                # the "lo" side exists, so the "hi" corner is a duplicate.
                if take_hi:
                    weight = 0.0
                    coord.append(lo)
                    continue
                coord.append(lo)
            else:
                coord.append(hi if take_hi else lo)
                weight *= t if take_hi else (1.0 - t)
        if weight <= 0.0:
            continue
        p = lookup.get(tuple(round(c, 9) for c in coord))
        if p is None:
            return None                     # incomplete cell -> caller falls back
        v = math.log(p.value) if geometric else p.value
        if geometric and p.value <= 0:
            raise ValueError(f"Geometric interpolation needs positive values; "
                             f"got {p.value} at {p.coords}.")
        total += weight * v
        used.append(p)

    value = math.exp(total) if geometric else total
    return FieldResult(value, "quadrilinear", extrapolated=clamped, contributing=used)


# ---------------------------------------------------------------------------
# Inverse-distance fallback
# ---------------------------------------------------------------------------
def _idw(points, x, scales, geometric):
    weights = []
    for p in points:
        d2 = _dist2(p.coords, x, scales)
        weights.append((1.0 / max(d2, _EPS), p))
    wsum = sum(w for w, _ in weights)

    if geometric:
        for _w, p in weights:
            if p.value <= 0:
                raise ValueError(f"Geometric interpolation needs positive values; "
                                 f"got {p.value} at {p.coords}.")
        total = sum(w * math.log(p.value) for w, p in weights) / wsum
        value = math.exp(total)
    else:
        value = sum(w * p.value for w, p in weights) / wsum

    # "Extrapolated" = outside the bounding box of the data on any axis.
    extrapolated = False
    for i in range(len(AXES)):
        vals = [p.coords[i] for p in points]
        if x[i] < min(vals) - _EPS or x[i] > max(vals) + _EPS:
            extrapolated = True
            break

    contributing = [p for _w, p in sorted(weights, key=lambda wp: -wp[0])]
    return FieldResult(value, "idw", extrapolated=extrapolated, contributing=contributing)


# ---------------------------------------------------------------------------
# Anchors -> ratio field
# ---------------------------------------------------------------------------
def ratio_field(anchor_points, reference_eval):
    """Turn measured anchors into the ratio field k(x) = M_new / R_ref.

    :param anchor_points: [FieldPoint] of MEASURED energies for the new fuel
    :param reference_eval: callable(coords) -> reference energy at those coords
    :returns: [FieldPoint] of ratios at the same coordinates

    Computing the ratio AT each anchor (rather than dividing interpolated
    surfaces later) is what makes the transform exact at the anchors: whatever
    the reference does elsewhere, the new fuel reproduces its own measurements
    where it actually has them."""
    out = []
    for p in anchor_points:
        ref_value = reference_eval(p.coords)
        if ref_value is None or ref_value <= 0:
            raise ValueError(f"Reference energy at {p.coords} is {ref_value}; "
                             f"cannot form a ratio there.")
        out.append(FieldPoint(coords=p.coords, value=p.value / ref_value, ref=p.ref))
    return out


def levels_from_points(points) -> dict:
    """Infer per-axis levels from the points themselves.

    Used for RATIO fields, whose natural grid is the anchor box rather than the
    reference fuel's sweep grid: 16 corner anchors give exactly 2 levels per
    axis, which is one complete cell and interpolates quadrilinearly. Handing
    such a field the reference's finer levels would leave every interior cell
    missing corners and silently drop it to IDW."""
    out = {}
    for i, axis in enumerate(AXES):
        out[axis] = sorted({round(p.coords[i], 9) for p in points})
    return out


def corner_conditions(grid_levels) -> list:
    """The 16 corner conditions of the 4-D box -- the anchor set for the
    higher-accuracy characterisation of a new fuel.

    Returned as condition dicts so they can be handed straight to a test plan or
    listed in the GUI. Axes with a single level collapse, so a degenerate box
    yields fewer than 16 rather than duplicates."""
    per_axis = []
    for axis in AXES:
        levels = sorted(grid_levels.get(axis, []))
        if not levels:
            return []
        per_axis.append([levels[0]] if len(levels) == 1 else [levels[0], levels[-1]])

    out = []
    for a in per_axis[0]:
        for b in per_axis[1]:
            for c in per_axis[2]:
                for d in per_axis[3]:
                    out.append(dict(zip(AXES, (a, b, c, d))))
    return out


def grid_conditions(grid_levels) -> list:
    """Every node of the full factorial grid -- the reference fuel's test plan."""
    per_axis = [sorted(grid_levels.get(axis, [])) for axis in AXES]
    if any(not levels for levels in per_axis):
        return []
    out = []
    for a in per_axis[0]:
        for b in per_axis[1]:
            for c in per_axis[2]:
                for d in per_axis[3]:
                    out.append(dict(zip(AXES, (a, b, c, d))))
    return out


def blend(component_values: dict, fractions: dict) -> float:
    """Mole-fraction-weighted MIE of a blend: sum(X_j * MIE_j).

    A deliberate approximation -- real blend ignition isn't linear in
    composition -- accepted here because it needs no extra testing and the
    transform safety factor (10-100x) covers the error. Blends are therefore
    always treated as transformed values, never as direct measurements."""
    total_x = sum(fractions.get(name, 0.0) for name in component_values)
    if total_x <= 0:
        raise ValueError("Blend has no positive mole fractions.")
    return sum(component_values[name] * fractions.get(name, 0.0)
               for name in component_values) / total_x
