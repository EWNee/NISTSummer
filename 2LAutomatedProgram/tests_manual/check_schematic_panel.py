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
  - FLOW PATHS. The chamber's connection to GIV/LIPV/N2IV/SPTV exists only as
    an implicit junction (a feed line resting on the chamber arc without
    sharing a node), so those four are pinned by name: if the snapping in
    pnid_scene.junctions regresses, they silently detach from the vessel and
    every path through them vanishes without any error.
  - the PRESSURE model, on real operating configurations. Two open supplies
    plumbed together must NOT flow -- equal pressure is not flow, and that case
    is the whole reason for modelling pressure rather than open paths.
  - a running mixing pump drives its loop, but only when the loop is actually
    closed: a pump cannot push gas it has no way to draw.
  - the SENSING LEG rule: SPT lights with the chamber while SPTV is open and
    stays dark while it is shut, so the operator can see at a glance whether
    the transducer is really on the vessel.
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from PySide6.QtWidgets import QApplication          # noqa: E402

from gui import actuation, pnid_flow, pnid_scene     # noqa: E402
from gui.actuation import State                     # noqa: E402
from gui.schematic_control_panel import SchematicControlPanel   # noqa: E402
from hardware.registry import Hardware              # noqa: E402

# The drawing as exported on 8/18/2026. These are not magic numbers to keep in
# sync by hand -- if a re-export changes them, that is a real change to the rig
# and the operator should be told which way it moved.
_EXPECTED_POINTS = 164
_EXPECTED_PIPES = 105        # 101 straight runs + 4 arcs
_EXPECTED_COMPONENTS = 59
_EXPECTED_ACTUATORS = 23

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
    return seen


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

    _state, tags = _flowing(network, ["V2", "HFGV"])
    check("a supply dead-ended at a shut GIV does not flow", not tags,
          f"got {sorted(tags)}")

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
    # the transducer is coupled to the vessel, so the leg copies the chamber's
    # highlight -- but only while SPTV is open.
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

    # The negative that matters: an idle chamber must not light the gauge
    # merely because its isolation valve is open.
    state, tags = _flowing(network, ["SPTV"])
    check("SPTV open on a still chamber highlights nothing", not tags,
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


def main():
    app = QApplication.instance() or QApplication([])
    hardware = _hardware()
    scene = pnid_scene.load()

    check_decode(scene)
    check_actuator_cover(scene, hardware)
    check_tag_collision(scene, hardware)
    check_arc_flattening()
    check_state_machine()
    check_colors_pair_ink()
    check_panel(hardware)
    check_flashing(app)

    network = pnid_flow.FlowNetwork(scene)
    check_flow_topology(network)
    check_flow_scenarios(network)
    check_flow_mixing_loop(network)

    print()
    if _failures:
        print(f"FAILED ({len(_failures)}): " + ", ".join(_failures))
        return 1
    print("All schematic panel checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
