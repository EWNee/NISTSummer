"""Check the P&ID decode and the schematic control panel built on it.

No hardware and no visible window -- Qt runs offscreen against a fake relay
backend, so this is safe to run anywhere.

What it covers, and why each one is worth a check:

  - the export decodes at all, and to the shape the panel expects
  - the ACTUATOR CATEGORY FILTER still yields exactly the relay-backed
    components in components.yaml. The day a re-export breaks that cover is the
    day a valve silently disappears from the panel, which is the failure this
    file exists to catch.
  - tags bind by EXACT equality. The drawing contains both "V6 (N2)" (the gas
    inlet) and "V6" (the relay-backed motor valve); a substring match would
    bind the inlet to the V6 relay and actuate a valve the operator did not
    click. Guarded explicitly.
  - arc flattening is numerically right: sampled vertices lie on the circle and
    the polyline's ends are the arc's own endpoints (a rounding slip there
    opens visible gaps at pipe joints).
  - the state machine's solid-vs-flashing rule holds. Solid yellow means
    "unconfirmed", flashing means "confirmed and moving"; an unreachable module
    must never flash. See gui/actuation.py.
  - the panel constructs and exposes one clickable chip per actuator.
  - BOTH VIEWS READ ONE STATE MACHINE. The button grid
    (gui/manual_control_panel.py) used to carry its own copy of the rules,
    and the copy drifted: its result handler ignored the `connected` flag,
    so an unacknowledged write settled the button to solid green ON while
    the schematic, on the shared controller, correctly held solid yellow.
    Two views of one rig disagreeing about whether a valve's position is
    even known is what that check exists to stop recurring.
  - FLOW PATHS. The chamber's connection to GIV/LIPV/N2IV/SPTV exists only
    because a feed line rests on the chamber arc without sharing a node with
    it, so those four are pinned by name: if the geometry in pnid_scene
    regresses, they silently detach from the vessel and every path through them
    vanishes without any error.
  - PIPE SPLITTING, and the two things it must not disturb. A drawn run that
    passes THROUGH a tee gets cut there, because pnid_flow orients a pipe from
    one of its own ENDPOINTS to the other and a junction the run merely crosses
    can never turn it round -- which drew the whole line above VRV and VP
    flowing one way when gas reaches it from both ends. The cut must leave the
    connectivity partition identical (checked against a `split=False` decode)
    and the ink identical (checked vertex by vertex, arcs included).
  - the PRESSURE model, on real operating configurations. Two open supplies
    plumbed together must NOT flow -- equal pressure is not flow, and that case
    is the whole reason for modelling pressure rather than open paths.
  - a running mixing pump drives its loop, but only when the loop is actually
    closed: a pump cannot push gas it has no way to draw.
  - the SENSING LEG rule: the chamber-to-SPT connection lights whenever SPTV is
    open -- including on a completely idle rig, which is when the operator is
    most likely to be asking whether the transducer is really on the vessel --
    and stays dark while SPTV is shut.
  - TRAVEL. A motor-ball valve takes ~15 s to move and the relay write returns
    in milliseconds, so the flow model must be pessimistic at both ends: dark
    until an open finishes, still lit until a close finishes. The close half is
    the safety-relevant one, since blanking a path early draws "isolated" over
    a line that is still carrying gas. Reversal mid-travel is covered too,
    because the panel deliberately allows it.
  - ACKNOWLEDGEMENT. A relay write that returns False reached a peer that never
    confirmed it, so neither the flow path nor the button may claim a position.
  - THE STATE SEQUENCE a whole actuation actually produces, driven through
    ActuationController end to end rather than by poking its bookkeeping: an
    acked write must REACH OPENING/CLOSING (a state that never occurs cannot
    flash, however correctly the views paint), an unacked one must stay solid
    from BUSY to UNREACHABLE, the indivisible cDAQ ignition call must stay
    solid because it has no acked-and-still-moving stretch to flash through,
    and a reversal mid-travel must own the label until ITS travel ends --
    letting the abandoned move's thread settle the label stopped the flash
    early and painted a resting color the ball had not reached.
  - DIRECTION, in both the determinate and the indeterminate cases. Gas must
    run toward the vacuum pump and away from a supply inlet; a recirculating
    mixing loop and a sensing leg must be left with NO direction rather than a
    guessed one, since a pulse running the wrong way is worse than no pulse.
  - the ATMOSPHERIC INLET rule, in both directions. It must select CV#9 beside
    VRV (so opening VRV shows air breaking the vacuum) and must select NONE of
    the eight supply-line check valves -- both halves are derived from the
    topology, and a re-export that made a supply valve look open to the room
    would inject a phantom 1-atm source part-way down a gas line.

Run:  python -m tests_manual.check_schematic_panel
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import math
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from PySide6.QtWidgets import QApplication          # noqa: E402

from gui import actuation, pnid_flow, pnid_scene     # noqa: E402
from gui.actuation import State                     # noqa: E402
from gui.manual_control_panel import ManualControlPanel         # noqa: E402
from gui.schematic_control_panel import SchematicControlPanel   # noqa: E402
from hardware.registry import Hardware              # noqa: E402

# The drawing as exported on 8/18/2026. These are not magic numbers to keep in
# sync by hand -- if a re-export changes them, that is a real change to the rig
# and the operator should be told which way it moved.
_EXPECTED_POINTS = 168
_EXPECTED_DRAWN_RUNS = 109   # 105 straight runs + 4 arcs
# ...of which 4 STRAIGHT runs pass through a tee and are cut there, at 4
# junctions in all. See check_pipe_splitting: this is a property of the
# DRAWING, so a re-export that moves a tee onto an endpoint (or off one) should
# be noticed. Arcs are never cut, whatever they carry -- see
# pnid_scene.split_at_junctions for why neither kind in this drawing needs it.
_EXPECTED_SPLIT_RUNS = 4
_EXPECTED_SPLIT_POINTS = 4
_EXPECTED_PIPES = _EXPECTED_DRAWN_RUNS + _EXPECTED_SPLIT_POINTS
_EXPECTED_COMPONENTS = 60
_EXPECTED_ACTUATORS = 24

_failures: list[str] = []


class _FakeBackend:
    """Records relay writes; `connected` drives the acked/unacked distinction."""

    def __init__(self, connected=True):
        self.calls = []
        self.connected = connected

    def set(self, relay_num, on):
        self.calls.append((relay_num, on))
        return self.connected


def check(name, condition, detail=""):
    if condition:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}" + (f" -- {detail}" if detail else ""))
        _failures.append(name)


def _hardware():
    return Hardware(_FakeBackend())


# -- decode ------------------------------------------------------------------
def check_decode(scene):
    print("decode")
    check("points decode", len(scene.points) == _EXPECTED_POINTS,
          f"got {len(scene.points)}, expected {_EXPECTED_POINTS}")
    check("pipe runs decode", len(scene.pipes) == _EXPECTED_PIPES,
          f"got {len(scene.pipes)}, expected {_EXPECTED_PIPES}")
    check("components decode", len(scene.components) == _EXPECTED_COMPONENTS,
          f"got {len(scene.components)}, expected {_EXPECTED_COMPONENTS}")
    check("every component has a category",
          all(c.category for c in scene.components))
    check("scene bounds are non-degenerate",
          scene.bounds()[2] > scene.bounds()[0] and scene.bounds()[3] > scene.bounds()[1])


def _parents(pipes):
    """{drawn run id: [its pieces, in order]}. An uncut run has one piece."""
    groups: dict[str, list] = {}
    for pipe in pipes:
        groups.setdefault(pipe.id.split("#")[0], []).append(pipe)
    return groups


def _polyline_length(stroke):
    return sum(math.dist(a, b) for a, b in zip(stroke.points, stroke.points[1:]))


def check_pipe_splitting(scene):
    """No pipe may pass THROUGH a junction, and cutting it must change nothing else.

    pnid_flow gives every scene POINT a potential and orients each pipe from its
    lower-potential END to its higher one. A junction landing in the middle of a
    drawn run is therefore never consulted about that run's direction, and the
    whole line gets one arrow -- wrong exactly when gas enters from both ends
    and leaves through the tee, which is what the run above VRV and VP does
    whenever VP is pulling on it (see check_vp_tee_direction).

    So the decode cuts such runs at their tees. Everything here is about the
    cut being invisible: same ink, same connectivity, no slivers.
    """
    print("pipe splitting")
    drawn = pnid_scene.load(split=False)
    check(f"the export draws {_EXPECTED_DRAWN_RUNS} runs", len(drawn.pipes) == _EXPECTED_DRAWN_RUNS,
          f"got {len(drawn.pipes)}")
    check(f"splitting leaves {_EXPECTED_PIPES} pipes", len(scene.pipes) == _EXPECTED_PIPES,
          f"got {len(scene.pipes)}")

    pieces = _parents(scene.pipes)
    cut = {run: parts for run, parts in pieces.items() if len(parts) > 1}
    check("4 straight runs pass through a tee", len(cut) == _EXPECTED_SPLIT_RUNS,
          f"got {sorted(cut)}")
    check("...cut at 4 junctions in all",
          sum(len(parts) - 1 for parts in cut.values()) == _EXPECTED_SPLIT_POINTS,
          f"got {sum(len(parts) - 1 for parts in cut.values())}")
    check("an uncut run keeps its id unchanged",
          all("#" not in pipe.id for run, parts in pieces.items()
              if len(parts) == 1 for pipe in parts))
    check("piece ids stay unique", len({p.id for p in scene.pipes}) == len(scene.pipes))

    # ARCS ARE NEVER CUT, on the operator's instruction, and neither kind in
    # this drawing needs it. The two r=20 semicircles are LINE HOPS -- the
    # convention for one line crossing another WITHOUT connecting -- and carry
    # no junction at all. The two r=340 semicircles are the chamber's own wall,
    # whose interior junctions are the four nozzles where feed lines land;
    # those connect through junction snapping in pnid_flow, not through a cut,
    # and a vessel wall has no transport along it to give a direction to.
    curved = {run for run, parts in cut.items() if any(p.is_arc for p in parts)}
    check("no arc is ever cut", not curved, f"got {sorted(curved)}")
    check("all four arcs survive whole",
          len([p for p in scene.pipes if p.is_arc]) == 4,
          "the two chamber semicircles and the two line hops")

    # -- no STRAIGHT run passes through a junction any more -------------------
    by_id = {p.id: p for p in scene.pipes}
    crossing = []
    for point_id, pipe_id in pnid_scene.junctions(scene):
        pipe = by_id[pipe_id]
        if pipe.is_arc:
            continue            # deliberately left whole; see above
        gap = min(math.dist(scene.points[point_id], scene.points[end])
                  for end in (pipe.start_id, pipe.end_id))
        if gap > pnid_scene.JUNCTION_TOL:
            crossing.append((point_id, pipe_id))
    check("no straight run passes through a junction", not crossing,
          f"still crossed: {crossing}")
    check("what junctions() still reports is duplicate points, and it still must",
          len(pnid_scene.junctions(scene)) > 0,
          "the export butts runs end to end at two ids on one coordinate; "
          "those cannot be split without making a zero-length pipe")

    # -- idempotent, and no slivers ------------------------------------------
    again = pnid_scene.split_at_junctions(scene.pipes, scene.points)
    check("splitting an already-split scene changes nothing",
          [p.id for p in again] == [p.id for p in scene.pipes],
          f"grew to {len(again)}")
    new = [p for p in scene.pipes if "#" in p.id]
    shortest = min(math.dist(scene.points[p.start_id], scene.points[p.end_id])
                   for p in new)
    check("no piece is near-zero-length", shortest > pnid_scene.JUNCTION_TOL,
          f"shortest piece is {shortest:g} units")

    # -- the ink is the same -------------------------------------------------
    original = {p.id: p for p in drawn.pipes}
    seams = welded = ends_on_points = 0
    worst_length = worst_radial = 0.0
    for run, parts in cut.items():
        parent = original[run]
        check(f"{run}: the pieces span the whole run",
              parts[0].start_id == parent.start_id and parts[-1].end_id == parent.end_id,
              f"{parts[0].start_id}..{parts[-1].end_id} vs "
              f"{parent.start_id}..{parent.end_id}")
        for before, after in zip(parts, parts[1:]):
            seams += 1
            # EXACT equality, not "close": two nearly-equal vertices leave a
            # hairline of background showing through at the joint.
            welded += (before.stroke.end == after.stroke.start
                       and before.end_id == after.start_id)
        for piece in parts:
            ends_on_points += (piece.stroke.start == scene.points[piece.start_id]
                               and piece.stroke.end == scene.points[piece.end_id])
        length = sum(_polyline_length(p.stroke) for p in parts)
        worst_length = max(worst_length,
                           abs(length - _polyline_length(parent.stroke)))
        if parent.arc is not None:
            cx, cy, radius, _start, _sweep = parent.arc
            check(f"{run}: every piece keeps the parent's circle",
                  all(p.arc is not None and p.arc[:3] == (cx, cy, radius)
                      for p in parts),
                  f"got {[p.arc[:3] if p.arc else None for p in parts]}")
            check(f"{run}: the pieces' sweeps add up to the parent's",
                  abs(sum(p.arc[4] for p in parts) - parent.arc[4]) < 1e-9,
                  f"got {sum(p.arc[4] for p in parts)} vs {parent.arc[4]}")
            worst_radial = max(worst_radial,
                               max(abs(math.dist((x, y), (cx, cy)) - radius)
                                   for p in parts for x, y in p.stroke.points))

    check("every seam is a single shared vertex", welded == seams,
          f"{seams - welded} of {seams} seams left a gap")
    check("every piece ends on its own points' coordinates",
          ends_on_points == sum(len(p) for p in cut.values()))
    check("the pieces draw the same length of pipe as the run did",
          worst_length < 0.1, f"worst run differs by {worst_length:g} units")
    check("no split piece is curved, so no curvature was re-derived",
          worst_radial == 0.0,
          "arcs are never cut; see pnid_scene.split_at_junctions")

    # The real invariant now that arcs are left whole: they must come out of a
    # split scene byte-for-byte identical to an unsplit one. A vessel wall or a
    # line hop that shifted even slightly would be a rendering regression with
    # no flow meaning at all.
    drawn_arcs = {p.id: p for p in pnid_scene.load(split=False).pipes if p.is_arc}
    split_arcs = {p.id: p for p in scene.pipes if p.is_arc}
    check("splitting leaves every arc untouched",
          set(drawn_arcs) == set(split_arcs)
          and all(split_arcs[i].arc == drawn_arcs[i].arc
                  and split_arcs[i].stroke.points == drawn_arcs[i].stroke.points
                  for i in drawn_arcs),
          f"{sorted(set(drawn_arcs) ^ set(split_arcs))} differ")


def check_actuator_cover(scene, hardware):
    """The category filter must cover components.yaml's actuators exactly."""
    print("actuator cover")
    tags = set(scene.actuator_tags())
    check("actuator count", len(tags) == _EXPECTED_ACTUATORS,
          f"got {len(tags)}, expected {_EXPECTED_ACTUATORS}")

    # Everything relay-backed EXCEPT the ignition group, which is electrical
    # and by nature absent from a plumbing drawing.
    expected = {c.label for c in hardware.actuators()
                if getattr(c, "group", None) != "ignition"}
    check("no plumbing component is missing a symbol", expected <= tags,
          f"missing from drawing: {sorted(expected - tags)}")
    check("no symbol lacks a components.yaml entry",
          all(tag in hardware for tag in tags),
          f"unknown tags: {sorted(t for t in tags if t not in hardware)}")


