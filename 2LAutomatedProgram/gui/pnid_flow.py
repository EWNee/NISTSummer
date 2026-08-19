"""Which pipes are actually carrying flow, given what the valves are doing.

Qt-free on purpose, like gui/pnid_scene.py: this is graph work, and
tests_manual/check_schematic_panel.py exercises it without a QApplication.

THE MODEL, as specified by the operator:

  ALWAYS HIGH   the eight gas inlets, and H2O. Supplies are regulated and sit
                above everything else, so they are only ever sources. So is the
                ATMOSPHERE behind the vacuum-relief check valve (see below).
  ALWAYS LOW    the HF scrubber (an open vent -- the chamber can always dump to
                it whenever PVV is open).
  LOW WHILE ON  the vacuum pump. A pump that is not running is not a terminal
                at all: it neither pulls nor passes, so switching VP off has to
                take the vacuum sink away with it. See PUMPS below.
  VARIABLE      the chamber, and any DEAD VOLUME (see below). Neither has a
                pressure of its own; which way it acts falls out of what it is
                currently connected to.

A pipe is highlighted when it lies on a path between two terminals of
DIFFERENT pressure, oriented high -> low. Two open supplies plumbed to each
other are correctly shown as nothing happening -- equal pressure, no flow.
That is the whole reason for modelling pressure rather than just asking "is
there an open path": an open path between two equal-pressure points is not
flow, and drawing it as flow would teach the operator to ignore the colour.

The chamber's dual role is resolved by a small fixed point rather than a
special case: if the chamber can reach a low terminal, it is allowed to act as
a source; if a high terminal can reach it, it is allowed to act as a sink.
Both can be true at once -- a supply open to the chamber while the vacuum pump
pulls on it is a real (and usually unintended) condition, and the panel should
show it rather than pick one story.

WHAT "OPEN" MEANS HERE -- TRAVEL AND ACKS

This module never asks a component `is_elevated`. That flag is the COMMANDED
latch and flips the instant the relay write returns, roughly fifteen seconds
before a motor-ball valve has finished turning. Two measured consequences:
opening lit the whole path 0.15 s after the click, and closing BLANKED it 0.22 s
into a fifteen-second close -- drawing "isolated" over a line that was still
carrying gas.

So it asks `passes_flow` / `flow_position` (hardware/components.py) instead,
which are pessimistic on both edges: a valve carries nothing until its open
travel has elapsed, and keeps carrying until its close travel has elapsed. It
also returns None for a valve whose last relay write was never acknowledged,
and an unknown position contributes NO edge -- a confident cyan path drawn
through a valve the panel is simultaneously painting solid-yellow "unconfirmed"
is the two halves of the display contradicting each other. Solenoids, three-way
valves and pumps have zero travel, so for them this is exactly the old
behaviour plus the ack rule.

DEVICE RULES

  gated valves       Motor/Solenoid 2-way: passable only while open.
  three-way valves   The COMMON port is the one perpendicular to the other
                     two, per the rig's own convention, worked out from the
                     symbol geometry rather than from the port names so a
                     redrawn valve cannot silently invert. It joins the common
                     port to whichever side the current state selects.
  hand valves        The eight BV and eight NV are set during rig setup and
                     left alone, and the software does not track them, so they
                     are treated as permanently passable. A highlighted supply
                     line therefore means "the relays are open", NOT "gas is
                     definitely moving" -- the hand valve could be shut.
  pumps              MP and VP are GATES, exactly like valves: a pump that is
                     off blocks flow through itself and one that is on passes.
                     A stopped pump is a sealed obstruction with an impeller in
                     it, not a length of pipe, and drawing gas straight through
                     one told the operator a line was open when it was not. So
                     they are asked the same `passes_flow` / `flow_position` as
                     the valves, with the same ack rule: a pump whose last write
                     went unacknowledged has `flow_position is None` and is
                     credited with nothing. Pumps have no travel time, so the
                     schedule and the commanded latch never disagree.

                     VP is also the vacuum SINK, and the two facts have to move
                     together: a stopped pump that still registered its ports as
                     low would draw the whole evacuation path cyan into a pump
                     that is not running. So the sink is registered only while
                     the pump is running -- see _active_sinks. MP additionally
                     acts as a pressure DRIVER while running (see
                     _pump_driven_pairs); driver and gate agree by construction,
                     since both ask the same question of the same component.
  check valves       Directional, portR -> portL. NOTE that this is the
                     OPPOSITE of the way the symbol's arrow points: the arrow
                     apex is at local +8 (the portR side), but the plumbing
                     requires the other direction in both places check valves
                     appear -- gas runs inlet -> BV -> portR .. portL -> NV on
                     all eight supply lines, and on CV#9 the vacuum-relief air
                     enters from the dead-ended portR side. The drawn arrows
                     are believed to be mirrored; the plumbing wins. On the
                     supply lines this is nearly moot -- inlets are never sinks
                     -- but on CV#9 the direction is load-bearing: it is what
                     lets room air in and keeps the rig's gas from going out.
  atmospheric inlet  A check valve whose UPSTREAM (portR) segment carries no
                     other component port at all is open to the room, and that
                     segment becomes a SOURCE at 1 atm. Only CV#9, beside VRV,
                     is like this: its portR leg has no pipe and no neighbour,
                     which is the drawing's way of saying "the far side is
                     air". Opening VRV then shows atmosphere flowing in to
                     break the vacuum, which is exactly what the valve is for.
                     Derived, not tagged: every check valve in the drawing is
                     tagged "CV", so there is no name to key off even if
                     hardcoding were acceptable. The eight supply check valves
                     all share their upstream segment with the hand valve
                     feeding them, so they fail the test and stay inert.
  SPT                A dead-ended instrument leg. It is not a terminal and
                     carries no flow -- a gauge measures, it does not vent --
                     which is also why it is held out of the DEAD VOLUMES rule
                     below: it is a dead end in the topology, but there is
                     nothing in it to pump out. See SENSING LEGS.

SENSING LEGS

SPT hangs off a stub that reaches the rest of the rig only through SPTV. Since
nothing is ever transported through a gauge, a strict flow model leaves that
stub dark even with SPTV wide open, and the operator cannot tell from the panel
whether the transducer is actually reading the vessel or is isolated from it.

So: a dead-ended single-port instrument whose leg holds exactly one other port,
belonging to a gated valve, is a SENSING LEG. While that valve passes, the leg
AND the segment on the valve's far side (here, the chamber itself) are
highlighted; while it is shut both fall back to whatever the flow rules say.
This is derived from the topology, not from the tags "SPT" and "SPTV".

UNCONDITIONALLY, and that word is load-bearing. An earlier version copied the
far side's highlight, which meant the gauge only lit when the chamber happened
to be on somebody else's live path -- so opening SPTV on an idle rig, the one
moment the operator is most likely to be asking "am I actually reading the
vessel?", lit nothing at all. But a gauge does not need a flow path to read: the
instant its isolation valve opens it sits at chamber pressure, and it stays
there whatever the rest of the rig is doing. The vessel-to-gauge coupling is
therefore a property of SPTV alone, and is drawn as one.

Be clear about what that highlight claims. It does NOT say gas is moving down
the leg -- it says the gauge is coupled to the vessel. It is a SENSING
connection drawn in the flow colour because the operator's real question ("is
SPT reading the vessel right now?") has the same answer either way. It is also
why sensing legs are the one part of a highlighted drawing that never gets a
flow DIRECTION: there is no transport to have a direction.

DEAD VOLUMES

A run that dead-ends at a shut valve has no source on it, so a strict
source-to-sink model leaves it dark -- and pumping the manifold down through
MVV, with the chamber shut out of it entirely, drew nothing at all. That is the
operator's most common use of the vacuum pump, and the panel said nothing was
happening. It IS happening: a dead volume open to a sink is emptying.

So a DEAD VOLUME is any segment carrying at least one DEAD END -- a port gas
cannot leave through, which covers a shut valve, a three-way routed to its
other side, a check valve facing the wrong way, a stopped pump, a cap and a
gauge tapping alike. It is derived from the edge list rather than from
categories, so all of those come out as the same thing and nothing has to be
tagged. Like the chamber, a dead volume has no pressure of its own:

  emptying   open to a SINK -> it acts as a SOURCE, and the gas runs from the
             dead end toward the sink. This is the operator's case.
  filling    open to the ATMOSPHERIC inlet -> it acts as a SINK, and air runs
             in. This is the whole point of VRV: the relief valve exists to
             admit room air into a dead volume, and with the pump stopped there
             is nothing else for that air to run to.

Both halves are guarded, and the guards are what keep this from lighting the
whole drawing:

  - a segment that is ALREADY a terminal is not a dead volume. The scrubber's
    vent has a shut PVV on it, and it is a sink, not a pocket emptying into
    itself.
  - the chamber is not a dead volume. It has its own fixed point, above.
  - a SENSING LEG is not a dead volume. A gauge tapping is a dead end in the
    topology, but nothing is ever transported down it, so pumping on it moves
    nothing; see SENSING LEGS. This is the one place the two rules would
    otherwise collide, and the sensing rule wins.
  - EQUILIBRIUM. A volume coupled to its terminal only through devices the
    software cannot move -- BV, NV, a check valve, the scrubber -- has been
    sitting at that terminal's pressure since the rig was plumbed, so nothing
    is moving in it now. Only a coupling that runs through a COMMANDED device
    (a valve, a three-way, a pump) can have changed, so only that kind counts.
    Without this, the stub between every supply's check valve and its shut
    Vn would be drawn as permanently filling.

Note which half is which. A REGULATED SUPPLY does not fill a dead volume on
this panel, because that is the "two open supplies plumbed together" case the
pressure model exists to refuse: it equalises and stops, and drawing it as flow
would teach the operator to ignore the colour. The atmospheric inlet gets the
other answer for the reason set out in KNOWN LIMITATION below -- 1 atm is not
the same kind of terminal as a bottle at regulator pressure, and it is already
kept apart from `sources` for exactly that reason.

DIRECTION

`FlowState.pipe_directions` says which WAY each flowing pipe runs, so the panel
can animate it. It is solved in two steps, because a pipe lives INSIDE a segment
and a segment is a single node to everything above.

STEP ONE, which way each DEVICE passes gas. The obvious test -- "a is downstream
of a high and b is upstream of a low" -- is the test for whether an edge is live
at all, and it is true in BOTH orientations for essentially every edge on a live
path, since everything on such a path is downstream of the high and upstream of
the low. So each device is judged with ITSELF cut out of the graph: gas runs
a -> b only if gas can reach `a` and get away from `b` without coming back
through this same device.

The terminals used for that are the honest ones. The chamber counts as a high
only when it can actually drain to a sink and as a low only when a source can
actually reach it (the solver's own `highs`/`lows` have it as both, which is how
its dual role is resolved and is useless for direction). Dead volumes ARE
included, one-sidedly and on purpose: an emptying one is a high and a filling
one is a low, never both, so they carry real directional information -- that is
what points the manifold's pulses from the shut valve at the far end toward the
pump rather than leaving the run unanimated. A running mixing pump
is left out entirely: it is modelled as a pressure difference so its loop lights
up, but which of its two ports is called the outlet is arbitrary, so a direction
read off it would be a coin flip dressed up as an answer.

STEP TWO, which way each PIPE runs, on the graph of scene points inside one
segment. Each segment collects ENTRY points (where a step-one edge, or a gas
inlet, delivers gas) and EXIT points (where one takes gas away). Every point
then gets a potential -- hops from the nearest entry MINUS hops to the nearest
exit -- which rises along any route across the segment and is flat on anything
hanging off one, and each pipe is oriented from its lower end to its higher.
The RESERVOIR segments at the ends of a path (the vessel being filled or
emptied, the pump's exhaust run, a dead volume emptying through its one open
valve) have gas stopping in or starting from them rather than passing through,
so they use the one-sided form: spread out from the entry, or converge on the
exit. That last one is what makes an evacuating manifold's pulses run from the
shut valve at the far end in toward MVV, which is the direction the operator
asked to see.

Where that leaves a tie, the pipe is OMITTED rather than guessed:

  - a stub or branch hanging off the through-route, at the same potential as
    the tee it hangs from;
  - a closed recirculating loop, where step one keeps both orientations because
    both survive the detour test -- the model knows gas is going round and
    knows it cannot tell which way round;
  - a segment step one could not orient at all, having neither an entry nor an
    exit that survived the detour test;
  - SPT's sensing leg, which is highlighted without carrying anything and is
    never even considered.

A missing pipe is not an error and the renderer simply leaves it un-animated. A
pulse confidently running the wrong way would be worse than no pulse.

KNOWN LIMITATION -- PRESSURE IS BINARY

There are only two pressures here, high and low. That is enough for supplies
versus vacuum but not for atmosphere: 1 atm really sits BETWEEN a regulated
supply and the pump. Modelled as a plain source, the vacuum-relief inlet will
therefore also draw air "flowing" toward a chamber that a supply is filling,
which physically would not happen while the chamber is above 1 atm -- the check
valve would simply stay shut. That needs VRV open during a fill, which is
already a condition worth looking at, so the false highlight errs toward the
operator's attention rather than away from it. Fixing it honestly means RANKING
pressures instead of splitting them in two, and that is deliberately not done
here.

This is also why `atmospheric_sources` is kept apart from `sources` rather than
just merged into it, and why the two are treated differently by DEAD VOLUMES: a
bottle at regulator pressure and the room are not the same kind of terminal,
and the one rule that has to tell them apart can, because the drawing already
does.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

from gui import pnid_scene

logger = logging.getLogger(__name__)

# Category -> how the device behaves for flow. Anything not listed here has no
# pass-through at all (Gas Inlet and SPT are single-port terminals/dead ends).
_ALWAYS_PASSABLE = frozenset({
    "Screw Valve",        # BV, hand-set
    "Needle Valve",       # NV, hand-set
    "HF Scrubber",        # an open vent, nothing to actuate
})
_GATED = frozenset({"Motor 2-Way Valve", "Solenoid 2-Way Valve"})
#: Pumps gate flow exactly like valves -- off blocks, on passes. See the pumps
#: entry under DEVICE RULES for why, and for how that squares with VP also
#: being the vacuum sink and MP also being a pressure driver.
_PUMPS = frozenset({"Mixing Pump", "Vacuum Pump"})
_THREE_WAY = "Solenoid 3-Way Valve"
_CHECK_VALVE = "Check Valve"

#: Every category that can put an edge in the graph. A device in none of these
#: moves no gas at all, which is what makes it a candidate instrument leg.
_MOVES_GAS = _ALWAYS_PASSABLE | _GATED | _PUMPS | {_THREE_WAY, _CHECK_VALVE}

#: Categories whose passage depends on something we COMMANDED. Everything else
#: that carries gas -- the hand valves, the check valves, the scrubber -- is
#: plumbed once and never moved again, which is the EQUILIBRIUM guard the dead
#: volume rule leans on. See DEAD VOLUMES.
_COMMANDED = _GATED | _PUMPS | {_THREE_WAY}

_SOURCE_CATEGORY = "Gas Inlet"          # always high pressure
#: Low-pressure terminals. The scrubber is unconditional; the vacuum pump is
#: low only while it is running, which _active_sinks applies.
_SINK_CATEGORIES = frozenset({"Vacuum Pump", "HF Scrubber"})
_MIXING_PUMP = "Mixing Pump"

#: Radius above which a scene arc is the chamber rather than a symbol bubble.
_CHAMBER_MIN_RADIUS = 200.0

#: Ports count as perpendicular/collinear within this angular slop (radians).
_ANGLE_TOL = 0.2


@dataclass(frozen=True)
class Device:
    """One component's flow behaviour, resolved to segment ids."""

    id: str
    tag: str
    category: str
    ports: dict[str, int]                     # port name -> segment id
    #: port name -> scene point. The segment says WHICH pipe network a port is
    #: on; direction also needs to know WHERE on it the gas arrives.
    port_points: dict[str, str] = field(default_factory=dict)
    common_port: str | None = None            # three-way: the perpendicular one
    mixing_port: str | None = None            # three-way: the mixing-line side
    alternate_port: str | None = None         # three-way: manifold / vacuum side
    flow_from: str | None = None              # check valve: upstream port
    flow_to: str | None = None                # check valve: downstream port


