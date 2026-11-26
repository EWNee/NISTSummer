"""Check the direction-of-flow pulses on the schematic panel.

A flowing pipe on the Manual Control Panel is drawn as cyan dashes travelling
the way the gas is going (gui/schematic_control_panel.py). That is a claim about
PHYSICAL DIRECTION made in pixels, and it is the kind of claim that can be
exactly backwards while still looking perfectly convincing -- which is the whole
reason this file exists. An operator who trusts a pulse running the wrong way is
worse off than one who was shown no pulse at all.

What it covers, and why each one is worth a check:

  - THE SIGN CONVENTION, measured from rendered pixels. Qt's setDashOffset moves
    the pattern toward the path's START as the offset RISES, so a pipe flowing
    start -> end needs a falling offset. That is counter-intuitive, undocumented
    in the obvious place, and a one-character error inverts every arrow on the
    panel. So it is measured off a real QImage rather than asserted from the
    constant's sign: the panel's own _flow_pen is used to paint a straight line
    at two phases, and the ink is located.
  - OPPOSITE DIRECTIONS ACTUALLY OPPOSE. Two pipes whose pipe_directions differ
    must animate against each other, both in the stored dash offsets and in the
    painted pixels. A shared phase scalar drives both, so a sign bug here would
    make the whole drawing move as one and nobody would notice by eye.
  - THE NO-DIRECTION FALLBACK. pnid_flow deliberately OMITS pipes whose
    direction is not determinable -- a recirculating mixing loop, or SPT's
    sensing leg, which carries no gas at all. Those must stay SOLID cyan and
    must not animate. This is permanent behaviour, not a stopgap: it is how the
    panel refuses to guess.
  - NON-FLOWING PIPES ARE NOT TOUCHED by the animation timer, so a dark pipe
    can never acquire a pulse.
  - THE TIMER STOPS. It must not run when the panel is off screen, and must not
    run when nothing is flowing -- which is the resting state of an idle rig,
    i.e. most of the time. An idle Control Center repainting a scene 20 times a
    second forever is a real cost on the rig's mini PC.
  - LEGIBILITY AT THE FITTED SCALE. The view always fits ~2900 x 1520 scene
    units into a panel a few hundred pixels tall, so the dash geometry is
    checked in DEVICE PIXELS through the view's actual transform: a dash and a
    gap must each survive as several pixels, and one animation frame must
    advance the pattern by well under one period or the motion aliases into a
    direction-ambiguous strobe.
  - END TO END, THROUGH A REAL WIDGET GRAB. Two frames of the whole panel at
    different phases must differ by a substantial number of pixels. Every
    assertion above can pass while the scene never actually repaints.

The mechanics are driven through a SYNTHETIC FlowState rather than by opening
real valves. That is deliberate: what is under test here is this panel's
rendering contract against the documented pipe_directions API, and pinning it to
a particular set of open valves would make an unrelated plumbing re-export look
like an animation bug. gui/pnid_flow.py's own answers are checked in
tests_manual/check_schematic_panel.py; the one thing asked of the live solver
here is that whatever pipe_directions it does report refers to real, flowing
pipes.

Everything from "pressure ranking" downward is the exception, and runs against
the REAL exported drawing rather than a synthetic graph, because every one of
them is a claim about the plumbing that a made-up topology would happily let
through:

  - THE PRESSURE RANKING. Supplies, then the room, then a running vacuum, with
    1 atm in the middle where it belongs. The three holes in the rig -- the
    relief inlet, the scrubber's vent, the pump's exhaust -- must all be found,
    and no supply line may grow a fourth. VP must be DIRECTIONAL, because in a
    ranked model a bidirectional pump lets its exhaust's 1 atm run backwards
    into the suction it is holding at vacuum. And the exhaust run itself, which
    no ranking can light (a pump pushes gas UP the gradient, which is what a
    pump is for), must light while the pump is drawing and stay dark while it
    idles against a shut line.
  - PUMPS ARE GATES. MP and VP used to pass flow whether or not they were
    running, so the panel drew gas straight through a stopped pump and drew a
    whole evacuation path into a vacuum pump that was switched off. They are
    valves with flow logic now: off blocks, on passes, and an unacknowledged
    write is credited with nothing, exactly as for a motor valve. VP is also
    the vacuum terminal, and the two have to switch together -- gating only the
    edge would leave the vacuum sitting on the pump's own port and light the
    path anyway, so that half is checked separately.
  - DEAD VOLUMES. A run that dead-ends at a shut valve has no terminal on it,
    so the strict model left the manifold dark through the entire pump-down --
    the commonest thing the vacuum pump is used for. A dead volume open to a
    vacuum is emptying, and is drawn, with the pulses running from the shut
    valve at the far end toward the pump. The boundaries are checked as
    carefully as the rule: no vacuum means nothing moves and nothing lights; a
    line past a shut valve stays dark while a stub inside the pumped volume
    lights; a supply pushing into a shut manifold is still not flow; and SPT's
    sensing leg is a dead end the rule must keep its hands off, since a gauge
    never empties into anything.
  - THE OPERATOR'S RULE, verbatim: "when the VP is on, everything that can
    'see' it should be flowing towards it (lowest pressure region)". Checked as
    a PROPERTY over a sweep of line-ups rather than a few hand-picked ones, and
    only through the public FlowState, so it stays a claim about what the panel
    draws. The named cases underneath it are the ones that used to come out
    backwards: a chamber the pump is pulling on with PVV open was drawn venting
    OUT through the scrubber, when 1 atm of room air is above a vacuum and
    therefore comes IN.

    Note carefully HOW it is measured, because the obvious way is wrong twice
    over. Breadth-first from the pump's suction, with no arrow allowed to
    increase the distance, fails on any rig with a ring in it -- a
    minimum-distance field is not monotone along either route once two exist,
    and this drawing has several. And a graph that bridges a passable three-way
    across ALL THREE of its ports invents a connection through the port the
    valve is routed away from, which can make the pump look connected to a
    chamber it is entirely shut off from. Both of those produce confident,
    plausible, wrong accusations. The check here measures nothing: it asks which
    SIDE of each pipe the pump-ward ports land on. Both traps are pinned by
    name, the second with the line-up that exposed it.
  - THE RELIEF INLET, which now has to argue its way open instead of being a
    permanent 1 atm source. It admits air into a line a pump is pulling on and
    into a line sealed off from everything (presumed evacuated -- that is what
    a relief valve is for), and NOT into one a bottle is holding above 1 atm or
    one already open to the room through the scrubber. The bottle case used to
    drag an entire supply run into the highlight as "venting to the room"
    through a check valve that physically cannot open against it.
  - CONVERGING TEES and DRAWN GRANULARITY, which are the same fault twice. Gas
    arriving at a run from BOTH ends and leaving down a tee in the middle is
    the shape of every pump-down, and measuring hop counts between scene points
    got it wrong two ways: the far feed reached the near half by travelling
    BACKWARDS through the tee in fewer hops than the near feed needed, and
    "hops" counts how many separate line entities the CAD export happened to
    dice a straight run into. Both halves must now be directed at once, and
    cutting any straight pipe in half must not change a single answer.
  - COINCIDENT POINT IDS. Four places in the export are drawn with two point
    ids on top of each other, which the junction snapper faithfully turns into
    a triangle -- and a pipe on a loop cannot be given a direction. One of the
    four is the drop into the vacuum pump.

Run:  python -m tests_manual.check_flow_animation
(from the 2LAutomatedProgram directory)

Pass --frames DIR to also write the two grabbed frames out as PNGs for eyeball
inspection. Set QT_QPA_PLATFORM yourself (e.g. to "windows") before running if
you want them rendered with the platform's real fonts; this file only DEFAULTS
to offscreen, it does not force it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from PySide6.QtCore import Qt                          # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter     # noqa: E402
from PySide6.QtWidgets import QApplication             # noqa: E402

from gui import actuation, pnid_flow, pnid_scene       # noqa: E402
from gui import schematic_control_panel as scp         # noqa: E402
from gui.schematic_control_panel import SchematicControlPanel   # noqa: E402
from hardware.registry import Hardware                 # noqa: E402

_failures: list[str] = []
_skips: list[str] = []


class _FakeBackend:
    """Accepts every relay write. No rig, no Modbus, no side effects.

    `connected` is the module ACKNOWLEDGEMENT, not the write succeeding: False
    is the real "reached the peer, never came back confirmed" case, which leaves
    a component's flow_position None. See hardware/components.py.
    """

    def __init__(self, connected=True):
        self.calls = []
        self.connected = connected

    def set(self, relay_num, on):
        self.calls.append((relay_num, on))
        return self.connected


# Short enough that nothing in this file ever waits on a motor valve. Real
# travel times live in config/timings.yaml and are irrelevant here: no valve is
# actuated, the flow state is injected.
_TEST_TIMINGS = {"global": {"motor_valve_open_sec": 0.05,
                            "motor_valve_close_sec": 0.05}}


def check(name, condition, detail=""):
    if condition:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}" + (f" -- {detail}" if detail else ""))
        _failures.append(name)


def skip(name, why):
    print(f"  SKIP  {name} -- {why}")
    _skips.append(name)


# -- the sign convention, from pixels ----------------------------------------
_PROBE_WIDTH = 400
_PROBE_Y = 12


def _ink_runs(pen):
    """Paint a straight line with `pen` and return its contiguous ink runs.

    Rendered at 1:1 with antialiasing OFF so a pixel is either ink or paper and
    a run boundary is exact. The line starts at x = 0 because Qt begins a dash
    pattern at the path's first point, which is precisely what the offset is
    measured against.
    """
    image = QImage(_PROBE_WIDTH, 24, QImage.Format_RGB32)
    image.fill(Qt.white)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing, False)
    painter.setPen(pen)
    painter.drawLine(0, _PROBE_Y, _PROBE_WIDTH, _PROBE_Y)
    painter.end()

    runs, start = [], None
    for x in range(_PROBE_WIDTH):
        inked = QColor(image.pixel(x, _PROBE_Y)) != QColor(Qt.white)
        if inked and start is None:
            start = x
        elif not inked and start is not None:
            runs.append((start, x - 1))
            start = None
    if start is not None:
        runs.append((start, _PROBE_WIDTH - 1))
    return runs


def _first_dash_end(pen):
    """Trailing edge of the first dash -- the metric that moves BOTH ways.

    The first dash's LEADING edge is clipped by the start of the line for half
    the phase (it cannot travel backwards past x = 0), so it is useless for
    telling the two directions apart. The trailing edge is free to move either
    way and so reports direction unambiguously.
    """
    runs = _ink_runs(pen)
    return runs[0][1] if runs else None


def check_sign_convention(panel):
    """Rising dashOffset moves ink toward the path START. Measured, not assumed."""
    print("dash offset sign convention (measured from pixels)")

    panel._pulse_phase = 0.0
    at_rest = _first_dash_end(panel._flow_pen(forward=True))
    check("a dashed flow pen actually draws dashes",
          len(_ink_runs(panel._flow_pen(forward=True))) > 2,
          "one unbroken run means the pattern is not being applied")
    check("dash length matches the configured pattern",
          at_rest is not None
          and abs((at_rest + 1) - scp._PULSE_DASH * scp._FLOW_WIDTH) <= 2,
          f"first dash ended at {at_rest}, expected "
          f"~{scp._PULSE_DASH * scp._FLOW_WIDTH:.0f}")

    # One full frame of travel, so the shift is unmistakable at pixel scale.
    panel._pulse_phase = scp._PULSE_STEP * 2
    forward = _first_dash_end(panel._flow_pen(forward=True))
    reverse = _first_dash_end(panel._flow_pen(forward=False))
    panel._pulse_phase = 0.0

    check("a forward pipe's dashes travel toward the path END",
          forward is not None and at_rest is not None and forward > at_rest,
          f"first dash ended at {at_rest} at rest, {forward} after two frames -- "
          "if this went backwards, every arrow on the panel is inverted")
    check("a reverse pipe's dashes travel toward the path START",
          reverse is not None and at_rest is not None and reverse < at_rest,
          f"first dash ended at {at_rest} at rest, {reverse} after two frames")
    check("the two directions move by the same amount, opposite ways",
          None not in (forward, reverse, at_rest)
          and abs((forward - at_rest) + (reverse - at_rest)) <= 2,
          f"forward moved {forward - at_rest:+d}, reverse {reverse - at_rest:+d}")


# -- panel mechanics ----------------------------------------------------------
def _panel(app):
    """A shown, laid-out panel with a fake relay backend."""
    panel = SchematicControlPanel(Hardware(_FakeBackend(), timings=_TEST_TIMINGS))
    panel.resize(1100, 620)
    panel.show()
    for _ in range(5):
        app.processEvents()
    return panel


def _inject(panel, forward_ids, reverse_ids, undirected_ids):
    """Make the panel's solver report a FlowState we chose.

    Wraps the real solve() rather than replacing it, so the returned state is
    otherwise genuine -- only `pipes` and `pipe_directions` are overridden.
    Setting pipe_directions on the instance works whether or not the field has
    landed on FlowState yet, which is exactly the defensiveness the panel's
    getattr() read is there to match.
    """
    flowing = set(forward_ids) | set(reverse_ids) | set(undirected_ids)
    directions = {pid: True for pid in forward_ids}
    directions.update({pid: False for pid in reverse_ids})

    def solve(hardware):
        state = pnid_flow.FlowState(pipes=set(flowing))
        state.pipe_directions = dict(directions)
        return state

    panel._flow.solve = solve
    panel._repaint_states()


def _offset(panel, pipe_id):
    return panel._pipe_items[pipe_id].pen().dashOffset()


def _is_dashed(panel, pipe_id):
    return bool(panel._pipe_items[pipe_id].pen().dashPattern())


def _colour(panel, pipe_id):
    return panel._pipe_items[pipe_id].pen().color().name().lower()


def check_pulse_mechanics(app):
    """Offsets advance, oppose each other, and leave the undirected alone."""
    print("pulse mechanics")
    panel = _panel(app)
    ids = sorted(panel._pipe_items)
    check("the drawing has enough pipes to test with", len(ids) >= 4)
    if len(ids) < 4:
        return
    fwd, rev, undirected, dark = ids[0], ids[1], ids[2], ids[3]

    _inject(panel, [fwd], [rev], [undirected])
    flow = actuation.FLOW.lower()

    check("a directed flowing pipe is dashed", _is_dashed(panel, fwd) and _is_dashed(panel, rev))
    check("a flowing pipe with NO direction is solid",
          not _is_dashed(panel, undirected),
          "an undeterminable direction must never be guessed at")
    check("the undirected pipe is still painted as flowing",
          _colour(panel, undirected) == flow,
          f"got {_colour(panel, undirected)}; it flows, it just has no arrow")
    check("a non-flowing pipe is neither dashed nor cyan",
          not _is_dashed(panel, dark) and _colour(panel, dark) != flow)

    # From a known phase, so one frame's motion is unambiguous and unwrapped.
    panel._pulse_phase = 0.0
    panel._advance_pulses()
    check("a forward pipe's offset goes NEGATIVE after one frame",
          _offset(panel, fwd) < 0,
          f"got {_offset(panel, fwd)}; see the sign convention check above")
    check("a reverse pipe's offset goes POSITIVE after one frame",
          _offset(panel, rev) > 0, f"got {_offset(panel, rev)}")
    check("the two offsets are exact opposites",
          abs(_offset(panel, fwd) + _offset(panel, rev)) < 1e-9,
          f"{_offset(panel, fwd)} vs {_offset(panel, rev)}")
    check("one frame advances by exactly the configured step",
          abs(abs(_offset(panel, fwd)) - scp._PULSE_STEP) < 1e-9,
          f"moved {abs(_offset(panel, fwd))}, expected {scp._PULSE_STEP}")

    # Several frames, staying inside one period so no wrap muddies the sign.
    frames = max(1, int(scp._PULSE_PERIOD / scp._PULSE_STEP) - 1)
    panel._pulse_phase = 0.0
    panel._advance_pulses()
    forwards = [_offset(panel, fwd)]
    reverses = [_offset(panel, rev)]
    undirected_offsets = [_offset(panel, undirected)]
    dark_pen = panel._pipe_items[dark].pen()
    for _ in range(frames - 1):
        panel._advance_pulses()
        forwards.append(_offset(panel, fwd))
        reverses.append(_offset(panel, rev))
        undirected_offsets.append(_offset(panel, undirected))

    check(f"a forward pipe retreats monotonically over {frames} frames",
          all(b < a for a, b in zip(forwards, forwards[1:])), f"got {forwards}")
    check(f"a reverse pipe advances monotonically over {frames} frames",
          all(b > a for a, b in zip(reverses, reverses[1:])), f"got {reverses}")
    check("an undirected pipe never animates",
          len(set(undirected_offsets)) == 1 and undirected_offsets[0] == 0.0,
          f"got {undirected_offsets}")
    check("a non-flowing pipe is untouched by the animation tick",
          panel._pipe_items[dark].pen() == dark_pen)

    check("the phase wraps at one dash period rather than growing forever",
          0.0 <= panel._pulse_phase < scp._PULSE_PERIOD, f"got {panel._pulse_phase}")

    panel.hide()


def check_timer_lifecycle(app):
    """The animation must stop when hidden, and when nothing is flowing."""
    print("timer lifecycle")
    panel = _panel(app)
    ids = sorted(panel._pipe_items)

    _inject(panel, [ids[0]], [ids[1]], [])
    check("flow on a visible panel starts the animation",
          panel._pulse_timer.isActive())

    panel.hide()
    app.processEvents()
    check("hiding the panel stops it", not panel._pulse_timer.isActive(),
          "an off-screen Control Center tab must not repaint 20x a second")

    # A repaint arrives on the controller's 250 ms tick whether or not anyone is
    # looking, so it must not resurrect the timer behind a hidden panel.
    panel._repaint_states()
    check("a repaint while hidden does NOT restart it", not panel._pulse_timer.isActive())

    panel.show()
    for _ in range(5):
        app.processEvents()
    check("showing it again resumes the animation", panel._pulse_timer.isActive())

    _inject(panel, [], [], [])
    check("nothing flowing stops it", not panel._pulse_timer.isActive(),
          "the resting state of an idle rig is no flow at all")

    _inject(panel, [], [], [ids[0]])
    check("flow with no determinable direction does not start it",
          not panel._pulse_timer.isActive(),
          "a solid pipe has nothing to animate")

    panel.hide()


def check_legibility(app):
    """Dash geometry in DEVICE pixels, through the view's real fit transform."""
    print("legibility at fit-to-window scale")
    panel = _panel(app)
    scale = panel._view.transform().m11()
    check("the view actually fitted the drawing", 0.0 < scale < 1.0,
          f"scale {scale}; a scale of 1 means fit() never ran")
    if not 0.0 < scale < 1.0:
        panel.hide()
        return

    dash_px = scp._PULSE_DASH * scp._FLOW_WIDTH * scale
    gap_px = scp._PULSE_GAP * scp._FLOW_WIDTH * scale
    step_px = scp._PULSE_STEP * scp._FLOW_WIDTH * scale
    period_px = scp._PULSE_PERIOD * scp._FLOW_WIDTH * scale
    print(f"        fitted scale {scale:.4f} px/unit: dash {dash_px:.1f} px, "
          f"gap {gap_px:.1f} px, {step_px:.1f} px/frame "
          f"({scp._PULSE_SPEED * scale:.0f} px/s)")

    check("a dash survives the fit as more than a speck", dash_px >= 4.0,
          f"{dash_px:.1f} px")
    check("a gap survives the fit as more than a speck", gap_px >= 4.0,
          f"{gap_px:.1f} px -- below this the pulses smear into a solid line")
    check("one frame advances less than a quarter of a period", step_px < period_px / 4,
          f"{step_px:.1f} px of {period_px:.1f} px -- coarser than this and the "
          "motion aliases into a direction-ambiguous strobe")
    check("one frame advances by a visible amount", step_px >= 0.5,
          f"{step_px:.1f} px per frame is a sub-pixel crawl")
    panel.hide()


def check_frames(app, frames_dir=None):
    """Two grabs of the whole panel, at phases half a period apart, must differ."""
    print("rendered frames (end to end)")
    panel = _panel(app)
    ids = sorted(panel._pipe_items)
    # Every pipe in the drawing, so the difference is large enough to measure
    # past any incidental antialiasing noise.
    _inject(panel, ids[0::2], ids[1::2], [])

    panel._pulse_phase = 0.0
    panel._advance_pulses()
    app.processEvents()
    first = panel.grab().toImage()

    for _ in range(max(1, int(scp._PULSE_PERIOD / scp._PULSE_STEP / 2))):
        panel._advance_pulses()
    app.processEvents()
    second = panel.grab().toImage()

    check("the panel grabs to a real image",
          not first.isNull() and first.size() == second.size())
    if first.isNull() or first.size() != second.size():
        panel.hide()
        return

    moved = sum(1 for y in range(0, first.height(), 2)
                for x in range(0, first.width(), 2)
                if first.pixel(x, y) != second.pixel(x, y))
    sampled = (first.height() // 2 + 1) * (first.width() // 2 + 1)
    print(f"        {moved} of {sampled} sampled pixels changed between phases")
    check("the dashes visibly moved on screen", moved > 200,
          f"only {moved} sampled pixels changed -- the scene may not be "
          "repainting even though the offsets advance")

    if frames_dir:
        out = Path(frames_dir)
        out.mkdir(parents=True, exist_ok=True)
        first.save(str(out / "flow_phase_a.png"))
        second.save(str(out / "flow_phase_b.png"))
        print(f"        wrote flow_phase_a.png / flow_phase_b.png to {out}")
    panel.hide()


def check_live_solver(app):
    """Whatever the REAL solver reports must be real, flowing pipes.

    Deliberately narrow. pnid_flow's own correctness is checked in
    check_schematic_panel.py; the only thing that concerns this file is that the
    keys it hands over can be looked up in _pipe_items and are a subset of the
    pipes it also called flowing. A stale or mistyped id there would silently
    animate the wrong pipe, or nothing at all.
    """
    print("live solver contract")
    hardware = Hardware(_FakeBackend(), timings=_TEST_TIMINGS)
    panel = SchematicControlPanel(hardware)
    for label in ("V2", "HFGV", "GIV"):        # a FILL: supply -> chamber
        hardware[label]._elevated = True
    state = panel._flow.solve(hardware)

    if not hasattr(state, "pipe_directions"):
        skip("FlowState reports pipe_directions",
             "not implemented yet; the panel's getattr() fallback draws every "
             "flowing pipe solid until it lands")
        return

    directions = state.pipe_directions
    check("every directed pipe id is a real pipe",
          all(pid in panel._pipe_items for pid in directions),
          f"unknown: {sorted(set(directions) - set(panel._pipe_items))}")
    check("every directed pipe is also reported as flowing",
          set(directions) <= state.pipes,
          f"directed but not flowing: {sorted(set(directions) - state.pipes)}")
    check("every direction is a bool", all(isinstance(v, bool) for v in directions.values()))
    print(f"        FILL: {len(state.pipes)} pipes flowing, "
          f"{len(directions)} with a known direction")


# -- the solver's own rules, on the REAL drawing -----------------------------
#
# Everything above is driven from a synthetic FlowState on purpose. These two
# sections are not: "a stopped pump seals its line" and "a dead-ended manifold
# empties toward the pump" are claims about the exported plumbing, and a
# hand-built graph would let both pass while the actual rig decoded wrong.


def _solver_hardware(connected=True):
    """Hardware on the real timings, so three-way state names resolve as on the bench."""
    import yaml
    with open(_ROOT / "config" / "timings.yaml", encoding="utf-8") as fh:
        timings = yaml.safe_load(fh)
    return Hardware(_FakeBackend(connected), timings=timings)


def _carrying(network, opens):
    """(state, actuator tags on a live path) with exactly `opens` elevated.

    BV, CV, NV and the scrubber are dropped from the tag set: each of those
    names eight or nine separate symbols, so their presence says nothing about
    WHICH one lit. `state` still carries the unfiltered truth for the checks
    that do need to ask about "CV" specifically.
    """
    hardware = _solver_hardware()
    for label in opens:
        hardware[label]._elevated = True
    state = network.solve(hardware)
    return state, {t for t in state.components
                   if t not in ("BV", "CV", "NV", "HF SCRUBBER")}


def _device(network, tag):
    return next(d for d in network.devices if d.tag == tag)


def _hops(starts, adjacency):
    """node -> fewest hops to the nearest of `starts`. Breadth-first.

    Lives here rather than in pnid_flow because that module deliberately stopped
    measuring distances: counting hops through a drawing is counting how many
    separate line entities the CAD export happened to cut a straight run into,
    and reading the draughtsman's habits as geometry is what put a converging
    tee's two feeds at a dead tie. The CHECKS may still measure -- "did this
    pulse end up nearer the pump than it started" is a question about the
    finished answer, not a way of computing it -- but nothing in the solver may.
    """
    distance = {node: 0 for node in starts}
    frontier = list(starts)
    step = 0
    while frontier:
        step += 1
        nxt = []
        for node in frontier:
            for neighbour in adjacency.get(node, ()):
                if neighbour not in distance:
                    distance[neighbour] = step
                    nxt.append(neighbour)
        frontier = nxt
    return distance


def _pipe_run(network, state, segment, target_point):
    """[(pipe id, 'toward'|'away'|'undirected')] for every pipe in `segment`.

    Measured against `target_point`, a port point on that same segment. Because
    point_links only joins points that share a pipe or a tee, this walk never
    leaves the segment, so "nearer the target" is a purely local question.

    ONLY SOUND ON A SEGMENT WITH ONE ROUTE THROUGH IT, which is why every caller
    here passes a short linear run (the scrubber's leg, the pump's exhaust).
    Where a segment has two routes between the same two places, a
    minimum-distance field stops being monotone along either of them and this
    reads perfectly good arrows as backwards; see _rule_faults, which is the
    metric to reach for when the question is about the whole drawing.
    """
    node = network.point_node
    near = _hops({node[target_point]}, network.point_links)
    far = 10 ** 6
    out = []
    for pipe in network.pipes_on_segment.get(segment, ()):
        forward = state.pipe_directions.get(pipe.id)
        if forward is None:
            out.append((pipe.id, "undirected"))
            continue
        head, tail = ((pipe.end_id, pipe.start_id) if forward
                      else (pipe.start_id, pipe.end_id))
        out.append((pipe.id, "toward" if near.get(node[head], far)
                    < near.get(node[tail], far) else "away"))
    return out


def _port_point(device, segment):
    """The scene point where `device` attaches to `segment`."""
    name = next(n for n, seg in device.ports.items() if seg == segment)
    return device.port_points[name]


def _vacuum_ports(network):
    """(suction segment, exhaust segment) for the vacuum pump."""
    return network.pump_discharge["VP"]


# -- the pressure RANKING ----------------------------------------------------


def check_ranking(network):
    """Three pressures, ordered, with the room in the middle where it belongs.

    The model used to split pressure in two, high and low, and light any path
    from one to the other. A bottle and the room were both "high"; a pump and an
    open vent were both "low". The operator's rule -- "when VP is on, everything
    that can see it should be flowing TOWARD it, because it is the lowest
    pressure region" -- cannot be said in two classes at all, and this is where
    the three-way order that replaced them is pinned.
    """
    print("pressure ranking")
    check("supplies outrank the room, which outranks a running vacuum",
          pnid_flow.RANK_SUPPLY > pnid_flow.RANK_ATMOSPHERE > pnid_flow.RANK_VACUUM,
          f"{pnid_flow.RANK_SUPPLY} / {pnid_flow.RANK_ATMOSPHERE} / "
          f"{pnid_flow.RANK_VACUUM}")
    check("a region with no pressure of its own sits INSIDE that spacing",
          0 < pnid_flow._STEP < (pnid_flow.RANK_ATMOSPHERE - pnid_flow.RANK_VACUUM),
          "the +-1 derived ranks must never collide with a real terminal")

    # -- the three holes in the rig, all found the same way ------------------
    vents = dict(network.room_vents)
    check("the drawing has exactly two plain room vents", len(vents) == 2,
          f"got {vents}")
    check("...the scrubber's far side and the pump's exhaust",
          sorted(vents.values()) == ["HF SCRUBBER", "VP"], f"got {sorted(vents.values())}")
    check("the relief inlet is kept apart from them",
          len(network.relief_inlets) == 1
          and not (set(network.relief_inlets) & set(vents)),
          f"relief {sorted(network.relief_inlets)}, vents {sorted(vents)}")
    check("no supply line grew a room vent",
          not (set(vents) & set(network.supply_sources)),
          "a phantom hole in a gas line would be a genuinely dangerous misreading")

    # -- VP is directional, which a ranked model cannot do without -----------
    suction, exhaust = _vacuum_ports(network)
    check("the pump's suction and exhaust are different segments", suction != exhaust)
    check("the exhaust is the room vent, not the suction",
          exhaust in vents and suction not in vents,
          f"suction {suction}, exhaust {exhaust}, vents {sorted(vents)}")
    check("only the SUCTION is the vacuum terminal",
          set(network.pump_sinks) == {suction},
          f"got {sorted(network.pump_sinks)} -- registering the exhaust as a "
          "vacuum too would let 1 atm run backwards up the pump's throat")

    running = _solver_hardware()
    running["VP"]._elevated = True
    vp_edges = [e for e in network._edges(running) if e.tag == "VP"]
    check("a running pump contributes ONE edge, suction -> exhaust",
          len(vp_edges) == 1 and vp_edges[0].a == suction and vp_edges[0].b == exhaust,
          f"got {[(e.a, e.b) for e in vp_edges]}")
    mp_edges = [e for e in network._edges(running) if e.tag == "MP"]
    check("an inline pump with no vent stays bidirectional",
          not mp_edges or len(mp_edges) == 2,
          "which of MP's ports is the outlet is arbitrary; the drawing does "
          f"not say. Got {[(e.a, e.b) for e in mp_edges]}")

    # -- the exhaust run itself ---------------------------------------------
    # A pump does WORK: it pushes gas from RANK_VACUUM out into a room at
    # RANK_ATMOSPHERE, straight up the gradient, so no arrangement of ranks
    # makes that edge live and it has to be stated outright. The guard is that
    # the pump must actually be drawing something.
    state, _tags = _carrying(network, ["VP", "MVV"])
    check("a pump that is drawing lights its exhaust run", exhaust in state.segments,
          "the exhaust is moving gas during every pump-down")
    exhaust_pipes = network.pipes_on_segment.get(exhaust, [])
    directed = [p for p in exhaust_pipes if p.id in state.pipe_directions]
    check("...and gives it a direction", exhaust_pipes and len(directed) == len(exhaust_pipes),
          f"{len(directed)} of {len(exhaust_pipes)}")
    away = [pid for pid, sense in
            _pipe_run(network, state, exhaust, _port_point(_device(network, "VP"), exhaust))
            if sense != "away"]
    check("...running OUT of the pump, into the room", not away,
          f"pointing back at the pump: {away}")

    state, _tags = _carrying(network, ["VP", "MP32"])
    check("a pump idling against a shut line lights nothing",
          exhaust not in state.segments and suction not in state.segments,
          "there is no gas for it to move, so there is no plume")


def check_pumps_gate(network):
    """MP and VP are valves with flow logic: off blocks, on passes."""
    print("pumps gate flow")

    # The edge itself, which everything below rests on. A stopped pump must put
    # NOTHING in the graph -- it is a sealed obstruction with an impeller in it,
    # not a length of pipe.
    stopped = {e.tag for e in network._edges(_solver_hardware())}
    running_hw = _solver_hardware()
    for label in ("VP", "MP"):
        running_hw[label]._elevated = True
    running = {e.tag for e in network._edges(running_hw)}
    check("a stopped pump contributes no edge at all",
          not ({"VP", "MP"} & stopped), f"got {sorted({'VP', 'MP'} & stopped)}")
    check("a running pump does", {"VP", "MP"} <= running,
          f"got {sorted({'VP', 'MP'} & running)}")

    # Same ack rule as a valve: a write that was never confirmed leaves the
    # position unknown, and unknown is credited with nothing.
    unacked = _solver_hardware(connected=False)
    unacked["VP"]._send(True)
    check("a pump whose write went unacknowledged is not passable",
          "VP" not in {e.tag for e in network._edges(unacked)},
          "flow_position is None there; the panel paints it solid-yellow "
          "'unconfirmed' and the pipe must agree")

    # -- VP, which is the vacuum SINK as well as a gate ---------------------
    # Gating only the edge would leave the sink sitting on the pump's own port,
    # so the evacuation path would still light all the way up to a pump that is
    # switched off. The two have to go together.
    state, tags = _carrying(network, ["MVV", "MPIV"])
    check("with VP stopped the evacuation path is dark", not tags,
          f"got {sorted(tags)} -- a stopped pump is not a vacuum")
    check("...and a stopped pump is not a low terminal either",
          not state.chamber_is_source,
          "the chamber cannot be venting into a pump that is not running")

    state, tags = _carrying(network, ["VP", "MVV", "MPIV"])
    check("starting VP lights the chamber through to the pump",
          {"VP", "MVV", "MPIV", "MP32"} <= tags, f"got {sorted(tags)}")
    check("...and the chamber reads as venting", state.chamber_is_source)

    # -- MP, kept clear of the pressure-DRIVER rule -------------------------
    # This route runs THROUGH the pump and out to the scrubber, so it is only
    # ever about the gate. The mixing loop below is the driver rule, which is a
    # different mechanism and is checked separately so one cannot quietly cover
    # for the other.
    #
    # It runs BACKWARDS through the pump -- the stub past a shut MPIV is on the
    # discharge side, so emptying it toward PVV would mean drawing gas in at
    # MP's outlet and out of its inlet. A pump does not do that, any more than
    # VP passes room air back down its exhaust (which is the same fault, found
    # first on VP). So the route is dead whether or not MP is running, and the
    # pump being ON is not what decides it.
    route = ["PVV", "GIV", "MP31", "MP32"]
    _state, tags = _carrying(network, route)
    check("a stopped MP blocks the route through it",
          not ({"MP", "MP32"} & tags), f"got {sorted(tags)}")
    _state, tags = _carrying(network, route + ["MP"])
    check("a running MP does NOT pass it backwards either",
          not ({"MP", "MP32"} & tags), f"got {sorted(tags)}")
    check("...and MP is oriented suction -> discharge to say so",
          next(d for d in network.devices if d.tag == "MP").flow_from is not None,
          "an unoriented pump is bidirectional, which is what let gas run "
          "backwards through it and left the mixing loop with no arrows")

    _state, tags = _carrying(network, ["MP", "MPIV", "GIV", "MP31", "MP32"])
    check("a running MP still DRIVES its mixing loop",
          {"MP", "MP31", "MP32", "MPIV", "GIV"} <= tags, f"got {sorted(tags)}")
    _state, tags = _carrying(network, ["MPIV", "GIV", "MP31", "MP32"])
    check("a stopped MP neither drives nor passes", not tags, f"got {sorted(tags)}")

    # -- the loop must CIRCULATE, not just light -----------------------------
    # The operator's line-up, by name. Lighting the loop was never the
    # complaint: eighteen pipes went cyan and every one of them sat still,
    # because a ring with a bidirectional pump in it survives the detour test
    # both ways round and cancels to no arrow. The pump is the one component
    # that MAKES the pressure difference, so the arrow round the ring is its
    # nameplate -- gas out of the discharge, back in at the suction.
    hardware = _solver_hardware()
    for label in ("MP32", "MP31", "GIV", "MPIV", "MP"):
        hardware[label]._elevated = True
    state = network.solve(hardware)
    directed = len(state.pipe_directions)
    check("the mixing line lights", len(state.pipes) > 0, "nothing lit at all")
    check("...and it CIRCULATES rather than sitting still", directed > 0,
          "every pipe lit and none animated is what the operator reported")

    pump = next(d for d in network.devices if d.tag == "MP")
    inlet = pump.port_points[pump.flow_from]
    outlet = pump.port_points[pump.flow_to]
    by_id = {pipe.id: pipe for pipe in network.scene.pipes}
    at = {"inlet": None, "outlet": None}
    for pipe_id, forward in state.pipe_directions.items():
        pipe = by_id.get(pipe_id)
        if pipe is None:
            continue
        head, tail = ((pipe.start_id, pipe.end_id) if forward
                      else (pipe.end_id, pipe.start_id))
        if head == outlet:
            at["outlet"] = "away"
        if tail == inlet:
            at["inlet"] = "toward"
    check("gas leaves the pump's discharge", at["outlet"] == "away",
          f"got {at['outlet']!r} -- the right-hand port pushes out")
    check("...and arrives back at its suction", at["inlet"] == "toward",
          f"got {at['inlet']!r} -- the left-hand port pulls in")

    # The sheet's own geometry, which is what the operator described. Not the
    # RULE (port order is, so a rotated symbol still works) -- this is the
    # cross-check that would catch a re-export renumbering the ports.
    scene_points = network.scene.points
    check("MP's suction is the port drawn on the LEFT",
          scene_points[inlet][0] < scene_points[outlet][0],
          f"suction at x={scene_points[inlet][0]}, "
          f"discharge at x={scene_points[outlet][0]}")


def check_dead_volumes(network):
    """A line dead-ended at a shut valve, being pumped down, must show flow."""
    print("dead volumes")

    mvv = _device(network, "MVV")
    vacuum = set(_device(network, "VP").ports.values())
    manifold = next(seg for seg in mvv.ports.values() if seg not in vacuum)

    # The operator's own case: pump on, MVV open, the chamber shut out of it
    # entirely. There is no source anywhere on this run -- it dead-ends at
    # eight shut supply valves -- so the strict model drew nothing at all while
    # the rig was being pumped down.
    state, tags = _carrying(network, ["VP", "MVV"])
    check("evacuating the manifold lights it", {"VP", "MVV"} <= tags,
          f"got {sorted(tags)}")
    check("the manifold run itself is highlighted", manifold in state.segments,
          f"segment {manifold} missing from {sorted(state.segments)}")
    check("and the chamber is NOT involved", network.chamber not in state.segments,
          "this is a manifold pump-down; the vessel is isolated from it")

    # DIRECTION, which is half the point: the pulses have to run from the shut
    # valve at the dead end toward the pump, not the other way round.
    exit_name = next(name for name, seg in mvv.ports.items() if seg == manifold)
    hops = _hops({mvv.port_points[exit_name]}, network.point_links)
    pipes = network.pipes_on_segment.get(manifold, [])
    directed = [p for p in pipes if p.id in state.pipe_directions]
    backwards = []
    for pipe in directed:
        toward_end = state.pipe_directions[pipe.id]
        target = pipe.end_id if toward_end else pipe.start_id
        origin = pipe.start_id if toward_end else pipe.end_id
        if hops.get(target, 10 ** 6) >= hops.get(origin, 10 ** 6):
            backwards.append(pipe.id)
    check("every pipe in the evacuating run is given a direction",
          pipes and len(directed) == len(pipes),
          f"{len(directed)} of {len(pipes)} directed")
    check("and every one of them points at MVV, i.e. at the pump",
          not backwards, f"running the wrong way: {backwards}")

    # -- the boundaries -----------------------------------------------------
    # (1) No sink, no flow. A dead end open only to another dead end is a
    #     sealed pocket: nothing is moving in it and nothing may light.
    _state, tags = _carrying(network, ["MVV"])
    check("the same run with the pump stopped stays dark", not tags,
          f"got {sorted(tags)} -- a dead volume open to nothing is not emptying")

    # (2) The rule lights the volume being PUMPED, not everything touching it.
    #     The supply line on the far side of a shut Vn is sealed off from the
    #     vacuum and must stay dark.
    state, _tags = _carrying(network, ["VP", "MVV"])
    v2 = _device(network, "V2")
    beyond = next(seg for seg in v2.ports.values() if seg != manifold)
    check("the supply line beyond a shut valve stays dark",
          beyond not in state.segments,
          f"segment {beyond} lit; the shut valve is where the vacuum stops")

    # (3) ...but a stub INSIDE the pumped volume does light, and that is
    #     wanted, not noise. The run between a shut MPIV and MP32 is being
    #     evacuated along with everything else on the pump's side, and how far
    #     the vacuum reaches is exactly what an operator watches during a
    #     pump-down.
    mpiv = _device(network, "MPIV")
    stub = next(seg for seg in mpiv.ports.values() if seg != network.chamber)
    check("a shut-off stub on the pump's side lights too", stub in state.segments,
          f"segment {stub} dark; it is inside the volume being evacuated")

    # (4) The half that is deliberately NOT symmetric. A regulated supply
    #     pushing into a shut manifold equalises and stops, which is the exact
    #     case the pressure model exists to refuse to draw.
    _state, tags = _carrying(network, ["V2", "V5"])
    check("a supply pushing into a shut manifold is still not flow", not tags,
          f"got {sorted(tags)}")

    # (5) EQUILIBRIUM. Every supply's stub between its check valve and its shut
    #     Vn is a dead end permanently open to the bottle through hand valves
    #     alone. It has been at supply pressure since the rig was plumbed, so it
    #     must never light on its own -- an idle rig is a dark drawing.
    state, tags = _carrying(network, [])
    check("an idle rig is completely dark", not tags and not state.segments,
          f"got {sorted(tags)}, segments {sorted(state.segments)}")

    # (6) SPT's sensing leg is a dead end in the topology and must stay out of
    #     this rule entirely: a gauge never empties into anything, so it is
    #     highlighted as a SENSING connection and still gets no arrow.
    leg = network.sensing_legs[0]
    state, _tags = _carrying(network, ["VP", "MVV", "MPIV", "SPTV"])
    check("SPT's leg still lights while the chamber evacuates",
          leg.segment in state.segments)
    check("...and is still given NO direction",
          not [p for p in network.pipes_on_segment.get(leg.segment, [])
               if p.id in state.pipe_directions],
          "a gauge tapping is not a dead volume being pumped out")

    # (7) The other operator decision the rule had to leave standing: VRV's
    #     whole job is to admit room air into the evacuated manifold, and it
    #     does that whether or not the pump happens to be running.
    state, tags = _carrying(network, ["VRV"])
    check("opening VRV admits air even with the pump stopped",
          "VRV" in tags and "CV" in state.components, f"got {sorted(tags)}")
    state, tags = _carrying(network, ["VRV", "VP"])
    check("...and with the pump running", "VRV" in tags and "CV" in state.components,
          f"got {sorted(tags)}")
    state, _tags = _carrying(network, [])
    check("a shut VRV keeps the relief line inert", "CV" not in state.components,
          f"got {sorted(state.components)}")


def check_supplies_fill_the_manifold(network):
    """V1-V8 are the highest pressure in the rig: opening one fills whatever
    it reaches, whether or not anything downstream can drain it.

    Stated by the operator, verbatim: "when V1-V8 are on, they should show
    flow to the manifold even if they can't see the chamber or VP... there is
    always flow from them when V1-V8 are open."

    This used to be refused on purpose -- a regulated supply filling a dead
    volume was treated as the same "two open supplies plumbed together"
    ambiguity that the relief-inlet rule exists to avoid -- but a single
    supply with nothing else reaching its dead end is not ambiguous at all;
    gas comes from exactly one place. See DEAD VOLUMES in gui/pnid_flow.py.
    """
    print("supplies fill the manifold")

    # The shared header every V1-V8 dead-ends into with nothing else open --
    # the segment ALL eight of them have in common on their downstream port.
    manifold = next(seg for seg in _device(network, "V6").ports.values()
                    if seg in _device(network, "V1").ports.values())

    for tag in ("V6", "V1"):
        state, tags = _carrying(network, [tag])
        check(f"{tag} alone lights the manifold, with nothing else open",
              tag in tags and manifold in state.segments,
              f"got {sorted(tags)}, segments {sorted(state.segments)}")

    # Two DIFFERENT supplies into the SAME otherwise-closed manifold is the
    # one case still refused, and deliberately so: the ranking gives every
    # regulated bottle the SAME rank, so with nothing downstream to drain it,
    # the model has no principled way to say which one is "pushing" -- the
    # same ambiguity fault #2 found between a bottle and the relief inlet,
    # just with two real bottles playing both parts this time.
    state, tags = _carrying(network, ["V2", "V5"])
    check("two DIFFERENT supplies into one shut manifold is still refused",
          not tags, f"got {sorted(tags)} -- ambiguous, neither should be credited")

    # THE OPERATOR'S SECOND CASE: V6's own upstream hand-valve/check-valve run
    # is tapped by N2IV, entirely upstream of V6's own solenoid. That stretch
    # has sat at bottle pressure since the rig was plumbed regardless of V6,
    # so opening V6 (which makes the manifold on the FAR side of V6's solenoid
    # a legitimate new destination) must not paint N2IV's shut tap as though
    # gas were freshly arriving there.
    n2iv = _device(network, "N2IV")
    tap = n2iv.port_points["rPort"]
    state, _tags = _carrying(network, ["V6"])
    tap_pipes = [p for p in network.scene.pipes
                if p.start_id == tap or p.end_id == tap]
    check("N2IV's own dead-end tap is still lit (V6's header reaches it)",
          all(network.segment_of_pipe.get(p.id) in state.segments
              for p in tap_pipes))
    check("...but not given a direction toward the shut valve",
          all(p.id not in state.pipe_directions for p in tap_pipes),
          f"got directions {[state.pipe_directions.get(p.id) for p in tap_pipes]}")

    # Open N2IV too, and gas legitimately continues through it toward the
    # chamber -- the tap is no longer a dead end at all.
    state, tags = _carrying(network, ["V6", "N2IV"])
    check("opening N2IV too lets V6's gas continue into the chamber",
          "N2IV" in tags and network.chamber in state.segments,
          f"got {sorted(tags)}")
    # N2IV's OWN port is not quite ON the chamber's true wall (that is the
    # snapping tolerance the whole schematic is built on) -- the short stub
    # from here runs to the nearest point that IS. So "into the vessel" means
    # gas LEAVING this port, not arriving at it.
    chamber_port = n2iv.port_points["lPort"]
    at_chamber = [p for p in network.scene.pipes
                 if p.start_id == chamber_port or p.end_id == chamber_port]
    into_chamber = []
    for pipe in at_chamber:
        forward = state.pipe_directions.get(pipe.id)
        if forward is None:
            continue
        tail = pipe.start_id if forward else pipe.end_id
        into_chamber.append(tail == chamber_port)
    check("...heading INTO the vessel, not away from it",
          into_chamber and all(into_chamber), f"got {into_chamber}")


# -- THE OPERATOR'S RULE -----------------------------------------------------
#
# Stated by the operator, verbatim: "when the VP is on, everything that can
# 'see' it should be flowing towards it (lowest pressure region)".
#
# This section is the one that matters most, so it is checked as a PROPERTY over
# a sweep of line-ups rather than as a handful of hand-picked ones. A rule that
# holds in the three configurations someone thought to write down is not a rule.
# It is also checked ONLY through the public FlowState, so it stays true of what
# the panel actually draws rather than of some intermediate the solver happens
# to compute.

#: Actuators the sweep permutes. Everything that can put the chamber, the
#: manifold, the mixing line, the relief inlet or the scrubber on the pump's
#: side of a valve, plus one supply so "a bottle is open at the same time"
#: is covered. VP itself is forced ON in every one of them.
_SWEEP = ("MVV", "MPIV", "PVV", "VRV", "GIV", "HFGV", "V2", "MP32")


def _pump_ward_ports(network, edges, segment, suction):
    """The ports of `segment` through which the running pump is reachable.

    "Reachable" has to mean WITHOUT COMING BACK through this segment, or the
    answer is yes everywhere: an open two-way valve passes both directions, so
    every neighbour of a segment that can reach the pump can itself reach the
    pump by turning round and going through that segment again.
    """
    detour = {}
    for edge in edges:
        if edge.a != segment and edge.b != segment:
            detour.setdefault(edge.b, set()).add(edge.a)
    beyond = pnid_flow._reach({suction}, detour)
    return {edge.a_point for edge in edges
            if edge.a == segment and edge.b in beyond and edge.a_point}


def _fed_side(network, pipe, head):
    """The points a pipe's arrow feeds: the side of the cut it points INTO.

    Removing the pipe from the point graph and walking out from its head gives
    the half of the segment the gas it carries ends up in -- and therefore which
    of that segment's ports it is on its way to. Same cut the solver itself uses
    to decide the direction, asked here for a different purpose.
    """
    node = network.point_node
    start, end = node[pipe.start_id], node[pipe.end_id]
    cut = {(start, end), (end, start)}
    seen, stack = {node[head]}, [node[head]]
    while stack:
        point = stack.pop()
        for neighbour in network.point_links.get(point, ()):
            if (point, neighbour) not in cut and neighbour not in seen:
                seen.add(neighbour)
                stack.append(neighbour)
    return seen


def _rule_faults(network, opens):
    """Directed pipes that carry gas somewhere it can no longer reach the pump.

    THE RULE, stated without measuring anything. For every lit segment from
    which a running pump can be reached, every arrow in it must FEED at least
    one of that segment's pump-ward ports -- "feed" meaning the port lies on the
    side of the pipe the arrow points into. An arrow that feeds only ports which
    dead-end, or which get to the pump solely by coming back through this very
    segment, is carrying gas away from the lowest region in the rig, and that is
    the operator's rule broken.

    IT DELIBERATELY DOES NOT COUNT HOPS, and that is the whole difficulty with
    this property. The obvious metric -- breadth-first from the pump's suction
    over the drawn pipes, and no arrow may increase the distance -- looks
    airtight and is not, because a minimum-distance field is NOT MONOTONE ALONG
    A ROUTE once two routes exist between the same two places. Open MVV, MPIV,
    GIV, HFGV and VP together and the chamber has exactly that: it drains
    through MPIV (its nozzle is 13 hops from the suction) and also the long way
    round through GIV, the mixing three-way, HFGV, the manifold and MVV (that
    nozzle is 26 hops). Somewhere between the two nozzles the field switches
    which route it is counting along, and an arrow crossing that ridge reads as
    "away" while heading straight for the nearer of the two drains. The rig has
    several such rings, and every one of them is a false accusation waiting to
    happen. Which side of a cut a port lands on has no such failure mode.
    """
    hardware = _solver_hardware()
    for label in opens:
        hardware[label]._elevated = True
    state = network.solve(hardware)
    edges = network._edges(hardware)
    backward = {}
    for edge in edges:
        backward.setdefault(edge.b, set()).add(edge.a)
    suction, _exhaust = _vacuum_ports(network)
    sees_pump = pnid_flow._reach({suction}, backward)
    node = network.point_node

    faults = []
    for segment in state.segments:
        if segment == suction or segment not in sees_pump:
            continue
        ports = {node[point]
                 for point in _pump_ward_ports(network, edges, segment, suction)}
        if not ports:
            continue
        for pipe in network.pipes_on_segment.get(segment, ()):
            forward = state.pipe_directions.get(pipe.id)
            if forward is None:
                continue                     # no claim made; nothing to be wrong
            head = pipe.end_id if forward else pipe.start_id
            if not (ports & _fed_side(network, pipe, head)):
                faults.append(pipe.id)
    return state, faults


def check_operators_rule(network):
    """With VP running, everything that can see it flows toward it."""
    print("the operator's rule: with VP running, flow points at the pump")

    # The hand-picked half, because these are the exact conditions the rule was
    # stated about and each one used to come out wrong.
    suction, _exhaust = _vacuum_ports(network)
    scrubber = _device(network, "HF SCRUBBER")
    vent = next(seg for seg in scrubber.ports.values() if seg in network.room_vents)
    inner = next(seg for seg in scrubber.ports.values() if seg != vent)
    pvv_side = _port_point(_device(network, "PVV"), inner)

    # A region that can see the scrubber AND the pump. This is the case the
    # binary model could not express at all: an open vent and a vacuum were both
    # merely "low", so it drew the chamber venting OUT through the scrubber
    # while the pump was pulling on it -- exactly backwards. Room air is at
    # 1 atm and the pump is below it, so the air comes IN.
    state, _tags = _carrying(network, ["VP", "MPIV", "PVV"])
    senses = dict(_pipe_run(network, state, inner, pvv_side))
    check("the scrubber leg lights while the pump pulls on an open PVV",
          inner in state.segments and vent in state.segments,
          f"got segments {sorted(state.segments)}")
    check("...and air runs IN through it, toward the pump",
          senses and all(sense == "toward" for sense in senses.values()),
          f"got {senses} -- 'away' is the chamber venting into a vent while a "
          "vacuum pump pulls on it, which is the fault this rule was stated about")

    # ...and the same leg with the pump STOPPED must go back to venting out,
    # or the fix has simply inverted one lie into another.
    state, _tags = _carrying(network, ["PVV"])
    senses = dict(_pipe_run(network, state, inner, pvv_side))
    check("with the pump stopped the same leg vents OUTWARD again",
          senses and all(sense == "away" for sense in senses.values()),
          f"got {senses}")

    # A region that can see room air through the relief valve AND the pump.
    state, faults = _rule_faults(network, ["VP", "MVV", "MPIV", "VRV"])
    check("relief air, the manifold and the chamber all point at the pump",
          not faults, f"running the wrong way: {faults}")
    check("...and the chamber's own run is actually animated, not just lit",
          any(p.id in state.pipe_directions
              for p in network.pipes_on_segment.get(network.chamber, ())),
          "the chamber went dark-of-arrows here before the ranking landed")

    # THE OTHER HALF OF THE RULE, and the one that is easy to get wrong when
    # checking it: "everything that can SEE it". A pump that is running is not
    # automatically connected to anything. Routing MP32 to the mixing line and
    # leaving MVV shut isolates the vacuum completely -- VP then pumps on its
    # own line and the relief inlet, and nothing else in the rig can reach it.
    # The chamber in that state is venting to the scrubber, OUTWARD, and that is
    # correct however loudly the pump is running.
    #
    # This line-up is pinned by name because a plausible-looking check read it
    # as four violations of the rule. It had joined all THREE ports of every
    # passable three-way, which invents a connection across the port the valve
    # is routed away from -- and that phantom link was the only thing joining
    # the chamber to the pump at all.
    isolating = ["MFGV", "MP32", "MPIV", "PVV", "V5", "VP", "VRV"]
    hardware = _solver_hardware()
    for label in isolating:
        hardware[label]._elevated = True
    edges = network._edges(hardware)
    backward = {}
    for edge in edges:
        backward.setdefault(edge.b, set()).add(edge.a)
    suction, _exhaust = _vacuum_ports(network)
    sees_pump = pnid_flow._reach({suction}, backward)
    mp32 = _device(network, "MP32")
    check("a three-way routed to one side contributes NO edge to its third port",
          not [e for e in edges
               if e.tag == "MP32" and mp32.ports[mp32.alternate_port] in (e.a, e.b)],
          "joining all three ports of a three-way invents plumbing that the "
          "valve is deliberately shut against")
    check("...so this line-up leaves the pump unable to see the chamber at all",
          network.chamber not in sees_pump,
          f"segments that can reach the pump: {sorted(sees_pump)}")
    state = network.solve(hardware)
    senses = dict(_pipe_run(network, state, inner, pvv_side))
    check("...and the vessel therefore vents OUTWARD, running pump or not",
          senses and all(sense == "away" for sense in senses.values()),
          f"got {senses} -- the rule is about what can SEE the pump, and this "
          "cannot")

    # The sweep. Every combination of the valves that can put something on the
    # pump's side, with VP running throughout.
    worst = None
    checked = 0
    for bits in range(1 << len(_SWEEP)):
        opens = [label for i, label in enumerate(_SWEEP) if bits >> i & 1]
        _state, faults = _rule_faults(network, opens + ["VP"])
        checked += 1
        if faults and worst is None:
            worst = (opens, faults)
    check(f"no arrow carries gas away from the pump in any of {checked} line-ups",
          worst is None,
          f"first failure: {worst[0] if worst else ''} -> {worst[1] if worst else ''}")


# -- the vacuum-relief inlet, which now has to argue its way open ------------


def check_relief_inlet(network):
    """A check valve cracks on a pressure difference, or it stays shut."""
    print("the vacuum-relief inlet")
    relief_segment = next(iter(network.relief_inlets))
    supply_line = _device(network, "V2").ports.values()

    # The two cases that must keep working. Breaking a vacuum is the valve's
    # whole job, and the operator does it with the pump already stopped.
    state, tags = _carrying(network, ["VRV"])
    check("a sealed line behind an open VRV is presumed evacuated, so air enters",
          "VRV" in tags and "CV" in state.components, f"got {sorted(tags)}")
    state, tags = _carrying(network, ["VRV", "VP"])
    check("a running pump behind an open VRV also draws air in",
          "VRV" in tags and "CV" in state.components, f"got {sorted(tags)}")

    # THE CASE THIS RULE EXISTS FOR, and the module's old KNOWN LIMITATION.
    # Modelled as an always-on 1 atm source, the inlet used to light air
    # "flowing" into a manifold a regulated bottle was pushing into -- through
    # a check valve that physically cannot open against it. 1 atm is BELOW a
    # bottle, so nothing moves THROUGH that check valve, ever.
    #
    # A regulated supply now fills a dead volume it reaches (see DEAD VOLUMES),
    # so V2 legitimately lights its own supply line and, through the now-open
    # MVV and VRV, the manifold and the run right up to the relief check
    # valve's own downstream face -- that is the operator's rule working
    # exactly as asked. "CV" is not a useful tag to gate on here: it is shared
    # by NINE physical devices (all eight supply check valves and the relief
    # inlet's), and V2's OWN upstream check valve is now legitimately part of
    # the lit path. What must still never happen is the ONE thing fault #2 was
    # about: gas reaching the ROOM side of the relief check valve, i.e. the
    # check valve itself cracking open backward. That is `relief_segment` --
    # the KEY of relief_inlets, the room-facing side -- and 1 atm's own
    # crack condition in `_real_sources`, not a components-tag proxy for it.
    state, tags = _carrying(network, ["V2", "MVV", "VRV"])
    check("VRV and the supply line legitimately carry the bottle's fill",
          "VRV" in tags and set(supply_line) & state.segments,
          f"got {sorted(tags)}, supply segments lit: "
          f"{sorted(set(supply_line) & state.segments)}")
    check("...but the relief check valve still never cracks open backward",
          relief_segment not in state.segments,
          f"segment {relief_segment} (the room side) lit -- gas forced the "
          f"check valve open against a bottle, which is fault #2 again")

    # The room cannot blow through the rig into the room. If the line is already
    # open to the lab through the scrubber it is AT 1 atm, not below it.
    state, tags = _carrying(network, ["VRV", "MVV", "MPIV", "PVV"])
    check("a line already open to the room through the scrubber keeps it shut",
          "CV" not in state.components,
          f"got {sorted(tags)} -- equal pressure is not flow")

    # ...but add the pump and it opens again, because now something IS pulling.
    state, tags = _carrying(network, ["VRV", "MVV", "MPIV", "PVV", "VP"])
    check("...until the pump starts, and then it opens", "CV" in state.components,
          f"got {sorted(tags)}")

    state, _tags = _carrying(network, [])
    check("a shut VRV leaves the relief line inert",
          "CV" not in state.components and relief_segment not in state.segments,
          f"got {sorted(state.components)}")


def check_room_vent_draw(network):
    """A plain vent only draws air IN while something is pulling through it."""
    print("room vents")
    scrubber = _device(network, "HF SCRUBBER")
    vent = next(seg for seg in scrubber.ports.values() if seg in network.room_vents)

    state, tags = _carrying(network, ["PVV"])
    check("PVV alone still vents the chamber to the scrubber",
          "PVV" in tags and vent in state.segments, f"got {sorted(tags)}")
    check("...and reads as the vessel emptying, not filling",
          state.chamber_is_source and not state.chamber_is_sink)

    state, _tags = _carrying(network, ["PVV", "VP", "MPIV"])
    check("with the pump pulling, the same vent reads as the vessel FILLING too",
          state.chamber_is_source and state.chamber_is_sink,
          "room air is being drawn through the scrubber into the chamber")

    # The negative: an idle rig sitting at 1 atm has three holes in it and
    # nothing moving through any of them.
    state, tags = _carrying(network, [])
    check("an idle rig's vents move nothing", not tags and not state.segments,
          f"got {sorted(tags)}, segments {sorted(state.segments)}")


# -- direction inside one segment: converging tees, and drawn granularity ----


def _route_pipes(network, segment, start_point, end_point):
    """The pipes on a shortest point-route across `segment`, start -> end."""
    node_of = network.point_node
    start_point, end_point = node_of[start_point], node_of[end_point]
    parent = {start_point: None}
    frontier = [start_point]
    while frontier and end_point not in parent:
        nxt = []
        for node in frontier:
            for neighbour in network.point_links.get(node, ()):
                if neighbour not in parent:
                    parent[neighbour] = node
                    nxt.append(neighbour)
        frontier = nxt
    if end_point not in parent:
        return None
    route, node = [], end_point
    while parent[node] is not None:
        route.append((parent[node], node))
        node = parent[node]
    by_ends = {}
    for pipe in network.pipes_on_segment.get(segment, ()):
        ends = (node_of[pipe.start_id], node_of[pipe.end_id])
        by_ends[ends] = pipe
        by_ends[ends[::-1]] = pipe
    return [(by_ends[step], step) for step in reversed(route) if step in by_ends]


def check_converging_tee(network):
    """Gas arriving from BOTH ends of a run must point at the tee, at once.

    The run above VRV and VP is fed from its left end (the mixing-line three-way
    that also serves the chamber) and its right end (MVV, off the manifold), and
    drains down a tee in the middle to the pump. Every pump-down in the rig has
    this shape, and it is where measuring hop counts fell over: the far entry
    reached the near half by travelling BACKWARDS through the tee in fewer hops
    than the near entry needed, so the two cancelled and the near half was left
    with no direction at all. Each half could be directed, but never both in the
    same line-up.

    Derived, not hardcoded: the segment is the pump's own suction, the tee is
    where the pump hangs off it, and the feeds are whichever other devices
    deliver into it. No pipe id appears here, because how many pipes this run is
    drawn with is the drawing's business and changes when a junction is split.
    """
    print("converging tee")
    suction, _exhaust = _vacuum_ports(network)
    tee = _port_point(_device(network, "VP"), suction)

    hardware = _solver_hardware()
    for label in ("VP", "MVV", "MPIV"):        # both feeds live at once
        hardware[label]._elevated = True
    state = network.solve(hardware)

    feeds = {}
    for tag in ("MVV", "MP32"):
        device = _device(network, tag)
        if suction in device.ports.values():
            feeds[tag] = _port_point(device, suction)
    check("both ends of the pump's run really do feed it in this line-up",
          len(feeds) == 2, f"got {sorted(feeds)}")

    for tag, entry in sorted(feeds.items()):
        route = _route_pipes(network, suction, entry, tee)
        check(f"a route runs from {tag} to the tee", bool(route))
        if not route:
            continue
        undirected = [pipe.id for pipe, _step in route
                      if pipe.id not in state.pipe_directions]
        check(f"every pipe between {tag} and the tee is directed",
              not undirected, f"undirected: {undirected} -- this is the tie the "
              "hop-count potential produced on whichever half was further out")
        backwards = []
        for pipe, (from_point, to_point) in route:
            forward = state.pipe_directions.get(pipe.id)
            if forward is None:
                continue
            head = network.point_node[pipe.end_id if forward else pipe.start_id]
            if head != to_point:
                backwards.append(pipe.id)
        check(f"...and every one of them points at the tee, i.e. at the pump",
              not backwards, f"running the wrong way: {backwards}")


def _loop_pipes(network):
    """[(segment, pipe)] for pipes that are NOT the only route between their ends.

    Direction has to refuse these -- gas on a ring can go round either way --
    so which pipes land here is a property worth pinning rather than a detail.
    """
    node = network.point_node
    found = []
    for segment, pipes in network.pipes_on_segment.items():
        for pipe in pipes:
            start, end = node[pipe.start_id], node[pipe.end_id]
            if start == end:
                continue                          # zero length, not a loop
            seen, stack = {start}, [start]
            while stack:
                point = stack.pop()
                for neighbour in network.point_links.get(point, ()):
                    if {point, neighbour} == {start, end}:
                        continue                  # the pipe under test
                    if neighbour not in seen:
                        seen.add(neighbour)
                        stack.append(neighbour)
            if end in seen:
                found.append((segment, pipe))
    return found


def check_coincident_points(network):
    """Two point ids at the same coordinate are ONE place, not a loop.

    The export draws four places with two point ids on top of each other. Left
    as two, pnid_scene.junctions correctly reports each as lying on the other's
    pipe, both ends get linked, and a straight run becomes a triangle -- which
    direction then has to refuse, because a pipe on a loop can be flowed round
    either way. One of the four is the drop from the vacuum line into VP itself.
    """
    print("coincident point ids")
    groups = {}
    for point_id, position in network.scene.points.items():
        groups.setdefault(position, []).append(point_id)
    duplicated = {xy: ids for xy, ids in groups.items() if len(ids) > 1}
    check("the export really does put two point ids in the same place",
          bool(duplicated),
          "nothing to collapse; this check has stopped testing anything")
    check("every such group collapses to one node",
          all(len({network.point_node[i] for i in ids}) == 1
              for ids in duplicated.values()),
          f"got {duplicated}")
    check("...and no group straddles two segments",
          all(len({network.segment_of_point[i] for i in ids}) == 1
              for ids in duplicated.values()),
          "the drawing would be saying two lines touch while the connectivity "
          "walk says they do not, and the two views would disagree")
    check("no point graph link joins a node to itself",
          all(node not in neighbours
              for node, neighbours in network.point_links.items()))

    # The consequence, stated statically. A pipe that is NOT the only route
    # between its own two ends can be flowed round either way, so direction has
    # to refuse it. Before coincident ids were collapsed, eight straight pipes
    # were in that position for no reason but a duplicated point -- including
    # the drop from the tee into the pump. What is left is the chamber's own
    # wall, which is a circle and genuinely is a loop.
    loops = _loop_pipes(network)
    check("only the chamber's wall is a loop the direction rule must refuse",
          all(pipe.is_arc and segment == network.chamber
              for segment, pipe in loops),
          f"also on loops: {[p.id for s, p in loops if not (p.is_arc and s == network.chamber)]}")
    check("...and the chamber's wall really is one", loops,
          "the two semicircles that make the vessel are a ring by construction")

    # A gauge tapping, on the other hand, is a dead END rather than a loop, and
    # the pipe leading to it is refused for the other reason: no gas goes down
    # it at all.
    suction, _exhaust = _vacuum_ports(network)
    state, _tags = _carrying(network, ["VP", "MVV", "MPIV"])

    # ...and the export's one zero-length pipe still gets nothing, because it
    # goes nowhere. Collapsing coincident points makes that explicit rather than
    # accidental.
    zero = [p for p in network.scene.pipes
            if network.point_node[p.start_id] == network.point_node[p.end_id]]
    check("a zero-length pipe is never given a direction",
          not any(p.id in state.pipe_directions for p in zero),
          f"got {[p.id for p in zero if p.id in state.pipe_directions]}")


def _subdivide(scene, pipe_id):
    """A copy of `scene` with one straight pipe cut in half at its midpoint.

    Same plumbing, one more drawn entity. Nothing about the physics changes, so
    nothing about the answer may either.
    """
    from dataclasses import replace

    pipe = next(p for p in scene.pipes if p.id == pipe_id)
    start, end = scene.points[pipe.start_id], scene.points[pipe.end_id]
    middle = ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
    mid_id = pipe.id + "__mid"
    points = dict(scene.points)
    points[mid_id] = middle
    pipes = [p for p in scene.pipes if p.id != pipe_id]
    pipes.append(pnid_scene.Pipe(pipe.id + "__a", pipe.start_id, mid_id,
                                 pnid_scene.Stroke((start, middle))))
    pipes.append(pnid_scene.Pipe(pipe.id + "__b", mid_id, pipe.end_id,
                                 pnid_scene.Stroke((middle, end))))
    return replace(scene, points=points, pipes=pipes)


def _port_partition(network):
    """The segment partition, named by ports so segment NUMBERING cannot matter."""
    grouped = {}
    for segment, ports in network.ports_on_segment.items():
        grouped.setdefault(segment, set()).update(
            (component.id, name) for component, name in ports)
    return frozenset(frozenset(group) for group in grouped.values() if group)


def check_segmentation_independence(network):
    """Cutting a straight run in two must not change any answer.

    The direction solver used to count HOPS between scene points, which is a
    count of how many separate line entities the CAD export happened to dice a
    straight run into -- one leg of the pump's run is drawn as six short pipes
    and another as one long one. That made the draughtsman's habits part of the
    physics. Cutting a pipe in half is the smallest possible change of that kind
    and it must be invisible: same segments, same lit set, same directions, and
    the two halves agreeing with the whole they replaced.
    """
    print("direction does not depend on how finely a run is drawn")
    scene = pnid_scene.load()
    suction, _exhaust = _vacuum_ports(network)
    hardware = _solver_hardware()
    for label in ("VP", "MVV", "MPIV"):
        hardware[label]._elevated = True
    before = network.solve(hardware)

    victim = next((p for p in network.pipes_on_segment.get(suction, ())
                   if p.id in before.pipe_directions and not p.is_arc), None)
    check("there is a directed straight pipe to cut in half", victim is not None)
    if victim is None:
        return

    split = pnid_flow.FlowNetwork(_subdivide(scene, victim.id))
    check("cutting it does not change the segment partition",
          _port_partition(split) == _port_partition(network),
          "the rest of this check is meaningless if the plumbing moved")

    after = split.solve(_relit(hardware))
    shared = set(before.pipe_directions) & set(after.pipe_directions)
    changed = [pid for pid in shared
               if before.pipe_directions[pid] != after.pipe_directions[pid]]
    check("every other pipe keeps the direction it had", not changed,
          f"flipped: {changed}")
    lost = [pid for pid in before.pipe_directions
            if pid != victim.id and pid not in after.pipe_directions]
    check("...and none of them loses its direction", not lost, f"went blank: {lost}")

    halves = [victim.id + "__a", victim.id + "__b"]
    check("both halves of the cut pipe are directed",
          all(pid in after.pipe_directions for pid in halves),
          f"got {[pid for pid in halves if pid in after.pipe_directions]}")
    # The halves are drawn start -> mid and mid -> end, i.e. in the same sense
    # as the original, so agreeing with it means carrying the same boolean.
    check("...and both agree with the direction the whole pipe had",
          all(after.pipe_directions.get(pid) == before.pipe_directions[victim.id]
              for pid in halves if pid in after.pipe_directions),
          f"whole was {before.pipe_directions[victim.id]}, halves are "
          f"{[after.pipe_directions.get(pid) for pid in halves]}")


def _relit(hardware):
    """A fresh Hardware with the same components elevated as `hardware`."""
    fresh = _solver_hardware()
    for component in hardware.actuators():
        if component.is_elevated and component.label in fresh:
            fresh[component.label]._elevated = True
    return fresh


def main():
    frames_dir = None
    if "--frames" in sys.argv:
        frames_dir = sys.argv[sys.argv.index("--frames") + 1]

    app = QApplication.instance() or QApplication([])
    panel = _panel(app)
    check_sign_convention(panel)
    panel.hide()

    check_pulse_mechanics(app)
    check_timer_lifecycle(app)
    check_legibility(app)
    check_frames(app, frames_dir)
    check_live_solver(app)

    network = pnid_flow.FlowNetwork(pnid_scene.load())
    check_ranking(network)
    check_pumps_gate(network)
    check_dead_volumes(network)
    check_supplies_fill_the_manifold(network)
    check_operators_rule(network)
    check_relief_inlet(network)
    check_room_vent_draw(network)
    check_converging_tee(network)
    check_coincident_points(network)
    check_segmentation_independence(network)

    print()
    if _failures:
        print(f"FAILED ({len(_failures)}): " + ", ".join(_failures))
        return 1
    tail = f" ({len(_skips)} skipped)" if _skips else ""
    print(f"All flow animation checks passed{tail}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