def check_tag_collision(scene, hardware):
    """"V6 (N2)" is the gas inlet; "V6" is the relay-backed valve. Never confuse them."""
    print("tag collision")
    all_tags = {c.tag for c in scene.components}
    check('drawing really does contain both "V6" and "V6 (N2)"',
          "V6" in all_tags and "V6 (N2)" in all_tags)

    inlets = [c for c in scene.components if c.tag == "V6 (N2)"]
    check("the gas inlet is NOT classified as an actuator",
          inlets and not inlets[0].is_actuator)
    check('"V6 (N2)" is not a components.yaml label', "V6 (N2)" not in hardware)

    bound = pnid_scene.bind_actuators(scene, hardware)
    check("every actuator binds", len(bound) == _EXPECTED_ACTUATORS,
          f"bound {len(bound)} of {_EXPECTED_ACTUATORS}")
    v6 = bound.get("V6")
    check("V6 binds to the motor valve symbol, not the inlet",
          v6 is not None and v6.category == "Motor 2-Way Valve",
          f"got {v6.category if v6 else None}")


def check_arc_flattening():
    """Sampled vertices on the circle; endpoints exact."""
    print("arc flattening")
    x1, y1, x2, y2 = 0.0, 0.0, 100.0, 0.0
    stroke = pnid_scene.flatten_arc(x1, y1, x2, y2, 1.0)   # bulge 1 = semicircle
    check("semicircle flattens", stroke is not None)
    if stroke is None:
        return
    check("start endpoint is exact", stroke.start == (x1, y1))
    check("end endpoint is exact", stroke.end == (x2, y2))

    geometry = pnid_scene.arc_geometry(x1, y1, x2, y2, 1.0)
    cx, cy, radius, _start, sweep = geometry
    check("bulge 1 sweeps 180 degrees", abs(abs(sweep) - math.pi) < 1e-9,
          f"swept {math.degrees(sweep):.3f} deg")
    check("radius is half the chord", abs(radius - 50.0) < 1e-9, f"got {radius}")
    worst = max(abs(math.hypot(x - cx, y - cy) - radius) for x, y in stroke.points)
    check("every sampled vertex lies on the circle", worst < 1e-6,
          f"worst deviation {worst:g}")

    check("degenerate arc yields nothing",
          pnid_scene.flatten_arc(0.0, 0.0, 0.0, 0.0, 1.0) is None)


# -- state machine -----------------------------------------------------------
def check_state_machine():
    """Solid yellow means unconfirmed; flashing yellow means moving."""
    print("state machine")
    hardware = _hardware()
    controller = actuation.ActuationController(hardware)

    check("a resting closed valve is OFF", controller.state_of("V1") is State.OFF)

    # Mid-actuation, before the write is acked: solid, never flashing.
    controller._busy.add("V1")
    controller._busy_elevating["V1"] = True
    check("unacked write is BUSY (solid)", controller.state_of("V1") is State.BUSY)
    on_phase = actuation.colors_for(State.BUSY, True)
    off_phase = actuation.colors_for(State.BUSY, False)
    check("BUSY does not flash", on_phase == off_phase,
          f"{on_phase} vs {off_phase}")

    # Acked: now it may flash, previewing where it is headed.
    controller._busy_connected["V1"] = True
    check("acked opening write is OPENING", controller.state_of("V1") is State.OPENING)
    check("OPENING flashes toward green",
          actuation.colors_for(State.OPENING, True)
          != actuation.colors_for(State.OPENING, False))
    controller._busy_elevating["V1"] = False
    check("acked closing write is CLOSING", controller.state_of("V1") is State.CLOSING)

    controller._busy.clear()
    controller._busy_connected.clear()
    controller._busy_elevating.clear()

    controller._unreachable.add("V1")
    check("a failed write leaves UNREACHABLE", controller.state_of("V1") is State.UNREACHABLE)
    check("UNREACHABLE does not flash",
          actuation.colors_for(State.UNREACHABLE, True)
          == actuation.colors_for(State.UNREACHABLE, False))
    check("UNREACHABLE reads as solid yellow, same as BUSY",
          actuation.COLORS[State.UNREACHABLE] == actuation.COLORS[State.BUSY])

    check("locking blocks toggles", _toggle_is_blocked_when_locked())

    # A finished actuation settles by _on_result, and `connected` decides where
    # it settles. An unacked write is not a confirmed position, so it must land
    # on UNREACHABLE (solid yellow) rather than ON -- the same claim the flash
    # rules refuse to make mid-travel, held after the travel ends.
    controller = actuation.ActuationController(_hardware())
    controller._on_result("V1", 0, True, True, "")
    check("an acknowledged write settles to a known state",
          controller.state_of("V1") is State.OFF)
    controller._on_result("V1", 0, True, False, "")
    check("an UNacknowledged write settles to UNREACHABLE, not ON",
          controller.state_of("V1") is State.UNREACHABLE,
          f"got {controller.state_of('V1')}")
    controller._on_result("V1", 0, True, True, "")
    check("a later acknowledged write clears it",
          controller.state_of("V1") is State.OFF)


def _toggle_is_blocked_when_locked():
    hardware = _hardware()
    backend = hardware._components["V1"]._backend
    controller = actuation.ActuationController(hardware)
    controller.lock()
    controller.toggle("V1")
    return not backend.calls


def check_colors_pair_ink():
    """Every state color carries an explicit ink color -- never inherited."""
    print("colors")
    check("every state has a color", set(actuation.COLORS) == set(State))
    check("every state pairs background with explicit ink",
          all(len(v) == 2 and v[1].startswith("#") for v in actuation.COLORS.values()))


# -- widget ------------------------------------------------------------------
def check_panel(hardware):
    print("panel")
    panel = SchematicControlPanel(hardware)
    check("one clickable chip per actuator", len(panel._chips) == _EXPECTED_ACTUATORS,
          f"got {len(panel._chips)}")
    check("chips are exactly the bound actuators",
          set(panel._chips) == set(pnid_scene.bind_actuators(panel._pnid, hardware)))
    check("scene has items", len(panel._scene.items()) > 0)

    panel.lock("test")
    check("lock reaches the controller", panel._controller.locked)
    check("lock is visible in the title", "LOCKED" in panel.title())
    panel.unlock()
    check("unlock clears it", not panel._controller.locked and "LOCKED" not in panel.title())

    # -- state actually reaches the pixels ----------------------------------
    # Driven through the controller's own bookkeeping rather than a real click,
    # so there is no actuation thread to race: this checks the view<->controller
    # binding, which is what a click ultimately depends on.
    controller = panel._controller
    chip = panel._chips["V1"]

    def chip_color():
        return chip.brush().color().name().lower()

    def expected(state, flash_on):
        return actuation.colors_for(state, flash_on)[0].lower()

    panel._repaint_states()
    check("a closed valve paints OFF", chip_color() == expected(State.OFF, False),
          f"chip {chip_color()} vs {expected(State.OFF, False)}")

    hardware["V1"]._elevated = True
    panel._repaint_states()
    check("an open valve paints ON", chip_color() == expected(State.ON, False),
          f"chip {chip_color()} vs {expected(State.ON, False)}")

    controller._busy.add("V1")
    controller._busy_elevating["V1"] = True
    panel._repaint_states()
    check("an unacked write paints solid BUSY",
          chip_color() == expected(State.BUSY, controller.flash_on))

    controller._busy_connected["V1"] = True
    controller._flash_on = False
    panel._repaint_states()
    off_phase = chip_color()
    controller._flash_on = True
    panel._repaint_states()
    on_phase = chip_color()
    check("an acked opening write alternates between two colors", off_phase != on_phase,
          f"both phases painted {off_phase}")
    check("the opening flash previews green",
          on_phase == expected(State.OPENING, True), f"got {on_phase}")

    controller._busy.clear()
    controller._busy_connected.clear()
    controller._unreachable.add("V1")
    controller._flash_on = False
    panel._repaint_states()
    unreachable_off = chip_color()
    controller._flash_on = True
    panel._repaint_states()
    check("an unreachable device never flashes", unreachable_off == chip_color(),
          "solid yellow is what distinguishes unreachable from travelling")


# -- the other view ----------------------------------------------------------
def check_button_grid():
    """The button grid must READ the shared state machine, not keep a copy.

    Its own hardware, because the checks above deliberately leave V1 open and
    this one starts from a resting rig.
    """
    print("button grid")
    backend = _FakeBackend()
    hardware = Hardware(backend)  # use the rig's configured relay map
    controller = actuation.ActuationController(hardware)
    grid = ManualControlPanel(hardware, controller=controller)
    schematic = SchematicControlPanel(hardware, controller=controller)

    # The duplicate that drifted, named piece by piece so re-growing any part
    # of it fails here rather than on the bench.
    for attr in ("_busy", "_busy_elevating", "_busy_connected", "_busy_gen",
                 "_unreachable", "_actuate", "_on_result"):
        check(f"the grid keeps no private {attr}", not hasattr(grid, attr),
              "a second copy of the state machine is exactly what drifted")

    check("both views share one controller",
          grid._controller is schematic._controller is controller)
    check("every chip on the schematic also has a button in the grid",
          set(schematic._chips) <= set(grid._buttons),
          f"missing {sorted(set(schematic._chips) - set(grid._buttons))}")

    def button_color(label="V1"):
        style = grid._buttons[label].styleSheet()
        return style.split("background-color:", 1)[1].split(";")[0].strip().lower()

    def chip_color(label="V1"):
        return schematic._chips[label].brush().color().name().lower()

    def repaint():
        grid._refresh_states()
        schematic._repaint_states()

    yellow = actuation.COLORS[State.BUSY][0].lower()
    green = actuation.COLORS[State.ON][0].lower()
    grey = actuation.COLORS[State.OFF][0].lower()

    repaint()
    check("a closed valve paints OFF", button_color() == grey, f"got {button_color()}")

    hardware["V1"]._elevated = True
    repaint()
    check("an open valve paints ON", button_color() == green, f"got {button_color()}")

    # The regression itself. The valve HAS latched open and the travel wait HAS
    # finished; the only thing missing is the module's acknowledgement. That is
    # enough to make the position unknown, so the button may not report one.
    controller._on_result("V1", 0, True, True, "")
    repaint()
    check("an acknowledged write settles the button to a known state",
          button_color() == green, f"got {button_color()}")

    controller._on_result("V1", 0, True, False, "")
    repaint()
    check("an UNacknowledged write leaves the button solid yellow, not green",
          button_color() == yellow, f"got {button_color()}")
    check("...and both views say so, which one controller guarantees",
          button_color() == chip_color(),
          f"button {button_color()} vs chip {chip_color()}")

    controller._flash_on = not controller._flash_on
    repaint()
    check("...and it stays solid, because solid is what 'unconfirmed' looks like",
          button_color() == yellow, f"got {button_color()}")

    controller._on_result("V1", 0, True, True, "")
    repaint()
    check("a later acknowledged write clears it", button_color() == green,
          f"got {button_color()}")

    # Locking is the controller's, so either view locks both surfaces.
    schematic.lock("test")
    repaint()
    check("locking through the other view disables the grid's buttons",
          not any(b.isEnabled() for b in grid._buttons.values()))
    schematic.unlock()
    repaint()
    check("unlocking re-enables configured buttons only",
          all(b.isEnabled() == controller.is_configured(label)
              for label, b in grid._buttons.items()))
    check("LFGV is enabled in the grid and displayed as relay 22 on the schematic",
          grid._buttons["LFGV"].isEnabled()
          and "relay 22" in schematic._chips["LFGV"].toolTip())

    def settle_click():
        deadline = time.monotonic() + 2.0
        while controller.is_running and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.005)
        repaint()

    grid._buttons["LFGV"].click()
    settle_click()
    check("the grid opens LFGV on relay 22 and both views show it open",
          backend.calls == [(22, True)] and hardware["LFGV"].is_elevated
          and button_color("LFGV") == chip_color("LFGV") == green,
          f"relay writes: {backend.calls}")

    schematic._on_chip_clicked("LFGV")
    settle_click()
    check("the schematic closes LFGV on relay 22 and both views show it closed",
          backend.calls == [(22, True), (22, False)] and not hardware["LFGV"].is_elevated
          and button_color("LFGV") == chip_color("LFGV") == grey,
          f"relay writes: {backend.calls}")


# -- flashing, end to end ----------------------------------------------------
# Short enough to keep this check quick, long enough to span several 250 ms
# ticks. The real bench uses timings.yaml's 15 s motor-valve travel.
_TEST_TRAVEL_SEC = 0.8
_TEST_TIMINGS = {"global": {"motor_valve_open_sec": _TEST_TRAVEL_SEC,
                            "motor_valve_close_sec": _TEST_TRAVEL_SEC}}


def _observe_flash(app, connected, start_open, seconds=0.5, raises=False):
    """Click V1 and collect every (chip, mark) color pair painted during travel.

    Goes through the real click path and the real 250 ms timer rather than
    poking controller internals, because the thing being checked here is that
    a click actually produces the flash an operator relies on -- the unit-level
    assertions above can all pass while the view never repaints.
    """
    class _Backend:
        def set(self, relay_num, on):
            # Two distinct failure shapes, per hardware/components.py::AC._send:
            # RAISING means the module could not be reached at all, while
            # returning False means the write went out but was not
            # acknowledged. Only the first ends in UNREACHABLE; the second
            # merely suppresses the flash, because "moving" is exactly what we
            # cannot confirm.
            if raises:
                raise OSError("simulated: module unreachable")
            return connected

    hardware = Hardware(_Backend(), timings=_TEST_TIMINGS)
    panel = SchematicControlPanel(hardware)
    panel.resize(900, 600)
    panel.show()
    for _ in range(5):
        app.processEvents()

    if start_open:
        hardware["V1"]._elevated = True
    chip, mark = panel._chips["V1"], panel._marks["V1"]

    panel._on_chip_clicked("V1")
    seen = set()
    started = time.time()
    while time.time() - started < seconds:
        app.processEvents()
        time.sleep(0.02)
        seen.add((chip.brush().color().name().lower(),
                  mark.pen().color().name().lower()))
    panel.hide()
    # Held past the return: this deliberately stops watching part-way through
    # the travel, so the worker thread is still sleeping and will emit _result
    # on the panel's controller afterwards. Letting the panel be collected
    # first deletes that QObject underneath the thread, and PySide6 raises
    # "Signal source has been deleted" on it -- a traceback in the output of a
    # check that actually passed.
    _live_panels.append(panel)
    return seen


#: See _observe_flash: panels outlive the observation window on purpose.
_live_panels: list = []


def check_flashing(app):
    """The distinction the operator's safety rests on, exercised for real."""
    print("flashing (end to end)")
    yellow = actuation.COLORS[State.BUSY][0].lower()
    green = actuation.COLORS[State.ON][0].lower()
    grey = actuation.COLORS[State.OFF][0].lower()

    opening = _observe_flash(app, connected=True, start_open=False)
    chips = {c for c, _ in opening}
    check("opening flashes", len(chips) > 1, f"only ever painted {chips}")
    check("opening flashes yellow<->green", chips == {yellow, green}, f"got {chips}")
    check("the valve mark flashes in step with its button",
          all(c == m for c, m in opening),
          f"chip and mark disagreed: {sorted(opening)}")

    closing = _observe_flash(app, connected=True, start_open=True)
    chips = {c for c, _ in closing}
    check("closing flashes yellow<->grey", chips == {yellow, grey}, f"got {chips}")

    # The one that matters most: an unconfirmed write must NOT flash while it
    # travels, or "I cannot confirm this valve is moving" reads to the operator
    # as "this valve is definitely moving".
    unacked = _observe_flash(app, connected=False, start_open=False)
    chips = {c for c, _ in unacked}
    check("an unacked write stays SOLID yellow while travelling",
          chips == {yellow}, f"got {chips}")
    check("the mark stays solid too", {m for _, m in unacked} == {yellow})

    # A write that RAISES is the harder failure -- the module could not be
    # reached at all -- and must still be solid yellow after travel finishes,
    # rather than snapping to a green/grey state nobody confirmed. Observed
    # past the travel time so it covers the resting state, not just travel.
    dead = _observe_flash(app, connected=False, start_open=False,
                          seconds=_TEST_TRAVEL_SEC + 0.4, raises=True)
    chips = {c for c, _ in dead}
    check("an unreachable module never leaves solid yellow, even at rest",
          chips == {yellow}, f"got {chips}")


# -- the state machine, driven through a whole actuation ---------------------
# check_flashing above watches PIXELS on one path. These watch the STATE
# SEQUENCE on every path a click can take, which is where the two views agree
# or drift: a state that is never OPENING/CLOSING cannot flash in either of
# them, no matter how correctly they paint.


class _FakeIgnition:
    """IgnitionSystem's manual surface, minus the cDAQ.

    The point of the fake is what it does NOT have: any way to acknowledge.
    energize_relay/de_energize_relay return a DptTrace or None -- never a
    module ack -- exactly like hardware/hvps_ignition_stub.py, and they take
    real time (arm the DPT, fire, read the capture back).
    """

    def __init__(self, duration):
        self._duration = duration
        self.is_charging = True

    def energize_relay(self):
        time.sleep(self._duration)
        self.is_charging = False
        return None

    def de_energize_relay(self):
        time.sleep(self._duration)
        self.is_charging = True
        return None


def _observe_states(app, controller, label, seconds, click_again_at=None):
    """Every State the controller reports for `label`, in order, timestamped.

    Drives the real toggle -> worker thread -> _result path and pumps the real
    250 ms tick, so nothing here depends on poking the bookkeeping by hand.
    """
    seen = []
    started = time.monotonic()
    clicked_again = click_again_at is None
    controller.toggle(label)
    while True:
        elapsed = time.monotonic() - started
        if elapsed >= seconds:
            break
        if not clicked_again and elapsed >= click_again_at:
            controller.toggle(label)
            clicked_again = True
        app.processEvents()
        state = controller.state_of(label)
        if not seen or seen[-1][0] is not state:
            seen.append((state, elapsed))
        time.sleep(0.01)
    return seen


def check_actuation_states(app):
    """An acked write must REACH a flashing state; an unacked one must not."""
    print("actuation states (end to end)")

    # Every controller built here is kept alive to the end of the function.
    # Dropping one while its worker thread is still sitting out a travel time
    # kills the QObject the thread is about to emit _result on, and PySide6
    # raises "Signal source has been deleted" on that thread -- noise in the
    # output that has nothing to do with the check that produced it.
    alive = []

    def controller_for(hardware, **kwargs):
        made = actuation.ActuationController(hardware, **kwargs)
        alive.append(made)
        return made

    def states(seen):
        return [s for s, _ in seen]

    # 1. The ordinary case. Solid yellow is allowed only for the sliver before
    #    the write comes back; the travel itself has to flash.
    controller = controller_for(_travel_hardware(travel_sec=_TEST_TRAVEL_SEC))
    seen = _observe_states(app, controller, "V1", _TEST_TRAVEL_SEC + 0.3)
    check("an acked open reaches OPENING (flashing), not just BUSY",
          State.OPENING in states(seen), f"got {[s.name for s in states(seen)]}")
    check("...and only ever passes through BUSY on the way",
          set(states(seen)) <= {State.BUSY, State.OPENING, State.ON},
          f"got {[s.name for s in states(seen)]}")
    check("...and settles ON, because the write was acknowledged",
          states(seen)[-1] is State.ON, f"got {states(seen)[-1].name}")

    controller = controller_for(_travel_hardware(travel_sec=_TEST_TRAVEL_SEC))
    controller._hw["V1"]._elevated = True
    seen = _observe_states(app, controller, "V1", _TEST_TRAVEL_SEC + 0.3)
    check("an acked close reaches CLOSING (flashing)",
          State.CLOSING in states(seen), f"got {[s.name for s in states(seen)]}")

    # 2. The safety case, unchanged and non-negotiable: a write the module
    #    never confirmed is SOLID for the whole travel and stays solid after.
    controller = controller_for(_travel_hardware(connected=False,
                                                travel_sec=_TEST_TRAVEL_SEC))
    seen = _observe_states(app, controller, "V1", _TEST_TRAVEL_SEC + 0.3)
    check("an unacked write never reaches a flashing state",
          not ({State.OPENING, State.CLOSING} & set(states(seen))),
          f"got {[s.name for s in states(seen)]}")
    check("an unacked write is BUSY (solid) while travelling",
          states(seen)[0] is State.BUSY, f"got {states(seen)[0].name}")
    check("...and latches UNREACHABLE (solid) rather than claiming a position",
          states(seen)[-1] is State.UNREACHABLE, f"got {states(seen)[-1].name}")

    # 3. The ignition path, pinned so nobody "fixes" it into flashing. It is
    #    ONE cDAQ call with no ack channel and no travel after it, so there is
    #    no stretch that is provably "acked and still moving" -- solid yellow
    #    while it is in flight, then a confirmed state once it returns.
    hardware = _travel_hardware()
    controller = controller_for(hardware, ignition=_FakeIgnition(_TEST_TRAVEL_SEC))
    seen = _observe_states(app, controller, "IGT_IGB", _TEST_TRAVEL_SEC + 0.3)
    check("an indivisible ignition call stays SOLID while in flight",
          not ({State.OPENING, State.CLOSING} & set(states(seen))),
          f"got {[s.name for s in states(seen)]}")
    check("...and settles to a known state, not UNREACHABLE",
          states(seen)[-1] is State.ON, f"got {states(seen)[-1].name}")

    # 4. Reversing mid-travel, which the panel deliberately allows. The
    #    abandoned move's worker finishes FIRST (it started first); if it
    #    settles the label, the flash stops and a resting color is painted
    #    while the ball is still swinging.
    controller = controller_for(_travel_hardware(travel_sec=_TEST_TRAVEL_SEC))
    reverse_at = _TEST_TRAVEL_SEC / 2
    seen = _observe_states(app, controller, "V1", _TEST_TRAVEL_SEC + reverse_at + 0.3,
                           click_again_at=reverse_at)
    check("a reversal reaches its own flashing state",
          State.CLOSING in states(seen), f"got {[s.name for s in states(seen)]}")
    settled = [t for s, t in seen if s in (State.ON, State.OFF)]
    check("the abandoned move does not settle the reversal early",
          settled and settled[0] >= _TEST_TRAVEL_SEC + reverse_at - 0.1,
          f"settled at {settled[0]:.2f}s; the reversal's own travel ends at "
          f"{_TEST_TRAVEL_SEC + reverse_at:.2f}s" if settled else "never settled")
    check("...and the reversal settles CLOSED, the direction last commanded",
          states(seen)[-1] is State.OFF, f"got {states(seen)[-1].name}")


# -- flow paths --------------------------------------------------------------
def _flow_hardware():
    """Hardware with real timings, so three-way state names resolve as on the bench."""
    import yaml
    with open(_ROOT / "config" / "timings.yaml", encoding="utf-8") as fh:
        timings = yaml.safe_load(fh)
    return Hardware(_FakeBackend(), timings=timings)


def _flowing(network, opens):
    """Actuator tags carrying flow with exactly `opens` elevated.

    Hand valves and the scrubber are filtered out of the result: BV/CV/NV share
    tags across eight instances each, so they carry no information here. The
    full, unfiltered set is still on the returned state, which is how the
    vacuum-relief checks below can ask about "CV" specifically.
    """
    hardware = _flow_hardware()
    for label in opens:
        hardware[label]._elevated = True
    state = network.solve(hardware)
    return state, {t for t in state.components
                   if t not in ("BV", "CV", "NV", "HF SCRUBBER")}


def check_flow_topology(network):
    print("flow topology")
    check("the chamber was found", network.chamber is not None)
    check("all nine supply inlets are sources",
          len(network.sources - network.atmospheric_sources) == 9,
          f"got {len(network.sources - network.atmospheric_sources)}")
    check("VP and the scrubber are sinks", len(network.sinks) >= 2)

    # -- the atmospheric inlet ----------------------------------------------
    # "A check valve with nothing on its upstream side is open to the room" is
    # a derived rule, so BOTH halves need pinning: it must find CV#9 beside
    # VRV, and it must find nothing else. A supply-line check valve wrongly
    # selected would put a phantom 1 atm source part-way down a gas line, which
    # is a far worse lie than the missing highlight this rule fixes.
    check("exactly one atmospheric source", len(network.atmospheric_sources) == 1,
          f"got segments {sorted(network.atmospheric_sources)}")
    check_valves = [d for d in network.devices if d.category == "Check Valve"]
    atmospheric = [d for d in check_valves
                   if d.flow_from and d.ports[d.flow_from] in network.atmospheric_sources]
    check("the atmospheric source belongs to a check valve", len(atmospheric) == 1,
          f"got {len(atmospheric)}")
    if atmospheric:
        relief = atmospheric[0]
        # Verified, not assumed: air must run from the dead end INTO the rig.
        # portR -> portL is the opposite of the drawn arrow (see pnid_flow's
        # docstring); if a re-export ever flipped it, the relief valve would
        # silently vent the rig to the room instead of admitting air.
        check("the relief valve admits air portR -> portL",
              (relief.flow_from, relief.flow_to) == ("portR", "portL"),
              f"got {relief.flow_from} -> {relief.flow_to}")
        upstream = [c.tag for c, _n
                    in network.ports_on_segment.get(relief.ports[relief.flow_from], ())
                    if c.id != relief.id]
        check("its upstream side really is a bare dead end", not upstream,
              f"also on that segment: {upstream}")
        downstream = [c.tag for c, _n
                      in network.ports_on_segment.get(relief.ports[relief.flow_to], ())
                      if c.id != relief.id]
        check("it discharges into VRV, so this is CV#9", downstream == ["VRV"],
              f"got {downstream}")

    supply = [d for d in check_valves if d not in atmospheric]
    check("the other eight check valves are the supply lines", len(supply) == 8,
          f"got {len(supply)}")
    check("no supply check valve became an atmospheric source",
          all(d.ports[d.flow_from] not in network.sources for d in supply if d.flow_from),
          "a phantom 1 atm source inside a gas line")

    # -- the sensing leg -----------------------------------------------------
    check("exactly one sensing leg", len(network.sensing_legs) == 1,
          f"got {network.sensing_legs}")
    if network.sensing_legs:
        leg = network.sensing_legs[0]
        check("the sensing leg is SPT isolated by SPTV",
              (leg.instrument_tag, leg.gate_tag) == ("SPT", "SPTV"),
              f"got {leg.instrument_tag} behind {leg.gate_tag}")
        check("the sensing leg's far side is the chamber itself",
              leg.far_segment == network.chamber,
              f"got segment {leg.far_segment}, chamber is {network.chamber}")

    # Four of the chamber's six connections are implicit junctions. If the
    # snapping regresses, GIV/LIPV/N2IV/SPTV silently detach from the vessel
    # and every path through them disappears -- so pin it explicitly.
    chamber_ports = [d.tag for d in network.devices
                     if network.chamber in d.ports.values()]
    for tag in ("GIV", "LIPV", "N2IV", "SPTV", "MPIV", "PVV"):
        check(f"{tag} reaches the chamber", tag in chamber_ports,
              "junction snapping may have regressed")

    for tag in ("MP31", "MP32"):
        device = next(d for d in network.devices if d.tag == tag)
        check(f"{tag}: common port is the perpendicular one",
              device.common_port == "bPort", f"got {device.common_port}")
        check(f"{tag}: mixing side resolves to the pump",
              device.mixing_port is not None and device.alternate_port is not None)