@dataclass(frozen=True)
class Edge:
    """One passable connection between two segments, in one orientation.

    Carries the scene POINTS as well as the segments because direction work
    needs to know where on a segment a device is attached, and a tag is not
    enough to find out afterwards -- BV, CV and NV each name eight or nine
    different symbols.
    """

    a: int
    b: int
    tag: str
    a_point: str | None = None
    b_point: str | None = None
    #: The symbol this edge came from. Not the tag: BV, CV and NV each name
    #: eight or nine separate symbols, and the direction work has to be able to
    #: take ONE device out of the graph at a time.
    device_id: str = ""


@dataclass(frozen=True)
class SensingLeg:
    """A dead-ended instrument stub that borrows its neighbour's highlight.

    See SENSING LEGS in the module docstring. `segment` holds nothing but the
    gauge and the isolating valve's near port; `far_segment` is that valve's
    other side, whose highlight the leg copies while the valve is open.
    """

    segment: int
    far_segment: int
    instrument_tag: str
    gate_tag: str


@dataclass
class FlowState:
    """What is carrying flow right now."""

    segments: set[int] = field(default_factory=set)
    pipes: set[str] = field(default_factory=set)
    #: pipe id -> True if flow runs from the pipe's start_id toward its end_id,
    #: False if it runs the other way. Only contains pipes that are flowing.
    #: A flowing pipe whose direction the topology does not determine is OMITTED
    #: rather than guessed -- see DIRECTION in the module docstring for the
    #: three cases where that happens.
    pipe_directions: dict[str, bool] = field(default_factory=dict)
    #: Device tags on a highlighted path. Mostly "carrying flow", with one
    #: documented exception: an open sensing leg contributes its gauge and its
    #: isolation valve, which are highlighted as SENSING, not as flow.
    components: set[str] = field(default_factory=set)
    #: True when a supply and a vacuum are both open to the chamber at once.
    chamber_is_source: bool = False
    chamber_is_sink: bool = False


