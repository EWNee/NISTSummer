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

The last two sections are the exception, and they run against the REAL exported
drawing rather than a synthetic graph, because both are claims about the
plumbing that a made-up topology would happily let through:

  - PUMPS ARE GATES. MP and VP used to pass flow whether or not they were
    running, so the panel drew gas straight through a stopped pump and drew a
    whole evacuation path into a vacuum pump that was switched off. They are
    valves with flow logic now: off blocks, on passes, and an unacknowledged
    write is credited with nothing, exactly as for a motor valve. VP is also
    the vacuum SINK, and the two have to switch together -- gating only the
    edge would leave the sink sitting on the pump's own port and light the
    path anyway, so that half is checked separately.
  - DEAD VOLUMES. A run that dead-ends at a shut valve has no source on it, so
    the strict source-to-sink model left the manifold dark through the entire
    pump-down -- the commonest thing the vacuum pump is used for. A dead volume
    open to a sink is emptying, and is drawn, with the pulses running from the
    shut valve at the far end toward the pump. The boundaries are checked as
    carefully as the rule: no sink means nothing moves and nothing lights; a
    line past a shut valve stays dark while a stub inside the pumped volume
    lights; a supply pushing into a shut manifold is still not flow; and SPT's
    sensing leg is a dead end the rule must keep its hands off, since a gauge
    never empties into anything.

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
    # ever about the gate: the stub past a shut MPIV can empty toward PVV if
    # and only if the pump itself passes gas. The mixing loop below is the
    # driver rule, which is a different mechanism and is checked separately so
    # one cannot quietly cover for the other.
    route = ["PVV", "GIV", "MP31", "MP32"]
    _state, tags = _carrying(network, route)
    check("a stopped MP blocks the route through it",
          not ({"MP", "MP32"} & tags), f"got {sorted(tags)}")
    _state, tags = _carrying(network, route + ["MP"])
    check("a running MP passes it", {"MP", "MP32"} <= tags, f"got {sorted(tags)}")

    _state, tags = _carrying(network, ["MP", "MPIV", "GIV", "MP31", "MP32"])
    check("a running MP still DRIVES its mixing loop",
          {"MP", "MP31", "MP32", "MPIV", "GIV"} <= tags, f"got {sorted(tags)}")
    _state, tags = _carrying(network, ["MPIV", "GIV", "MP31", "MP32"])
    check("a stopped MP neither drives nor passes", not tags, f"got {sorted(tags)}")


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
    hops = pnid_flow._hops({mvv.port_points[exit_name]}, network.point_links)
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
    check_pumps_gate(network)
    check_dead_volumes(network)

    print()
    if _failures:
        print(f"FAILED ({len(_failures)}): " + ", ".join(_failures))
        return 1
    tail = f" ({len(_skips)} skipped)" if _skips else ""
    print(f"All flow animation checks passed{tail}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