def check_flow_scenarios(network):
    """The pressure model, exercised on real operating configurations."""
    print("flow scenarios")

    state, tags = _flowing(network, [])
    check("nothing open means no flow", not tags, f"got {sorted(tags)}")
    # The vacuum-relief inlet is a permanent source, so "nothing open" is also
    # the check that it cannot leak into the drawing on its own.
    check("the atmospheric inlet is inert behind a shut VRV",
          "CV" not in state.components, f"got {sorted(state.components)}")

    # Two supplies open to each other is equal pressure, NOT flow. This is the
    # case that justifies modelling pressure at all rather than open-path.
    _state, tags = _flowing(network, ["V2", "V5"])
    check("two open supplies alone do not flow", not tags, f"got {sorted(tags)}")

    # V1-V8 are the highest pressure in the rig, so a single one of them fills
    # whatever it reaches -- through HFGV here -- even with GIV shut between
    # it and the chamber. One source into its own dead end is unambiguous;
    # see DEAD VOLUMES in gui/pnid_flow.py. The chamber itself must stay
    # completely uninvolved: GIV shut is exactly where this fill stops.
    state, tags = _flowing(network, ["V2", "HFGV"])
    check("a supply dead-ended at a shut GIV fills up to it, and no further",
          {"V2", "HFGV"} <= tags and "GIV" not in tags, f"got {sorted(tags)}")
    check("...with the chamber completely uninvolved",
          network.chamber not in state.segments
          and not state.chamber_is_source and not state.chamber_is_sink)

    state, tags = _flowing(network, ["V2", "HFGV", "GIV"])
    check("FILL lights the supply through to the chamber",
          {"V2", "HFGV", "GIV", "MP31"} <= tags, f"got {sorted(tags)}")
    check("FILL reads the chamber as filling",
          state.chamber_is_sink and not state.chamber_is_source)

    state, tags = _flowing(network, ["VP", "MVV", "MPIV"])
    check("EVACUATE lights chamber through to the pump",
          {"VP", "MVV", "MPIV", "MP32"} <= tags, f"got {sorted(tags)}")
    check("EVACUATE reads the chamber as venting",
          state.chamber_is_source and not state.chamber_is_sink)

    state, tags = _flowing(network, ["PVV"])
    check("PVV alone vents the chamber to the scrubber", "PVV" in tags)
    check("venting reads as chamber-as-source", state.chamber_is_source)

    state, _tags = _flowing(network, ["V2", "HFGV", "GIV", "VP", "MVV", "MPIV"])
    check("filling and evacuating at once is reported as BOTH",
          state.chamber_is_source and state.chamber_is_sink,
          "this is a real and usually unintended condition")

    # -- SPT's sensing leg ---------------------------------------------------
    # No flow ever passes through a gauge, so the strict rules leave this stub
    # dark whatever SPTV is doing. What the operator needs to see is whether
    # the transducer is coupled to the vessel, and the answer to THAT depends
    # on SPTV and nothing else -- a gauge sits at chamber pressure the moment
    # its isolation valve opens, live path or no live path.
    leg = network.sensing_legs[0] if network.sensing_legs else None

    state, tags = _flowing(network, ["V2", "HFGV", "GIV"])
    check("a shut SPTV leaves the gauge leg dark",
          "SPT" not in tags and (leg is None or leg.segment not in state.segments),
          f"got {sorted(tags)}")

    state, tags = _flowing(network, ["V2", "HFGV", "GIV", "SPTV"])
    check("an open SPTV shows SPT reading the filling chamber",
          {"SPT", "SPTV"} <= tags, f"got {sorted(tags)}")
    check("the gauge leg's own pipe is highlighted too",
          leg is not None and leg.segment in state.segments,
          "the highlight has to reach the pipes, not just the tag list")

    state, tags = _flowing(network, ["VP", "MVV", "MPIV", "SPTV"])
    check("the gauge follows the chamber while it is evacuating too",
          {"SPT", "SPTV"} <= tags, f"got {sorted(tags)}")

    # The case that drove the rule: NOTHING else is open. Nothing is on a live
    # path, so an earlier version that copied the far side's highlight left the
    # gauge dark here -- at exactly the moment the operator is most likely to
    # be asking "am I actually reading the vessel?". The coupling is real
    # whatever the rest of the rig is doing, so it is drawn whatever the rest
    # of the rig is doing.
    state, tags = _flowing(network, ["SPTV"])
    check("SPTV open on a still chamber still shows the gauge on the vessel",
          {"SPT", "SPTV"} <= tags, f"got {sorted(tags)}")
    check("and it reaches the chamber's own pipes, not just the stub",
          leg is not None and {leg.segment, leg.far_segment} <= state.segments,
          "the chamber must light too -- half a connection is not a connection")
    check("the chamber is where that connection lands",
          leg is not None and leg.far_segment == network.chamber)
    # The negative half. A shut SPTV means the gauge is isolated, and the panel
    # must say so: no highlight anywhere on the leg.
    state, tags = _flowing(network, [])
    check("a shut SPTV on an idle rig leaves the leg dark",
          not tags and (leg is None or leg.segment not in state.segments),
          f"got {sorted(tags)}")

    # -- the vacuum-relief inlet --------------------------------------------
    state, tags = _flowing(network, ["VRV"])
    check("opening VRV admits air toward the vacuum line",
          "VRV" in tags and "CV" in state.components, f"got {sorted(tags)}")

    state, _tags = _flowing(network, ["VRV", "MVV", "MPIV"])
    check("air through VRV reads as breaking the chamber's vacuum",
          state.chamber_is_sink,
          "1 atm on the relief line should show as filling the chamber")


def check_flow_mixing_loop(network):
    """A running pump is its own pressure difference -- but only in a closed loop."""
    print("flow mixing loop")
    hardware = _flow_hardware()
    for label in ("MP", "MPIV", "GIV", "MP31", "MP32"):
        hardware[label]._elevated = True     # both three-ways to the mixing line
    tags = {t for t in network.solve(hardware).components
            if t not in ("BV", "CV", "NV", "HF SCRUBBER")}
    check("a running MP drives the mixing loop",
          {"MP", "MP31", "MP32", "MPIV", "GIV"} <= tags, f"got {sorted(tags)}")

    hardware = _flow_hardware()
    for label in ("MPIV", "GIV", "MP31", "MP32"):
        hardware[label]._elevated = True     # loop routed, pump stopped
    check("a stopped MP drives nothing",
          not {t for t in network.solve(hardware).components
               if t not in ("BV", "CV", "NV", "HF SCRUBBER")})

    # The guard: a pump cannot push gas it has no way to draw.
    hardware = _flow_hardware()
    for label in ("MP", "MPIV", "GIV", "MP32"):
        hardware[label]._elevated = True     # MP31 left on the manifold side
    check("a running MP with a dead-ended inlet drives nothing",
          not {t for t in network.solve(hardware).components
               if t not in ("BV", "CV", "NV", "HF SCRUBBER")},
          "the loop is not closed, so the pump is not a driver")


# -- travel and acknowledgement ----------------------------------------------
# Short wall-clock travel for tests that exercise the real actuation worker.
_FLOW_TRAVEL_SEC = 0.4


class _SkipWaitsContext:
    """The one RunContext attribute AC._flow_travel_sec looks at."""

    skip_waits = True


def _travel_hardware(*, connected=True, travel_sec=_FLOW_TRAVEL_SEC):
    return Hardware(_FakeBackend(connected),
                    timings={"global": {"motor_valve_open_sec": travel_sec,
                                        "motor_valve_close_sec": travel_sec}})


class _TravelClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@patch("hardware.components.time", new_callable=_TravelClock)
def check_flow_travel(network, clock):
    """Check valve travel against the rig's configured types and timings.

    AC._send starts each travel window while the fake backend records the
    relay write. Advance only the component clock: no valve settings change
    and the test never needs to wait for a motor-ball valve in real time.
    """
    print("flow travel")

    def carrying(hardware):
        return {t for t in network.solve(hardware).components
                if t not in ("BV", "CV", "NV", "HF SCRUBBER")}

    def chamber_reached(hardware):
        state = network.solve(hardware)
        return "GIV" in state.components and network.chamber in state.segments

    supply_branch = {"V2", "HFGV"}
    fill = supply_branch | {"GIV"}
    hardware = _flow_hardware()
    v2, hfgv, giv = (hardware[label] for label in ("V2", "HFGV", "GIV"))
    check("the rig uses motor-ball V2 and GIV, and solenoid HFGV",
          (v2.valve_type, giv.valve_type, hfgv.valve_type)
          == ("motor_ball", "motor_ball", "solenoid"))

    v2_open_at = clock.monotonic() + v2.open_delay_sec
    v2._send(True)
    hfgv._send(True)
    check("HFGV opens immediately even though motor-ball V2 is still traveling",
          hfgv.flow_position is True and v2.is_elevated and v2.flow_position is False)
    clock.advance(v2.open_delay_sec / 2)
    check("no downstream flow is shown while V2 is opening",
          not (fill & carrying(hardware)) and not chamber_reached(hardware),
          f"got {sorted(carrying(hardware))}")
    clock.now = v2_open_at
    check("once V2 opens, the upstream branch lights without reaching the chamber",
          supply_branch <= carrying(hardware) and not chamber_reached(hardware),
          f"got {sorted(carrying(hardware))}")

    giv_open_at = clock.monotonic() + giv.open_delay_sec
    giv._send(True)
    clock.advance(giv.open_delay_sec / 2)
    check("while GIV opens, the upstream branch stays lit but the chamber stays dark",
          giv.is_elevated and supply_branch <= carrying(hardware) and not chamber_reached(hardware))
    clock.now = giv_open_at
    check("once GIV opens, the entire path carries flow to the chamber",
          fill <= carrying(hardware) and chamber_reached(hardware))

    giv_close_at = clock.monotonic() + giv.close_delay_sec
    giv._send(False)
    clock.advance(giv.close_delay_sec / 2)
    check("while GIV closes, flow to the chamber is still shown",
          not giv.is_elevated and fill <= carrying(hardware) and chamber_reached(hardware))
    clock.now = giv_close_at
    check("once GIV closes, only the upstream branch remains lit",
          supply_branch <= carrying(hardware) and not chamber_reached(hardware))

    # Keep the real supply branch open to isolate the two reversals at GIV.
    giv._send(True)
    clock.advance(giv.open_delay_sec)
    giv._send(False)
    clock.advance(giv.close_delay_sec / 2)
    giv._send(True)
    check("GIV reversed mid-close never stops carrying flow to the chamber",
          fill <= carrying(hardware) and chamber_reached(hardware))
    clock.advance(max(giv.open_delay_sec, giv.close_delay_sec))
    check("...and stays open after both the abandoned and new deadlines",
          fill <= carrying(hardware) and chamber_reached(hardware))

    giv._send(False)
    clock.advance(giv.close_delay_sec)
    giv._send(True)
    clock.advance(giv.open_delay_sec / 2)
    giv._send(False)
    check("GIV reversed mid-open never reaches the chamber", not chamber_reached(hardware))
    clock.advance(max(giv.open_delay_sec, giv.close_delay_sec))
    check("...and no stale deadline turns it on later", not chamber_reached(hardware))

    check("three-way valves have no travel time to wait out",
          all(hardware[label].open_delay_sec == 0 for label in ("MP31", "MP32")))

    # Explicit skip_waits mode is still an instant transition with the rig config.
    hardware = _flow_hardware()
    hardware.bind_context(_SkipWaitsContext())
    for label in ("V2", "HFGV", "GIV"):
        hardware[label]._send(True)
    check("skip_waits mode credits flow immediately", fill <= carrying(hardware),
          f"got {sorted(carrying(hardware))}")


def check_flow_acknowledgement(network):
    """An unconfirmed write must not draw a confident path."""
    print("flow acknowledgement")

    def carrying(hardware):
        return {t for t in network.solve(hardware).components
                if t not in ("BV", "CV", "NV", "HF SCRUBBER")}

    def chamber_reached(hardware):
        state = network.solve(hardware)
        return "GIV" in state.components and network.chamber in state.segments

    fill = ("V2", "HFGV", "GIV")
    hardware = _travel_hardware(connected=False, travel_sec=0.0)
    backend = hardware["V1"]._backend
    for label in fill:
        hardware[label]._send(True)
    check("an unacknowledged write carries no flow", not carrying(hardware),
          "the button shows solid yellow 'unconfirmed'; the pipe must agree")
    check("the commanded latch still flipped, so this is not just is_elevated",
          all(hardware[label].is_elevated for label in fill))

    backend.connected = True
    for label in fill:
        hardware[label]._send(True)
    check("a later acknowledged write restores the path",
          set(fill) <= carrying(hardware), f"got {sorted(carrying(hardware))}")

    # ONE unconfirmed valve is enough to break the path, and it must be that
    # valve's own doing rather than a general reset. V2 and HFGV are left as
    # they were -- acked and open -- so they carry on their OWN reach exactly
    # as they would with GIV out of the picture entirely (see DEAD VOLUMES);
    # what GIV's own unacked write must break is specifically the CHAMBER
    # connection, which is the one thing that is actually GIV's doing.
    backend.connected = False
    hardware["GIV"]._send(True)
    check("one unacknowledged valve breaks its OWN connection to the chamber",
          not chamber_reached(hardware))
    check("...without resetting what V2 and HFGV were already carrying",
          {"V2", "HFGV"} <= carrying(hardware), f"got {sorted(carrying(hardware))}")

    # A three-way is the case that needs a tri-state answer: `False` there is a
    # real routing, so an unknown position must contribute NO edge rather than
    # quietly fall back to the other side.
    hardware = _travel_hardware(travel_sec=0.0)
    backend = hardware["V1"]._backend
    for label in ("MP", "MPIV", "GIV", "MP31", "MP32"):
        hardware[label]._send(True)
    check("baseline: the mixing loop runs", {"MP", "MP31", "MP32"} <= carrying(hardware),
          f"got {sorted(carrying(hardware))}")
    backend.connected = False
    hardware["MP31"]._send(True)
    check("an unacknowledged three-way routes nothing at all",
          not carrying(hardware),
          "unknown must not collapse into 'the other side'")


# -- direction ---------------------------------------------------------------
def _pipes_at(network, point):
    return [p for p in network.scene.pipes if point in (p.start_id, p.end_id)]


def _runs_toward(state, pipe, point):
    """True/False/None: does `pipe` carry gas toward `point`, one of its ends?

    None means the solver declined to commit, which for several pipes here is
    the right answer and is checked for explicitly.
    """
    direction = state.pipe_directions.get(pipe.id)
    if direction is None:
        return None
    # pipe_directions is True for start -> end, so it runs toward whichever end
    # the direction points at.
    return direction == (pipe.end_id == point)


def check_flow_direction(network):
    """Which WAY the gas is going, where the drawing determines it."""
    print("flow direction")

    state, _tags = _flowing(network, ["VP", "MVV", "MPIV"])
    check("every directed pipe is one of the flowing pipes",
          set(state.pipe_directions) <= state.pipes,
          "the renderer only draws directions on pipes it has already lit")
    check("EVACUATE directs some pipes at all", state.pipe_directions,
          "a determinate configuration that produced no direction at all")

    # The vacuum pump is the least ambiguous landmark on the rig: gas arrives
    # on one side and leaves on the other, and if that ever came out reversed
    # the animation would show the pump blowing into the chamber.
    vp = next(c for c in network.scene.components if c.tag == "VP")
    toward = [_runs_toward(state, pipe, point)
              for point in vp.port_points.values()
              for pipe in _pipes_at(network, point)]
    check("both of the pump's pipes are directed",
          len(toward) == 2 and None not in toward, f"got {toward}")
    check("gas arrives on one side of the pump and leaves on the other",
          sorted(toward) == [False, True], f"got {toward}")

    # A supply inlet is the other unambiguous landmark, at the far end. Found
    # by asking which inlet the FILL lit rather than by name: the drawing calls
    # it "V2 (CH4)", and binding checks to that string is exactly the tag
    # collision this file exists to guard against.
    state, _tags = _flowing(network, ["V2", "HFGV", "GIV"])
    lit_inlets = [c for c in network.scene.components
                  if c.category == "Gas Inlet"
                  and network.segment_of_point[next(iter(c.port_points.values()))]
                  in state.segments]
    check("FILL lights exactly one supply inlet", len(lit_inlets) == 1,
          f"got {[c.tag for c in lit_inlets]}")
    point = next(iter(lit_inlets[0].port_points.values()))
    away = [_runs_toward(state, pipe, point) for pipe in _pipes_at(network, point)]
    check("the open supply's inlet pipe is directed", away and None not in away,
          f"got {away}")
    check("gas runs AWAY from the supply inlet", not any(away), f"got {away}")

    # And the far end of the same path: into the vessel on the chamber side,
    # toward the valve on the manifold side.
    giv = next(d for d in network.devices if d.tag == "GIV")
    chamber_port = next(name for name, seg in giv.ports.items() if seg == network.chamber)
    feed_port = next(name for name in giv.ports if name != chamber_port)
    into = [_runs_toward(state, pipe, giv.port_points[chamber_port])
            for pipe in _pipes_at(network, giv.port_points[chamber_port])]
    up_to = [_runs_toward(state, pipe, giv.port_points[feed_port])
             for pipe in _pipes_at(network, giv.port_points[feed_port])]
    check("FILL runs the chamber stub away from GIV, into the vessel",
          into and not any(into), f"got {into}")
    check("FILL runs the feed line up to GIV", up_to and all(up_to), f"got {up_to}")

    # -- the cases where there IS no answer, which must stay unanswered ------
    hardware = _flow_hardware()
    for label in ("MP", "MPIV", "GIV", "MP31", "MP32"):
        hardware[label]._elevated = True
    state = network.solve(hardware)
    check("the mixing loop is lit", state.pipes)
    # It is also DIRECTED, which it did not used to be. The old rule here was
    # that a closed loop has no net direction because the pump's outlet/inlet
    # naming is arbitrary. It is not arbitrary -- an inline pump is oriented
    # suction -> discharge from the symbol's own port order (see
    # pnid_flow._orient_inline_pumps) -- and a mixing loop that lights every
    # pipe while animating none of them is exactly what the operator reported
    # as "no flow showing". The pump MAKES the pressure difference, so the
    # arrow round the ring is its nameplate.
    check("...and it is directed, because the pump says which way round",
          state.pipe_directions,
          "a lit loop with no arrows is what 'no flow showing' looked like")
    pump = next(d for d in network.devices if d.tag == "MP")
    check("MP is oriented suction -> discharge",
          pump.flow_from is not None and pump.flow_to is not None,
          "an unoriented pump leaves the ring ambiguous both ways round")
    out_of = [_runs_toward(state, pipe, pump.port_points[pump.flow_to])
              for pipe in _pipes_at(network, pump.port_points[pump.flow_to])]
    into = [_runs_toward(state, pipe, pump.port_points[pump.flow_from])
            for pipe in _pipes_at(network, pump.port_points[pump.flow_from])]
    check("gas leaves the discharge", out_of and not any(out_of), f"got {out_of}")
    check("...and returns to the suction", into and all(into), f"got {into}")

    state, _tags = _flowing(network, ["SPTV"])
    leg = network.sensing_legs[0] if network.sensing_legs else None
    check("the sensing leg is lit", leg is not None and leg.segment in state.segments)
    check("...but carries no direction, because it carries no gas",
          not state.pipe_directions, f"got {sorted(state.pipe_directions)}")