class FlowNetwork:
    """Static plumbing topology; `solve` applies the current valve states."""

    def __init__(self, scene: pnid_scene.PnidScene):
        self.scene = scene
        self.segment_of_point: dict[str, int] = {}
        self.segment_of_pipe: dict[str, int] = {}
        #: segment -> [(component, port name)], over EVERY symbol including the
        #: gas inlets that never become Devices. Both derivations below ask
        #: "what else is on this segment?", and a supply bubble sitting on one
        #: must count as an answer.
        self.ports_on_segment: dict[int, list[tuple[pnid_scene.Component, str]]] = {}
        #: point -> neighbouring points, one level BELOW segments. The pressure
        #: model collapses a segment to a node; orienting the pipes inside one
        #: needs the shape it collapsed. See DIRECTION in the module docstring.
        self.point_links: dict[str, set[str]] = {}
        #: segment -> the pipes drawn in it, so direction only walks what it must.
        self.pipes_on_segment: dict[int, list[pnid_scene.Pipe]] = {}
        self.devices: list[Device] = []
        self.sources: set[int] = set()
        #: Every sink the DRAWING has. Static, so the topology can be checked
        #: without a hardware state; `_active_sinks` is what solving uses, and
        #: it drops a pump's ports again whenever that pump is not running.
        self.sinks: set[int] = set()
        #: segment -> the pump tags that make it a sink. Only pumps appear
        #: here: the scrubber is an open vent and is low unconditionally.
        self.pump_sinks: dict[int, set[str]] = {}
        #: The subset of `sources` that is room air rather than bottled gas.
        #: Kept apart so it can be reported and checked separately; see the
        #: KNOWN LIMITATION note in the module docstring.
        self.atmospheric_sources: set[int] = set()
        self.sensing_legs: list[SensingLeg] = []
        self.chamber: int | None = None
        self._build()

    # -- construction --------------------------------------------------------
    def _build(self):
        parent = {p: p for p in self.scene.points}

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        def union(a, b):
            parent[find(a)] = find(b)

        def link(a, b):
            self.point_links.setdefault(a, set()).add(b)
            self.point_links.setdefault(b, set()).add(a)

        for pipe in self.scene.pipes:
            union(pipe.start_id, pipe.end_id)
            link(pipe.start_id, pipe.end_id)
        # Implicit tees, including four of the chamber's six connections --
        # without these, half the rig is unreachable. See pnid_scene.junctions.
        pipe_by_id = {p.id: p for p in self.scene.pipes}
        for point_id, pipe_id in pnid_scene.junctions(self.scene):
            pipe = pipe_by_id[pipe_id]
            union(point_id, pipe.start_id)
            # For CONNECTIVITY one union would do; the point graph wants both
            # ends, because a tee lands somewhere in the middle of the run and
            # is genuinely one hop from either end of it. Attaching it to
            # start_id alone would make everything past the tee look further
            # from it than it is, and skew the potentials that orient pipes.
            link(point_id, pipe.start_id)
            link(point_id, pipe.end_id)

        roots = sorted({find(p) for p in self.scene.points})
        index = {root: i for i, root in enumerate(roots)}
        self.segment_of_point = {p: index[find(p)] for p in self.scene.points}
        self.segment_of_pipe = {p.id: self.segment_of_point[p.start_id]
                                for p in self.scene.pipes}
        for pipe in self.scene.pipes:
            self.pipes_on_segment.setdefault(self.segment_of_pipe[pipe.id], []).append(pipe)

        for component in self.scene.components:
            for name, point_id in component.port_points.items():
                segment = self.segment_of_point.get(point_id)
                if segment is not None:
                    self.ports_on_segment.setdefault(segment, []).append((component, name))

        for pipe in self.scene.pipes:
            if pipe.arc and pipe.arc[2] >= _CHAMBER_MIN_RADIUS:
                self.chamber = self.segment_of_point[pipe.start_id]
                break

        for component in self.scene.components:
            self._add_device(component)

        # Both of these read self.devices, so they run once every symbol is in.
        self._derive_atmospheric_sources()
        self._derive_sensing_legs()

        if self.chamber is None:
            logger.error("P&ID flow: no chamber found; chamber-relative flow is disabled.")

    def _other_ports_on(self, segment, component_id):
        """Everything on `segment` that does not belong to `component_id`."""
        return [(component, name)
                for component, name in self.ports_on_segment.get(segment, ())
                if component.id != component_id]

    def _derive_atmospheric_sources(self):
        """Find the check valves whose upstream side is the open room.

        A check valve is drawn with two ports; CV#9 beside VRV has NOTHING on
        its portR side -- no pipe, no other symbol. That is not a drafting
        omission, it is the vacuum-relief inlet, and what lies beyond it is the
        room at 1 atm. So that segment is registered as a source, and opening
        VRV under vacuum lights air coming in to break it.

        Derived from "is anything else attached?" rather than from a tag: all
        nine check valves in the export share the tag "CV", so there is no name
        to match on even if hardcoding were acceptable. The eight supply-line
        valves each share their upstream segment with the hand valve (BV)
        feeding them, so they are never selected -- a phantom atmospheric
        source part-way down a gas line would be a genuinely dangerous
        misreading, and check_schematic_panel.py asserts it does not happen.
        """
        for device in self.devices:
            if device.category != _CHECK_VALVE or not device.flow_from:
                continue
            upstream = device.ports[device.flow_from]
            if self._other_ports_on(upstream, device.id):
                continue          # something is plumbed to it: not open air
            self.atmospheric_sources.add(upstream)
            self.sources.add(upstream)
            logger.info("P&ID flow: check valve %s (%s) has a bare upstream leg; "
                        "treating it as an atmospheric inlet at 1 atm.",
                        device.tag, device.id)

    def _derive_sensing_legs(self):
        """Find dead-ended gauges that an open valve couples to the live rig.

        See SENSING LEGS in the module docstring. The shape being matched is:
        a device that contributes no edge at all (so it can never carry flow)
        with exactly ONE port, on a segment whose only other port belongs to a
        gated valve. That is a gauge on a stub behind an isolation valve, and
        the only one in this drawing is SPT behind SPTV -- but nothing here
        names either of them, so a second transducer added the same way would
        be picked up for free.

        The "exactly one other port" requirement is what keeps this narrow: a
        leg with a second valve or a tee on it is real plumbing, and the
        ordinary source-to-sink rules already describe it correctly.
        """
        by_id = {device.id: device for device in self.devices}
        for device in self.devices:
            if device.category in _MOVES_GAS or len(device.ports) != 1:
                continue
            leg = next(iter(device.ports.values()))
            neighbours = self._other_ports_on(leg, device.id)
            if len(neighbours) != 1:
                continue
            gate = by_id.get(neighbours[0][0].id)
            if gate is None or gate.category not in _GATED:
                continue
            far = {segment for segment in gate.ports.values() if segment != leg}
            if len(far) != 1:
                continue
            self.sensing_legs.append(SensingLeg(leg, far.pop(), device.tag, gate.tag))
            logger.info("P&ID flow: %s is a sensing leg isolated by %s.",
                        device.tag, gate.tag)

    def _add_device(self, component):
        ports = {name: self.segment_of_point[point_id]
                 for name, point_id in component.port_points.items()
                 if point_id in self.segment_of_point}
        if not ports:
            return
        points = {name: point_id for name, point_id in component.port_points.items()
                  if name in ports}

        if component.category == _SOURCE_CATEGORY:
            self.sources.update(ports.values())
            return
        if component.category in _SINK_CATEGORIES:
            self.sinks.update(ports.values())
            if component.category in _PUMPS:
                # Remembered rather than resolved now: whether this is really a
                # low terminal depends on whether the pump is running, which is
                # a per-solve question. See _active_sinks.
                for segment in ports.values():
                    self.pump_sinks.setdefault(segment, set()).add(component.tag)

        device = Device(component.id, component.tag, component.category, ports, points)
        if component.category == _THREE_WAY:
            device = self._resolve_three_way(component, ports, points)
        elif component.category == _CHECK_VALVE and {"portL", "portR"} <= set(ports):
            # portR -> portL: the plumbing's direction, not the arrow's.
            device = Device(component.id, component.tag, component.category, ports,
                            points, flow_from="portR", flow_to="portL")
        self.devices.append(device)

    def _resolve_three_way(self, component, ports, points):
        """Identify the common port geometrically and the mixing side topologically.

        Neither is read off a port NAME. The common port is whichever one sits
        perpendicular to the other two (the rig's own convention), measured
        from the placed scene coordinates so rotation is already accounted for.
        The mixing-line side is then whichever remaining port shares a segment
        with the mixing pump -- which is what makes the state names
        ("mixing_line_to_chamber" vs "manifold_to_chamber"/"vacuum_to_chamber")
        resolvable without hardcoding left and right.
        """
        angles = {name: math.atan2(y - component.y, x - component.x)
                  for name, (x, y) in component.ports.items()}

        def separation(a, b):
            return abs(abs(((angles[a] - angles[b] + math.pi) % (2 * math.pi)) - math.pi))

        common = None
        for candidate in angles:
            others = [p for p in angles if p != candidate]
            if len(others) != 2:
                continue
            collinear = abs(separation(*others) - math.pi) < _ANGLE_TOL
            perpendicular = all(abs(separation(candidate, o) - math.pi / 2) < _ANGLE_TOL
                                for o in others)
            if collinear and perpendicular:
                common = candidate
                break
        if common is None:
            logger.error("P&ID flow: %s has no perpendicular common port; "
                         "treating it as blocked.", component.tag)
            return Device(component.id, component.tag, component.category, ports, points)

        mixing_segments = {seg for d in self.devices if d.category == _MIXING_PUMP
                           for seg in d.ports.values()}
        rest = [p for p in ports if p != common]
        mixing = next((p for p in rest if ports[p] in mixing_segments), None)
        if mixing is None:
            logger.error("P&ID flow: %s has no port reaching the mixing pump; "
                         "cannot tell its states apart.", component.tag)
            return Device(component.id, component.tag, component.category, ports, points)
        alternate = next(p for p in rest if p != mixing)
        return Device(component.id, component.tag, component.category, ports, points,
                      common_port=common, mixing_port=mixing, alternate_port=alternate)

    # -- solving -------------------------------------------------------------
    def _edges(self, hardware):
        """[Edge] passable under the current states.

        Undirected devices contribute both orientations, so the reachability
        walks below can stay purely directional.

        Every valve AND PUMP here is asked `passes_flow` / `flow_position`,
        NEVER `is_elevated` -- see WHAT "OPEN" MEANS HERE in the module
        docstring. The `None` position (last write unacknowledged) is handled by
        adding no edge at all, in the gated, pump and three-way cases. For a
        three-way
        that distinction is the reason `flow_position` is tri-state rather than
        a bool: `False` there means "routed to the alternate port", which is a
        real, load-bearing connection, so an unknown position must not collapse
        into it.
        """
        edges = []

        def both_ways(device, a_name, b_name):
            a, b = device.ports[a_name], device.ports[b_name]
            a_point = device.port_points.get(a_name)
            b_point = device.port_points.get(b_name)
            edges.append(Edge(a, b, device.tag, a_point, b_point, device.id))
            edges.append(Edge(b, a, device.tag, b_point, a_point, device.id))

        for device in self.devices:
            segments = device.ports
            if device.category in _ALWAYS_PASSABLE:
                names = list(segments)
                for i, a in enumerate(names):
                    for b in names[i + 1:]:
                        both_ways(device, a, b)
            elif device.category in _GATED or device.category in _PUMPS:
                # A stopped pump is as much of an obstruction as a shut valve,
                # so it is asked the same question and answers the same way --
                # including `passes_flow` being False for the unacknowledged
                # write, whose position we simply do not know.
                component = hardware.get(device.tag)
                if component is not None and component.passes_flow and len(segments) >= 2:
                    names = list(segments)
                    both_ways(device, names[0], names[1])
            elif device.category == _THREE_WAY and device.common_port:
                component = hardware.get(device.tag)
                if component is not None:
                    selected = self._three_way_selection(device, component)
                    if selected in segments:
                        both_ways(device, device.common_port, selected)
            elif device.category == _CHECK_VALVE and device.flow_from:
                edges.append(Edge(segments[device.flow_from], segments[device.flow_to],
                                  device.tag,
                                  device.port_points.get(device.flow_from),
                                  device.port_points.get(device.flow_to),
                                  device.id))
        return edges

    @staticmethod
    def _three_way_selection(device, component):
        """Which side the valve is routing to right now, or None if unknown.

        Driven by the STATE NAME rather than by assuming elevated means one
        side: components.yaml calls the mixing-line route
        "mixing_line_to_chamber" on both valves, while the other route differs
        per valve ("manifold_to_chamber" vs "vacuum_to_chamber").

        Reads `flow_position`, not `is_elevated`: an unacknowledged write means
        we do not know which way the valve is pointing, and answering None
        keeps the caller from plumbing the rig through a guess. (The three-ways
        are solenoids with no travel time, so aside from that the two agree.)
        """
        position = component.flow_position
        if position is None:
            return None
        state = (component.elevated_state if position
                 else component.default_state) or ""
        return device.mixing_port if "mixing" in state.lower() else device.alternate_port

    def _pump_driven_pairs(self, hardware, edges):
        """(high, low) segment pairs created by a RUNNING inline pump.

        The mixing loop runs chamber -> MP -> chamber, so both of its ends are
        the same reservoir and a strict terminal-to-terminal model shows
        nothing during mixing -- even though the pump is plainly driving gas
        round it. A running pump IS a pressure difference, so it is modelled as
        one rather than special-cased: its outlet becomes high and its inlet
        low, and the loop then solves like any other source-to-sink path.

        Only inline pumps qualify. VP is already the low terminal whenever it is
        running (_active_sinks), so giving it a second role would just let it
        feed itself.

        This does NOT compete with the pump-as-gate rule in `_edges`; the two
        are the same answer used twice. Both read `flow_position` on the same
        component, so a running MP passes gas AND drives it, and a stopped MP
        does neither. There is no state in which the loop is lit by a driver the
        gas cannot get through, or open through a pump that is not pushing.

        THE GUARD: the pump only counts if its two sides can already reach each
        other WITHOUT going through the pump -- that is, the circuit is
        genuinely closed. Otherwise MP running with, say, MP31 routed to the
        manifold would light a path from its own dead-ended inlet into the
        chamber, which is a pump pushing gas it has no way to draw. Because a
        closed loop is symmetric, which side is called the outlet does not
        change which pipes light up, so no arrow is needed anywhere.
        """
        pairs = []
        for device in self.devices:
            if device.category != _MIXING_PUMP or len(device.ports) < 2:
                continue
            component = hardware.get(device.tag)
            # passes_flow, not is_elevated: an unacknowledged write leaves
            # flow_position None, and a pump we cannot confirm is running must
            # not be trusted to be driving a loop. Pumps have no travel time, so
            # the two agree in every other case. Deliberately the SAME question
            # _edges asks, so the gate and the driver cannot disagree.
            if component is None or not component.passes_flow:
                continue
            a, b = (device.ports[name] for name in list(device.ports)[:2])
            detour = {}
            for edge in edges:
                if edge.tag != device.tag:
                    detour.setdefault(edge.a, set()).add(edge.b)
            if b in _reach({a}, detour):
                pairs.append((b, a))
            else:
                logger.debug("P&ID flow: %s is running but its circuit is not "
                             "closed; not treating it as a driver.", device.tag)
        return pairs

    def _active_sinks(self, hardware):
        """The low terminals right now: `self.sinks` less any stopped pump's.

        A vacuum pump that is not running is not a low terminal. Leaving its
        ports in `sinks` would undo the pump-as-gate rule from the other side:
        the edge THROUGH VP would correctly disappear, but the segment VP sits
        on would still be low, so an evacuation path would light all the way up
        to a pump that is doing nothing. The gate and the terminal have to
        switch off together. Same `passes_flow` question as everywhere else, so
        an unacknowledged write takes the sink away too -- a vacuum we cannot
        confirm is not a vacuum we should draw the rig into.
        """
        sinks = set(self.sinks)
        for segment, tags in self.pump_sinks.items():
            if not any(self._pump_passes(hardware, tag) for tag in tags):
                sinks.discard(segment)
        return sinks

    @staticmethod
    def _pump_passes(hardware, tag):
        component = hardware.get(tag)
        return component is not None and component.passes_flow

    def _dead_ends(self, edges):
        """Segments holding at least one port gas cannot leave through.

        Read off the edge list rather than off categories, so a shut valve, a
        three-way routed to its other side, a check valve facing the wrong way,
        a stopped pump, a cap and a gauge tapping all come out as the same
        thing -- a port on this segment that no edge leads away from -- and
        nothing new has to be tagged in the drawing. See DEAD VOLUMES.
        """
        outgoing: dict[int, set[str]] = {}
        for edge in edges:
            outgoing.setdefault(edge.a, set()).add(edge.device_id)
        dead = set()
        for segment, ports in self.ports_on_segment.items():
            for component, _name in ports:
                if component.category == _SOURCE_CATEGORY:
                    continue          # a supply bubble is a terminal, not a cap
                if component.id not in outgoing.get(segment, ()):
                    dead.add(segment)
                    break
        return dead

    def _dead_volumes(self, edges, sinks):
        """(emptying, filling): dead volumes acting as a source / as a sink.

        See DEAD VOLUMES in the module docstring for the rule and for why the
        two halves are not symmetric. In short: a pocket of gas open to a sink
        is being pumped out and the operator wants to watch it happen, while a
        pocket open to a regulated supply just equalises and stops -- which is
        the same "two open supplies are not flow" case the pressure model
        exists to refuse. The atmospheric inlet is the one source that does
        fill a dead volume on this panel, because breaking a vacuum into one is
        the entire job of the relief valve it sits behind.

        Computed once, from the FIXED terminals only -- never from the
        augmented `highs`/`lows` the solver goes on to build. A dead volume
        seeded by another dead volume would run the far end of a filling pocket
        backwards ("this stub is emptying into the pocket that is filling it"),
        and once one of these is wrong there is nothing in the graph to catch
        it. One hop from a real terminal is as far as this rule reaches.
        """
        dead = self._dead_ends(edges)
        dead -= set(self.sources) | set(sinks) | {self.chamber}
        dead -= {leg.segment for leg in self.sensing_legs}   # a gauge does not vent
        if not dead:
            return set(), set()

        commanded = {device.id for device in self.devices
                     if device.category in _COMMANDED}
        forward: dict[int, set[int]] = {}
        backward: dict[int, set[int]] = {}
        # The same graph less every device the software can move. Whatever is
        # still connected through THIS has been connected since the rig was
        # plumbed, so it is at that terminal's pressure already and nothing is
        # moving in it -- the EQUILIBRIUM guard. Without it the stub between
        # each supply's check valve and its shut Vn reads as forever filling.
        settled_forward: dict[int, set[int]] = {}
        settled_backward: dict[int, set[int]] = {}
        for edge in edges:
            forward.setdefault(edge.a, set()).add(edge.b)
            backward.setdefault(edge.b, set()).add(edge.a)
            if edge.device_id not in commanded:
                settled_forward.setdefault(edge.a, set()).add(edge.b)
                settled_backward.setdefault(edge.b, set()).add(edge.a)

        emptying = (dead & _reach(sinks, backward)) - _reach(sinks, settled_backward)
        filling = ((dead & _reach(self.atmospheric_sources, forward))
                   - _reach(self.sources, settled_forward))
        return emptying, filling

    def solve(self, hardware) -> FlowState:
        edges = self._edges(hardware)
        forward: dict[int, set[int]] = {}
        backward: dict[int, set[int]] = {}
        for edge in edges:
            forward.setdefault(edge.a, set()).add(edge.b)
            backward.setdefault(edge.b, set()).add(edge.a)

        sinks = self._active_sinks(hardware)
        dead_sources, dead_sinks = self._dead_volumes(edges, sinks)
        highs = set(self.sources) | dead_sources
        lows = set(sinks) | dead_sinks
        for high, low in self._pump_driven_pairs(hardware, edges):
            highs.add(high)
            lows.add(low)
        from_high, to_low = set(), set()
        for _ in range(4):    # monotone; settles in at most two rounds
            from_high = _reach(highs, forward)
            to_low = _reach(lows, backward)
            grew = False
            # The chamber earns its role from what it is connected to.
            if self.chamber is not None:
                if self.chamber in from_high and self.chamber not in lows:
                    lows.add(self.chamber)
                    grew = True
                if self.chamber in to_low and self.chamber not in highs:
                    highs.add(self.chamber)
                    grew = True
            if not grew:
                break

        carrying = from_high & to_low
        # A sensing leg is a dead end, so it can never appear in `to_low` and
        # would never light on its own. Applied AFTER the walk, and never as an
        # edge: an edge would make the solver think gas can travel down the
        # stub, which is the one thing a gauge tapping cannot do.
        #
        # The condition is the isolation valve and NOTHING ELSE. A gauge sits
        # at vessel pressure the moment its valve opens, whether or not the
        # vessel is on anybody's flow path -- and an idle rig is exactly when
        # "is SPT actually on the chamber?" gets asked. So BOTH the stub and
        # the far side (the chamber) are highlighted here, rather than the stub
        # copying a highlight the chamber may not have. See SENSING LEGS.
        sensing = []
        for leg in self.sensing_legs:
            gate = hardware.get(leg.gate_tag)
            if gate is not None and gate.passes_flow:
                sensing.append(leg)
        highlighted = carrying | {segment for leg in sensing
                                  for segment in (leg.segment, leg.far_segment)}

        # Report the chamber's role from the ORIGINAL terminals, never the
        # augmented ones. Once the fixed point has added the chamber to `lows`
        # it is trivially in `to_low`, so asking the augmented sets whether the
        # chamber is a source answers "yes" purely because we just said so.
        chamber_fed = (self.chamber is not None
                       and self.chamber in _reach(self.sources, forward))
        # ...and from the REAL terminals, not the dead volumes either: a chamber
        # equalising into a pocket of stagnant gas is not the chamber venting,
        # and "is the vessel draining?" has to keep meaning what it says.
        chamber_drains = (self.chamber is not None
                          and self.chamber in _reach(sinks, backward))
        # The edges on a live path, in either orientation. This is what names a
        # component as "carrying flow"; it deliberately does NOT decide which
        # way, because for almost every edge on a live path it holds both ways
        # round -- see _oriented_edges.
        live = [edge for edge in edges if edge.a in from_high and edge.b in to_low]

        # Terminals for DIRECTION are the honest ones only. The solver's `highs`
        # and `lows` have had the chamber added to both (that is how its dual
        # role is resolved) and a running mixing pump added as a driver, and
        # neither carries real directional information: the chamber's role is
        # the chamber_drains/chamber_fed answers just above, and the pump's
        # outlet/inlet assignment is arbitrary by construction, so a loop must
        # come out with no direction rather than an invented one.
        #
        # Dead volumes DO belong here. Each one is a high or a low, never both
        # (that is the whole content of "emptying" versus "filling"), so unlike
        # the chamber it says something real about which way its gas is going,
        # and it is the only thing that can point an evacuating manifold's
        # pulses away from the shut valve at its far end.
        direction_highs = (set(self.sources) | dead_sources
                           | ({self.chamber} if chamber_drains else set()))
        direction_lows = (set(sinks) | dead_sinks
                          | ({self.chamber} if chamber_fed else set()))
        oriented = self._oriented_edges(edges, direction_highs, direction_lows)

        return FlowState(
            segments=highlighted,
            pipes={pid for pid, seg in self.segment_of_pipe.items()
                   if seg in highlighted},
            pipe_directions=self._pipe_directions(carrying, oriented,
                                                  direction_highs, direction_lows),
            components={edge.tag for edge in live if edge.tag}
                       | {tag for leg in sensing
                          for tag in (leg.instrument_tag, leg.gate_tag) if tag},
            chamber_is_source=chamber_drains,
            chamber_is_sink=chamber_fed,
        )

    # -- direction -----------------------------------------------------------
    def _oriented_edges(self, edges, highs, lows):
        """The subset of `edges` whose direction the topology actually decides.

        THE TRAP this avoids: "a is downstream of a high and b is upstream of a
        low" -- the test that decides whether an edge is live at all -- is true
        in BOTH orientations for essentially every edge on a live path, because
        everything on such a path is downstream of the high AND upstream of the
        low. Used as a direction test it says "both ways" everywhere, which
        cancels to nothing.

        So each edge is judged with its OWN device cut out of the graph: gas
        runs a -> b only if it can reach `a` and get away from `b` without
        passing back through this very device. That breaks the circularity --
        an edge can no longer justify its own direction.

        Edges that survive in both orientations are genuinely ambiguous (a ring
        fed and drained at two points) and both survivors are returned, which
        cancels to "no direction" one level down. Better than a coin flip.
        """
        groups: dict[str, list[Edge]] = {}
        for edge in edges:
            groups.setdefault(edge.device_id, []).append(edge)
        oriented = []
        for device_id, group in groups.items():
            forward: dict[int, set[int]] = {}
            backward: dict[int, set[int]] = {}
            for edge in edges:
                if edge.device_id == device_id:
                    continue
                forward.setdefault(edge.a, set()).add(edge.b)
                backward.setdefault(edge.b, set()).add(edge.a)
            from_high = _reach(highs, forward)
            to_low = _reach(lows, backward)
            oriented.extend(edge for edge in group
                            if edge.a in from_high and edge.b in to_low)
        return oriented

    def _pipe_directions(self, carrying, oriented, highs, lows) -> dict[str, bool]:
        """Which way each flowing pipe runs. See DIRECTION in the docstring.

        Only pipes inside `carrying` are considered, which is what keeps an
        arrow off SPT's sensing leg: that stub is highlighted without
        transporting anything, so it is not in `carrying` at all.
        """
        entries, exits = self._segment_terminals(carrying, oriented)
        directions: dict[str, bool] = {}
        for segment in carrying:
            pipes = self.pipes_on_segment.get(segment)
            if not pipes:
                continue
            potential = self._potentials(segment, entries.get(segment),
                                         exits.get(segment), highs, lows)
            if potential is None:
                continue
            for pipe in pipes:
                start = potential.get(pipe.start_id)
                end = potential.get(pipe.end_id)
                if start is None or end is None or start == end:
                    # A tie is a real answer, not a coin to flip: a branch
                    # hanging off the through-route sits at the same potential
                    # as the tee it hangs from. Omitted, so the renderer leaves
                    # the pipe highlighted but un-animated.
                    continue
                directions[pipe.id] = start < end
        return directions

    def _potentials(self, segment, ins, outs, highs, lows):
        """point -> position along the route through `segment`, or None.

        The ordinary case has gas entering somewhere and leaving somewhere
        else, and the potential is "hops from the nearest entry minus hops to
        the nearest exit" -- rising along every route across the segment, flat
        on everything hanging off one.

        The two one-sided cases are the RESERVOIRS at the ends of the network,
        which have no port for gas to continue through because they are where
        it stops. The vessel being filled takes gas in at one port and there is
        no other; the vacuum pump's exhaust run takes gas from the pump and
        there is nothing past it. Both have a perfectly good direction (away
        from the entry, or in toward the exit) and it is worth drawing: the
        stub joining GIV to the chamber wall is exactly the pipe an operator
        watches during a fill. Guarded on the segment REALLY being a terminal,
        so a dead leg that merely failed to get an exit stays undirected.
        """
        links = self.point_links
        if ins and outs:
            from_entry = _hops(ins, links)
            to_exit = _hops(outs, links)
            return {point: distance - to_exit[point]
                    for point, distance in from_entry.items() if point in to_exit}
        if ins and segment in lows:
            return _hops(ins, links)              # spreads out into the reservoir
        if outs and segment in highs:
            return {point: -distance for point, distance in _hops(outs, links).items()}
        return None

    def _segment_terminals(self, carrying, oriented):
        """(entries, exits): segment -> the points gas arrives at / leaves by.

        Device edges give both ends at once -- an oriented edge a -> b leaves
        segment a at the device's port there and arrives in b at its port
        there.

        Single-port terminals give what no edge can: a gas inlet is simply
        where gas appears on its segment, and it moves nothing through itself,
        so it never produces an edge to read that off. The <2 ports test is
        what keeps VP and the scrubber out of this -- they are sinks AND
        pass-through devices, and their oriented edge already says which of
        their two sides gas arrives on. Claiming both sides as exits would put
        an exit on top of the entry and cancel the exhaust run's direction.
        """
        entries: dict[int, set[str]] = {}
        exits: dict[int, set[str]] = {}
        for edge in oriented:
            if edge.a_point is not None:
                exits.setdefault(edge.a, set()).add(edge.a_point)
            if edge.b_point is not None:
                entries.setdefault(edge.b, set()).add(edge.b_point)
        for segment in carrying:
            for component, name in self.ports_on_segment.get(segment, ()):
                point = component.port_points.get(name)
                if point is None or len(component.port_points) >= 2:
                    continue
                if component.category == _SOURCE_CATEGORY:
                    entries.setdefault(segment, set()).add(point)
                elif component.category in _SINK_CATEGORIES:
                    exits.setdefault(segment, set()).add(point)
        return entries, exits


def _hops(starts, adjacency):
    """node -> fewest hops to the nearest of `starts`. Breadth-first."""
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


def _reach(starts, adjacency):
    """Every node reachable from `starts` along `adjacency`."""
    seen = set(starts)
    stack = list(starts)
    while stack:
        node = stack.pop()
        for nxt in adjacency.get(node, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen
