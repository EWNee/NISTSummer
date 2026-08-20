"""Decoder for config/Automated2L.pnid.json -- the rig's P&ID, as vectors.

WHY THIS EXISTS. The Manual Control Panel used to be a grid of buttons grouped
by subsystem, with gui/schematic_layout.py standing in as a placeholder for
"one day we'll overlay relays on a picture of the plumbing". That day arrived,
but NOT as a picture: config/Automated2L.pnid.json is exported straight out of
the operator's own OpnPnID editor and is the schematic's source of truth. This
module turns that export into plain geometry, so re-exporting after a real
plumbing change updates the panel with zero re-tracing. Nothing here is traced,
sampled or hand-placed -- if it isn't in the JSON, it isn't drawn.

DELIBERATELY Qt-FREE. Everything below is pure Python: dataclasses, floats and
tuples. gui/schematic_control_panel.py is the only thing that turns it into
QPainterPaths. That split is what lets tests_manual/check_schematic_panel.py
validate the decode without a QApplication, and it keeps the geometry honest
-- there is no place here to "fix" a coordinate for the sake of how it looks
on screen. Flow-path highlighting, when it lands, walks this same output.

The schema traps below were all found the hard way; the validated reference
renderer in tests_manual/pnid_render_reference.py documents the same set and
exists to be diffed against this module's output.

 1. `rotation` is RADIANS (0, +-pi/2, +-pi/4, 3pi/4, pi) -- not degrees and not
    quarter-turns. Printing it with %d truncates to 0/1/-1/2/3, which looks
    exactly like quarter-turns and is wrong.
 2. `bulge` is the DXF convention, bulge = tan(theta/4). Every arc in this
    drawing has bulge 1, i.e. a 180-degree semicircle, and two OPPOSING bulge-1
    arcs between the same point pair draw a full circle -- that is how the gas
    inlet, check valve, SPT and pump bubbles are built.
 3. Three different edge shapes live in one file:
        scene.lines     {"startId", "endId", "axisLock"}
        symbol.lines    ["a", "b"]                          <- a LIST, not a dict
        scene/symbol.arcs {"startId"/"a", "endId"/"b", "bulge"}
 4. Symbol-local coordinates are multiplied by the top-level `componentScale`
    (3) BEFORE the rotate-and-translate into scene space.
 5. `axisLock` ("H"/"V") and the connection-port dots are EDITOR CHROME -- the
    orange marks visible in the PDF export. They are not plumbing and are not
    drawn. (`ports`/`connections` are still read anyway: they are what a
    connectivity walk needs to work out what is joined to what.)
 6. `scene.texts` is empty and `snapshot.realPart` is null throughout. The M/S
    actuator glyphs and the MP/VP/SPT bubble text are NOT stored anywhere --
    they are derived from `snapshot.categoryName` (see GLYPH).
 7. Only 51 of 59 components carry `tagOffset`; the rest are placed relative
    to their own symbol bounds (see _TAG_GAP).
 8. TAG COLLISION. Component tags are matched to config/components.yaml keys by
    EXACT STRING EQUALITY, never prefix or substring. The gas inlet above the
    N2 supply valve is tagged "V6 (N2)" and the relay-backed motor valve itself
    is tagged "V6". A substring match binds the inlet symbol to the V6 relay
    and the panel then actuates a valve the operator did not click.

y increases downward (screen convention), so there is no axis flip anywhere.

PIPES ARE NOT HANDED BACK EXACTLY AS DRAWN, and that is the one place this
module departs from "if it isn't in the JSON, it isn't drawn". A drawn run that
passes THROUGH a tee is cut into pieces at that tee, because a run can only be
oriented from one of its own endpoints to the other and a junction it merely
crosses could never turn it round. The pieces are the same ink in the same
place; only the granularity of the pipe LIST changes, and the connectivity
partition is provably identical. See split_at_junctions, and `decode(split=False)`
for the pipes exactly as drawn.

Arcs are flattened to polylines here rather than handed to Qt as arc segments.
That is not laziness: Qt's arcTo() angle convention interacts with the scene's
y-down axis in a way that is easy to get subtly backwards, whereas the DXF
bulge -> centre/radius/sweep maths below is checked numerically by
check_schematic_panel.py (every sampled vertex sits on the circle, and the
polyline's ends are the arc's own endpoints). A flattened arc is also directly
usable as a graph edge for flow highlighting, which an arc primitive is not.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PNID_PATH = _ROOT / "config" / "Automated2L.pnid.json"

# categoryName -> the text drawn inside the actuator box / instrument bubble.
# The JSON carries no text at all (trap 6), so this table IS the label source.
# Categories absent from it are passive plumbing -- Gas Inlet, Screw Valve (the
# hand "BV" valves), Check Valve, Needle Valve, HF Scrubber -- and get no glyph.
GLYPH = {
    "Motor 2-Way Valve": "M",
    "Solenoid 2-Way Valve": "S",
    "Solenoid 3-Way Valve": "S",
    "Mixing Pump": "MP",
    "Vacuum Pump": "VP",
    "SPT": "SPT",
}

# The categories that are relay-backed in config/components.yaml. Filtering the
# drawing by exactly these yields a 1:1 cover of that file's actuators with no
# manual reconciliation list to keep in sync:
#     16 Motor 2-Way + 3 Solenoid 2-Way + 2 Solenoid 3-Way + 2 pumps == 23.
# check_schematic_panel.py asserts that cover still holds, because the day it
# stops holding is the day a re-export silently drops a valve off the panel.
ACTUATOR_CATEGORIES = frozenset({
    "Motor 2-Way Valve",
    "Solenoid 2-Way Valve",
    "Solenoid 3-Way Valve",
    "Mixing Pump",
    "Vacuum Pump",
})

# Gap between a symbol's top edge and its tag, for the 8 of 59 components the
# export carries no tagOffset for (trap 7).
#
# This is measured from the SYMBOL'S OWN BOUNDS rather than being a fixed
# offset from its origin. A fixed -32 (which is what this used to be, copied
# from the reference renderer) is smaller than half the height of a 90-unit
# valve symbol, so for PVV and GCV -- both tagOffset-less -- the label landed
# on top of the valve it was labelling.
_TAG_GAP = 14.0

# Vertices used to flatten a full 180-degree arc. Every arc in this drawing is
# a semicircle, so this is the per-arc cost; 24 keeps a 340-unit-radius chamber
# circle visually smooth at any zoom the panel offers.
_ARC_SEGMENTS_PER_PI = 24


@dataclass(frozen=True)
class Stroke:
    """One polyline in SCENE coordinates, ready to draw or to walk as an edge.

    A straight scene line is two vertices; a flattened arc is many. Consumers
    never need to know which they are holding.
    """

    points: tuple[tuple[float, float], ...]

    @property
    def start(self) -> tuple[float, float]:
        return self.points[0]

    @property
    def end(self) -> tuple[float, float]:
        return self.points[-1]


@dataclass(frozen=True)
class Pipe:
    """A scene-level edge: a run of pipe between two scene points.

    `start_id`/`end_id` are the JSON point ids, which is what makes a
    connectivity graph possible at all -- geometry alone would force every
    junction to be matched by floating-point coordinate.
    """

    id: str
    start_id: str
    end_id: str
    stroke: Stroke
    is_arc: bool = False
    #: (cx, cy, radius, start_angle, sweep) for an arc, else None. Kept because
    #: junction detection must measure against the TRUE circle: the flattened
    #: polyline's chords sag inward by up to a unit on a 340-unit radius, which
    #: is the same order as the tolerance itself.
    arc: tuple[float, float, float, float, float] | None = None


@dataclass
class Component:
    """One placed symbol, already rotated and translated into scene space."""

    id: str
    tag: str
    category: str
    family: str
    x: float
    y: float
    rotation: float                      # RADIANS (trap 1) -- kept for reference
    strokes: list[Stroke]
    glyph: str | None
    tag_x: float
    tag_y: float
    # localId ("lPort"/"rPort"/"bPort"/"p0"...) -> scene coordinate, and the
    # scene point id the editor bound that port to. Ports are not drawn
    # (trap 5); they exist so a future flow-highlighting pass can tell which
    # pipe each port feeds.
    ports: dict[str, tuple[float, float]] = field(default_factory=dict)
    port_points: dict[str, str] = field(default_factory=dict)

    @property
    def is_actuator(self) -> bool:
        """True if this symbol is one of the relay-backed devices the panel can
        click. See ACTUATOR_CATEGORIES."""
        return self.category in ACTUATOR_CATEGORIES

    def bounds(self) -> tuple[float, float, float, float]:
        """(min_x, min_y, max_x, max_y) over every stroke vertex, or a degenerate
        box at the symbol origin for a symbol with no strokes."""
        xs = [p[0] for s in self.strokes for p in s.points]
        ys = [p[1] for s in self.strokes for p in s.points]
        if not xs:
            return (self.x, self.y, self.x, self.y)
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class PnidScene:
    """A decoded drawing: pipes, placed symbols, and the point table both share."""

    points: dict[str, tuple[float, float]]
    pipes: list[Pipe]
    components: list[Component]
    component_scale: float
    source_path: Path

    def actuators(self) -> list[Component]:
        return [c for c in self.components if c.is_actuator]

    def actuator_tags(self) -> list[str]:
        return [c.tag for c in self.actuators()]

    def bounds(self) -> tuple[float, float, float, float]:
        """Scene extent over pipes AND symbols. Symbols matter: the gas inlet
        bubbles and the actuator boxes stick out past the outermost pipe."""
        xs = [p[0] for pipe in self.pipes for p in pipe.stroke.points]
        ys = [p[1] for pipe in self.pipes for p in pipe.stroke.points]
        for c in self.components:
            min_x, min_y, max_x, max_y = c.bounds()
            xs += [min_x, max_x]
            ys += [min_y, max_y]
        if not xs:
            return (0.0, 0.0, 0.0, 0.0)
        return (min(xs), min(ys), max(xs), max(ys))


# -- arc maths ---------------------------------------------------------------
def arc_geometry(x1, y1, x2, y2, bulge):
    """DXF bulge arc -> (centre_x, centre_y, radius, start_angle, sweep_angle).

    bulge = tan(theta/4), so the swept angle is theta = 4*atan(bulge). Angles
    are radians measured with atan2(y - cy, x - cx) in the drawing's own y-DOWN
    frame, which means a POSITIVE bulge sweeps clockwise on screen -- matching
    the reference renderer, whose SVG output (sweep-flag 1 for bulge > 0) was
    visually diffed against the editor's PDF export.

    Returns None for a degenerate arc (zero chord or zero bulge), which the
    caller should treat as "nothing to draw".
    """
    theta = 4.0 * math.atan(bulge)
    chord = math.hypot(x2 - x1, y2 - y1)
    if chord == 0.0 or theta == 0.0:
        return None
    half = theta / 2.0
    signed_radius = chord / (2.0 * math.sin(half))   # sign carries the arc's side
    ux, uy = (x2 - x1) / chord, (y2 - y1) / chord
    # Perpendicular to the chord, +90 degrees in the y-down frame. Offsetting
    # the chord midpoint along it by signed_radius*cos(half) puts the centre on
    # the side that makes the sweep run start -> end in the direction `theta`
    # asks for; a negative bulge flips both the offset and the sweep, so the
    # two stay consistent.
    px, py = -uy, ux
    offset = signed_radius * math.cos(half)
    cx = (x1 + x2) / 2.0 + px * offset
    cy = (y1 + y2) / 2.0 + py * offset
    start = math.atan2(y1 - cy, x1 - cx)
    return (cx, cy, abs(signed_radius), start, theta)


def sample_arc(geometry, start_point, end_point) -> Stroke:
    """Sample arc `geometry` into a polyline with the given exact endpoints.

    The interior vertices are sampled on the circle; the two ends are copied
    verbatim from the caller, so no rounding can open a visible gap at a joint.
    That distinction matters for a SPLIT arc (see split_at_junctions): the join
    is the junction point's own coordinate, which sits a fraction of a unit off
    the true circle, and using it verbatim is what keeps the arc piece welded to
    the feed line that lands there.
    """
    cx, cy, radius, start, sweep = geometry
    steps = max(2, int(round(_ARC_SEGMENTS_PER_PI * abs(sweep) / math.pi)))
    pts = [start_point]
    for i in range(1, steps):
        a = start + sweep * (i / steps)
        pts.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    pts.append(end_point)
    return Stroke(tuple(pts))


def flatten_arc(x1, y1, x2, y2, bulge) -> Stroke | None:
    """Sample a bulge arc into a polyline whose ends are EXACTLY the arc's own
    endpoints (the interior vertices are sampled on the circle, the ends are
    copied verbatim, so no rounding can open a visible gap at a joint)."""
    geom = arc_geometry(x1, y1, x2, y2, bulge)
    if geom is None:
        return None
    return sample_arc(geom, (x1, y1), (x2, y2))


# -- loading -----------------------------------------------------------------
def load(path=None, *, split=True) -> PnidScene:
    """Decode the P&ID export at `path` (default config/Automated2L.pnid.json)."""
    path = Path(path) if path else DEFAULT_PNID_PATH
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    return decode(doc, source_path=path, split=split)


def decode(doc, *, source_path=DEFAULT_PNID_PATH, split=True) -> PnidScene:
    """Decode an export. `split=False` yields the pipes AS DRAWN.

    Nothing in the application passes `split=False`; it exists so
    check_schematic_panel.py can prove that splitting leaves the connectivity
    partition byte-for-byte unchanged, which is the one property the split is
    not allowed to disturb. Drawn runs pass through tees, so a scene decoded
    that way orients those runs wrongly -- see split_at_junctions.
    """
    scene = doc["scene"]
    scale = doc.get("componentScale", 1)          # trap 4
    points = {p["id"]: (float(p["x"]), float(p["y"])) for p in scene["points"]}

    pipes: list[Pipe] = []
    for ln in scene.get("lines", []):
        # axisLock is editor chrome (trap 5) and is deliberately ignored.
        a, b = points[ln["startId"]], points[ln["endId"]]
        pipes.append(Pipe(ln["id"], ln["startId"], ln["endId"], Stroke((a, b))))
    for arc in scene.get("arcs", []):
        a, b = points[arc["startId"]], points[arc["endId"]]
        stroke = flatten_arc(a[0], a[1], b[0], b[1], arc["bulge"])
        if stroke is None:
            logger.warning("Skipping degenerate scene arc %s in %s", arc.get("id"), path_name(source_path))
            continue
        pipes.append(Pipe(arc["id"], arc["startId"], arc["endId"], stroke, is_arc=True,
                          arc=arc_geometry(a[0], a[1], b[0], b[1], arc["bulge"])))

    # No drawn run may pass THROUGH a tee: a pipe is oriented from one of its
    # endpoints to the other, so a junction it merely crosses can never turn it
    # round. See split_at_junctions.
    drawn = len(pipes)
    if split:
        pipes = split_at_junctions(pipes, points)

    components = [_decode_component(c, scale) for c in scene.get("components", [])]

    logger.info("Loaded P&ID %s: %d points, %d drawn runs -> %d pipes, "
                "%d components (%d actuators)",
                path_name(source_path), len(points), drawn, len(pipes),
                len(components), sum(1 for c in components if c.is_actuator))
    return PnidScene(points=points, pipes=pipes, components=components,
                     component_scale=scale, source_path=Path(source_path))


def path_name(p) -> str:
    return Path(p).name


def _decode_component(raw, scale) -> Component:
    ox, oy = float(raw["position"]["x"]), float(raw["position"]["y"])
    rotation = float(raw["rotation"])              # RADIANS (trap 1)
    cos_r, sin_r = math.cos(rotation), math.sin(rotation)
    symbol = raw["snapshot"]["symbol"]

    def to_scene(pt):
        """symbol-local -> scene: scale (trap 4), then rotate, then translate."""
        x, y = float(pt["x"]) * scale, float(pt["y"]) * scale
        return (ox + x * cos_r - y * sin_r, oy + x * sin_r + y * cos_r)

    local = {name: to_scene(pt) for name, pt in symbol["points"].items()}

    strokes: list[Stroke] = []
    for ln in symbol.get("lines", []):
        # symbol.lines are two-element LISTS, unlike scene.lines (trap 3). The
        # dict form is accepted too so a future editor version that normalises
        # them doesn't silently render an empty symbol.
        a, b = (ln[0], ln[1]) if isinstance(ln, (list, tuple)) else (ln["a"], ln["b"])
        strokes.append(Stroke((local[a], local[b])))
    for arc in symbol.get("arcs", []):
        a = local[arc.get("a", arc.get("startId"))]
        b = local[arc.get("b", arc.get("endId"))]
        stroke = flatten_arc(a[0], a[1], b[0], b[1], arc["bulge"])
        if stroke is not None:
            strokes.append(stroke)

    offset = raw.get("tagOffset")
    if offset:
        tag_x, tag_y = ox + float(offset["x"]), oy + float(offset["y"])
    else:
        # No offset in the export: sit the tag just clear of the symbol's own
        # top edge, so it cannot land on the thing it labels regardless of how
        # big or rotated that symbol is.
        ys = [p[1] for s in strokes for p in s.points]
        tag_x, tag_y = ox, (min(ys) - _TAG_GAP) if ys else (oy - _TAG_GAP)

    ports = {name: local[name] for name in symbol.get("ports", []) if name in local}
    port_points = {c["localId"]: c["pointId"] for c in raw.get("connections", [])}

    return Component(
        id=raw["id"],
        tag=raw.get("tag") or "",
        category=raw["snapshot"]["categoryName"],
        family=raw["snapshot"].get("familyName", ""),
        x=ox,
        y=oy,
        rotation=rotation,
        strokes=strokes,
        glyph=GLYPH.get(raw["snapshot"]["categoryName"]),
        tag_x=tag_x,
        tag_y=tag_y,
        ports=ports,
        port_points=port_points,
    )


# -- binding to the hardware registry ----------------------------------------
def bind_actuators(scene: PnidScene, hardware, *, log_fn=None) -> dict[str, Component]:
    """Match drawing tags to components.yaml labels by EXACT string equality.

    Returns {label: Component} for every actuator symbol that resolves. Anything
    that does not resolve is logged LOUDLY rather than dropped quietly: a symbol
    with no component means a valve the operator can see but cannot click, and a
    component with no symbol means one they cannot reach at all -- both are
    re-export mistakes worth shouting about, and neither should stop the panel
    from opening.

    Substring/prefix matching is NOT an acceptable fallback here; see trap 8.
    """
    log = log_fn or (lambda m: None)
    bound: dict[str, Component] = {}
    for comp in scene.actuators():
        if comp.tag in hardware:
            bound[comp.tag] = comp
            continue
        msg = (f"P&ID: symbol {comp.tag!r} ({comp.category}) has no matching "
               f"entry in components.yaml -- it will render but stay inert.")
        logger.warning(msg)
        log(msg)

    expected = {c.label for c in hardware.actuators()
                if getattr(c, "group", None) != "ignition"}
    missing = sorted(expected - set(bound))
    if missing:
        msg = (f"P&ID: {len(missing)} relay-backed component(s) have no symbol in "
               f"{scene.source_path.name} and are NOT reachable from the "
               f"schematic: {', '.join(missing)}")
        logger.error(msg)
        log(msg)
    return bound


# -- implicit junctions ------------------------------------------------------
#: How close a point must come to a pipe to count as joined to it. Generous
#: relative to the numbers actually observed (the worst real junction in this
#: drawing is 0.25 units out) and far tighter than the smallest genuine gap
#: between unrelated plumbing, so it cannot invent a connection.
JUNCTION_TOL = 2.0


def _point_segment_distance(p, a, b):
    px, py = p
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0.0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _point_on_arc(p, geometry, tol):
    """Distance from p to the arc's true circle, or None if outside its sweep.

    Measured against the circle rather than the flattened polyline: on the
    340-unit chamber the chords sag inward by nearly a unit, which is the same
    order as the tolerance and would make a real junction look like a miss.
    """
    cx, cy, radius, start, sweep = geometry
    px, py = p
    radial = abs(math.hypot(px - cx, py - cy) - radius)
    if radial > tol:
        return None
    # Inside the swept arc, not merely somewhere on its circle.
    angle = math.atan2(py - cy, px - cx)
    delta = (angle - start) % (2 * math.pi)
    if sweep < 0:
        delta -= 2 * math.pi
    if not (0.0 <= delta / sweep <= 1.0 if sweep else False):
        return None
    return radial


def junctions(scene: PnidScene, tol: float = JUNCTION_TOL) -> list[tuple[str, str]]:
    """Points that sit ON a pipe without being one of its endpoints.

    The drawing is full of these and they are NOT noise -- they are how it
    expresses a tee, and how four of the chamber's six connections are drawn.
    An arc has exactly two nodes, its endpoints, so a feed line meeting the
    chamber wall at 47 degrees rests on the circle while sharing no node with
    it. Walked naively, GIV/LIPV/N2IV/SPTV are simply not connected to the
    vessel they open into, and every flow path through them silently vanishes.

    Returns (point_id, pipe_id) pairs for the caller to union together. This
    function only reports geometry; it does not mutate the scene, so what it
    infers stays visible and checkable (see check_schematic_panel.py, which
    pins the count).

    WHAT IS LEFT TO REPORT once a scene has been through split_at_junctions:
    only the joins that could not be expressed as a split. A junction in the
    MIDDLE of a run becomes an endpoint of two shorter runs and is no longer
    interior to anything; what remains is the DUPLICATE POINTS, two separate
    ids at one coordinate where the export butts two runs end to end. Splitting
    there would mean a zero-length pipe, so those stay implicit unions -- which
    is why this still runs on a split scene and still matters.
    """
    found: list[tuple[str, str]] = []
    for point_id, position in scene.points.items():
        for pipe in scene.pipes:
            if point_id in (pipe.start_id, pipe.end_id):
                continue
            if pipe.arc is not None:
                distance = _point_on_arc(position, pipe.arc, tol)
            else:
                pts = pipe.stroke.points
                distance = min(_point_segment_distance(position, pts[i], pts[i + 1])
                               for i in range(len(pts) - 1))
            if distance is not None and distance <= tol:
                found.append((point_id, pipe.id))
    return found


# -- splitting a run at its tees ---------------------------------------------
# WHY A PIPE MAY NOT PASS THROUGH A JUNCTION.
#
# gui/pnid_flow.py gives every scene POINT a potential and then orients each
# pipe from its lower-potential end to its higher one. It only ever looks up
# `pipe.start_id` and `pipe.end_id`, so a junction landing in the MIDDLE of a
# drawn line never gets a say in that line's direction, and the whole run is
# drawn flowing one way.
#
# That is wrong precisely when gas enters a run from BOTH ends and leaves
# through a tee in the middle -- which is exactly what the horizontal run above
# VRV and VP does while the vacuum pump is on: the chamber feeds it from the
# left through MP32 and the manifold feeds it from the right through MVV, and
# both should be drawn converging on the drop to VP. Drawn as one line it gets
# one arrow, and half the run animates backwards.
#
# The fix is granularity, not a new rule: make the junction an ENDPOINT of two
# shorter pipes and each half is oriented on its own by the machinery that
# already exists. Nothing downstream needs to know it happened.
#
# What splitting must NOT change is CONNECTIVITY. Two pieces meeting at the
# junction share that point id, so union-find puts them in the same segment
# exactly as the implicit-junction union used to; only the direction granularity
# moves. check_schematic_panel.py asserts the segment count and membership are
# untouched.
#
# `junctions()` above deliberately still runs afterwards, and still matters:
# what it reports on a split drawing is the residue this function refuses to
# act on -- DUPLICATE POINTS, two ids at the same coordinate, which the export
# uses in nine places where two runs butt end to end. Splitting there would make
# a zero-length pipe, so they stay implicit unions.

#: A junction closer than this to an end of the run it sits on is that end,
#: drawn twice. Splitting there would emit a zero-length piece; joining the ids
#: is `junctions()`'s job instead. Held at the junction tolerance itself: a
#: point that close to an endpoint would have been snapped to it by any honest
#: reading of the drawing.
_MIN_PIECE = JUNCTION_TOL


def _arc_fraction(geometry, position, tol):
    """Where `position` sits along an arc, as a fraction of its sweep, or None.

    Measured against the TRUE circle for the same reason _point_on_arc is: on
    the 340-unit chamber the flattened chords sag a whole unit inward, so a real
    junction measured against the polyline looks like a miss.
    """
    cx, cy, radius, start, sweep = geometry
    px, py = position
    if not sweep or abs(math.hypot(px - cx, py - cy) - radius) > tol:
        return None
    delta = (math.atan2(py - cy, px - cx) - start) % (2 * math.pi)
    if sweep < 0:
        delta -= 2 * math.pi
    fraction = delta / sweep
    return fraction if 0.0 <= fraction <= 1.0 else None


def _line_fraction(a, b, position, tol):
    """Where `position` sits along the segment a->b, as a fraction, or None."""
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0.0:
        return None
    fraction = ((position[0] - ax) * dx + (position[1] - ay) * dy) / length_sq
    if not 0.0 <= fraction <= 1.0:
        return None
    foot = (ax + fraction * dx, ay + fraction * dy)
    if math.hypot(position[0] - foot[0], position[1] - foot[1]) > tol:
        return None
    return fraction


def _interior_points(pipe, points, tol):
    """[(fraction, point_id)] for the points that sit strictly INSIDE `pipe`.

    Ordered along the run, with the two guards that keep splitting safe:
    anything within `_MIN_PIECE` of either end is a duplicate of that end rather
    than a tee, and two junctions landing on the same spot are counted once --
    both would otherwise produce a zero-length piece.
    """
    head, tail = points[pipe.start_id], points[pipe.end_id]
    span = (abs(pipe.arc[2] * pipe.arc[4]) if pipe.arc is not None
            else math.hypot(tail[0] - head[0], tail[1] - head[1]))
    if span <= 2 * _MIN_PIECE:
        return []
    margin = _MIN_PIECE / span

    hits: list[tuple[float, str]] = []
    for point_id, position in points.items():
        if point_id in (pipe.start_id, pipe.end_id):
            continue
        if pipe.arc is not None:
            fraction = _arc_fraction(pipe.arc, position, tol)
        else:
            fraction = _line_fraction(head, tail, position, tol)
        if fraction is None or not margin <= fraction <= 1.0 - margin:
            continue
        hits.append((fraction, point_id))

    hits.sort()
    kept: list[tuple[float, str]] = []
    for fraction, point_id in hits:
        if kept and (fraction - kept[-1][0]) * span <= _MIN_PIECE:
            continue          # a duplicate of the junction we already split at
        kept.append((fraction, point_id))
    return kept


def _split_pipe(pipe, points, interior):
    """`pipe` cut into len(interior) + 1 pieces, in order along the run.

    Piece ids are the original id with a `#n` suffix, so a pipe that was never
    split keeps its id exactly and nothing has to be renamed when the drawing is
    re-exported without that tee.

    Every piece ENDS on the scene coordinates of its own two point ids, never on
    a recomputed position -- that is what guarantees the seam is a shared vertex
    rather than two nearly-equal ones with a hairline of background between.
    For an arc the curvature is carried across by slicing the SWEEP rather than
    by re-deriving a bulge from the new chord, so each piece bends exactly as the
    parent did and the pieces still read as one circle.
    """
    ids = [pipe.start_id] + [point_id for _f, point_id in interior] + [pipe.end_id]
    fractions = [0.0] + [f for f, _p in interior] + [1.0]
    pieces = []
    for index in range(len(ids) - 1):
        head_id, tail_id = ids[index], ids[index + 1]
        head, tail = points[head_id], points[tail_id]
        if pipe.arc is None:
            pieces.append(Pipe(f"{pipe.id}#{index}", head_id, tail_id,
                               Stroke((head, tail))))
            continue
        cx, cy, radius, start, sweep = pipe.arc
        geometry = (cx, cy, radius,
                    start + sweep * fractions[index],
                    sweep * (fractions[index + 1] - fractions[index]))
        pieces.append(Pipe(f"{pipe.id}#{index}", head_id, tail_id,
                           sample_arc(geometry, head, tail),
                           is_arc=True, arc=geometry))
    return pieces


def split_at_junctions(pipes, points, tol: float = JUNCTION_TOL) -> list[Pipe]:
    """`pipes`, with every straight run that passes THROUGH a junction cut there.

    Splitting exists for ONE reason: direction. gui/pnid_flow.py orients a pipe
    from its lower-potential endpoint to its higher one, so a tee landing in
    the MIDDLE of a drawn run is never consulted and the whole run gets a
    single arrow -- wrong whenever gas enters from both ends and leaves through
    the tee, which is every converging junction on the way to the vacuum pump.
    Cutting at the junction makes it an endpoint of two independently
    orientable pieces.

    ARCS ARE DELIBERATELY LEFT WHOLE, on the operator's instruction, and
    neither kind of arc in this drawing needs cutting:

      the two r=20 semicircles are LINE HOPS -- the drawing convention for one
      line crossing another WITHOUT connecting. At (540,100) a horizontal run
      passes straight through while the vertical is broken either side and
      bridged by the arc. They carry no junctions at all (the crossing has no
      shared point, which is precisely how the drawing says "no connection"),
      so they were never candidates and nothing here changes that.

      the two r=340 semicircles are the CHAMBER's own wall. Their interior
      junctions are the four nozzles where feed lines land on the vessel. Those
      are real connections, but they do not need a cut to work: connectivity
      comes from junction snapping in pnid_flow, not from splitting, so the
      segment graph is identical either way. Direction along a vessel wall is
      not a claim worth making -- gas arriving at a nozzle enters the CHAMBER,
      it does not travel around the shell to get there -- so cutting the wall
      into arcs that each get their own arrow would animate a transport that
      is not happening.

    Idempotent: a split pipe's junctions are its own endpoints, and endpoints
    are never interior, so re-running this changes nothing.
    """
    result: list[Pipe] = []
    for pipe in pipes:
        interior = [] if pipe.arc else _interior_points(pipe, points, tol)
        result.extend(_split_pipe(pipe, points, interior) if interior else [pipe])
    return result