def check_split_preserves_segments(network):
    """Cutting a run at its tees must not move ONE point between segments.

    Two pieces meeting at the junction share that point id, so union-find joins
    them there exactly as the implicit-junction union used to. That is the whole
    argument for the split being safe, and it is cheap to prove rather than
    assert: decode the same file with `split=False` and compare the partitions.
    Only the direction granularity is allowed to change.

    Segment NUMBERS are not compared -- they are an enumeration of union-find
    roots, and the roots move when the union order does. Membership is the claim.
    """
    print("split preserves connectivity")
    drawn = pnid_flow.FlowNetwork(pnid_scene.load(split=False))

    def partition(net):
        groups: dict[int, set] = {}
        for point, segment in net.segment_of_point.items():
            groups.setdefault(segment, set()).add(point)
        return sorted(sorted(members) for members in groups.values())

    split_partition, drawn_partition = partition(network), partition(drawn)
    check("the segment count is unchanged",
          len(split_partition) == len(drawn_partition),
          f"{len(drawn_partition)} drawn vs {len(split_partition)} split")
    check("every segment holds exactly the points it held before",
          split_partition == drawn_partition,
          "splitting is only allowed to change direction granularity")
    check("every pipe still lands in a segment",
          len(network.segment_of_pipe) == len(network.scene.pipes))
    check("both pieces of a cut run share their segment",
          all(len({network.segment_of_pipe[p.id] for p in parts}) == 1
              for parts in _parents(network.scene.pipes).values()),
          "a run cannot be cut into two different pipe networks")


def _run_above_vp(scene):
    """(tee point id, [pipes]) for the horizontal run above VRV and VP.

    Derived from the drawing, not named: the run is the horizontal line at the
    y nearest ABOVE the VRV/VP line that reaches across between them (y grows
    downward, so "nearest above" is the largest such y), and the tee is the
    point on it that a non-horizontal branch leaves -- the branch that drops to
    VP's suction. Both are found the same way whether or not the run has been
    split, which is what lets the direction check below be run against either.
    """
    vp = next(c for c in scene.components if c.tag == "VP")
    vrv = next(c for c in scene.components if c.tag == "VRV")
    lo, hi = sorted((vrv.x, vp.x))
    rows: dict[float, list] = {}
    for pipe in scene.pipes:
        a, b = scene.points[pipe.start_id], scene.points[pipe.end_id]
        if pipe.is_arc or abs(a[1] - b[1]) > 1e-6 or a[1] >= vp.y:
            continue
        if max(a[0], b[0]) < lo or min(a[0], b[0]) > hi:
            continue
        rows.setdefault(a[1], []).append(pipe)
    y = max(rows)
    run = rows[y]
    on_run = {p.id for p in run}
    tee = next(point_id for point_id, (x, py) in scene.points.items()
               if abs(py - y) < 1e-6 and lo < x < hi
               and any(p.id not in on_run and point_id in (p.start_id, p.end_id)
                       for p in scene.pipes))
    return tee, run


def check_vp_tee_direction(network):
    """The operator's report, on the real graph: the run above VRV and VP.

    "when VP is on, flow from the left should be heading right towards the VP,
    but flow from the right should be heading left towards the VP."

    That is impossible to draw while the run is ONE pipe: pnid_flow orients a
    pipe from one of its endpoints to the other, so the tee in the middle -- the
    one that drops to VP -- never gets a say, and the whole 1540-unit line gets
    a single arrow. Before the split it pointed at x=540 while evacuating and at
    x=2080 with VP alone; both are AWAY from the tee, i.e. gas drawn running
    past the vacuum pump's own branch instead of into it.

    The two halves of the operator's sentence are pinned in the two
    configurations where the solver commits to an answer, plus the invariant
    that covers all the rest: while VP is pulling on this run, no piece of it is
    ever animated flowing away from the tee.
    """
    print("flow direction at the VP tee")
    scene = network.scene
    tee, run = _run_above_vp(scene)
    tee_x = scene.points[tee][0]
    check("the run above VRV and VP is cut in two at the tee that drops to VP",
          len(run) == 2 and all(tee in (p.start_id, p.end_id) for p in run),
          f"got {[p.id for p in run]}, tee {tee} at x={tee_x}")

    left = min(run, key=lambda p: min(scene.points[p.start_id][0],
                                      scene.points[p.end_id][0]))
    right = max(run, key=lambda p: max(scene.points[p.start_id][0],
                                       scene.points[p.end_id][0]))

    def toward_tee(state, pipe):
        """True/False/None: is `pipe` animated running at the tee?"""
        direction = state.pipe_directions.get(pipe.id)
        if direction is None or pipe.id not in state.pipes:
            return None
        head = pipe.end_id if direction else pipe.start_id
        tail = pipe.start_id if direction else pipe.end_id
        return abs(scene.points[head][0] - tee_x) < abs(scene.points[tail][0] - tee_x)

    # HALF ONE: gas reaching the run from the LEFT. VP running with everything
    # else shut leaves this whole run as one pocket emptying into the pump, and
    # the left-hand piece has to run rightward, at the tee.
    state, _tags = _flowing(network, ["VP"])
    check("VP alone lights the whole run above it",
          all(p.id in state.pipes for p in run), f"got {sorted(state.pipes)}")
    check("gas from the LEFT heads right, toward the VP tee",
          toward_tee(state, left) is True,
          f"got {state.pipe_directions.get(left.id)} for {left.id}")

    # HALF TWO: gas reaching it from the RIGHT. Evacuating drains the chamber
    # into the left end through MP32 and the manifold into the right end through
    # MVV, so the right-hand piece has to run leftward, at the same tee.
    state, _tags = _flowing(network, ["VP", "MVV", "MPIV"])
    check("EVACUATE lights the whole run above VP",
          all(p.id in state.pipes for p in run), f"got {sorted(state.pipes)}")
    check("gas from the RIGHT heads left, toward the VP tee",
          toward_tee(state, right) is True,
          f"got {state.pipe_directions.get(right.id)} for {right.id}")

    # ...and the invariant behind both. Sampled over the configurations an
    # operator actually reaches for rather than proved, but a single arrow
    # pointing away from a running pump's own branch is the whole bug report.
    wrong = []
    for opens in ([], ["MVV"], ["MVV", "MPIV"], ["MPIV"], ["VRV"], ["MVV", "VRV"],
                  ["MPIV", "MVV", "VRV"], ["MPIV", "PVV"], ["MP32"], ["GIV", "MVV"]):
        state, _tags = _flowing(network, ["VP", *opens])
        wrong += [(tuple(opens), p.id) for p in run if toward_tee(state, p) is False]
    check("no piece of the run ever points away from a running VP", not wrong,
          f"pointed away in {wrong}")


def main():
    app = QApplication.instance() or QApplication([])
    hardware = _hardware()
    scene = pnid_scene.load()

    check_decode(scene)
    check_pipe_splitting(scene)
    check_actuator_cover(scene, hardware)
    check_tag_collision(scene, hardware)
    check_arc_flattening()
    check_state_machine()
    check_colors_pair_ink()
    check_panel(hardware)
    check_button_grid()
    check_flashing(app)
    check_actuation_states(app)

    network = pnid_flow.FlowNetwork(scene)
    check_split_preserves_segments(network)
    check_flow_topology(network)
    check_flow_scenarios(network)
    check_flow_mixing_loop(network)
    check_flow_travel(network)
    check_flow_acknowledgement(network)
    check_flow_direction(network)
    check_vp_tee_direction(network)

    print()
    if _failures:
        print(f"FAILED ({len(_failures)}): " + ", ".join(_failures))
        return 1
    print("All schematic panel checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
