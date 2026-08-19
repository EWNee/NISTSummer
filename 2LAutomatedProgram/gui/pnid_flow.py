"""Which pipes are actually carrying flow, given what the valves are doing.

Qt-free on purpose, like gui/pnid_scene.py: this is graph work, and
tests_manual/check_schematic_panel.py exercises it without a QApplication.

THE MODEL, as specified by the operator:

  ALWAYS HIGH   the eight gas inlets, and H2O. Supplies are regulated and sit
                above everything else, so they are only ever sources. So is the
                ATMOSPHERE behind the vacuum-relief check valve (see below).
  ALWAYS LOW    the vacuum pump, and the HF scrubber (an open vent -- the
                chamber can always dump to it whenever PVV is open).
  VARIABLE      the chamber. It is low while being filled from a supply and
                high while being evacuated, so it is neither a fixed source
                nor a fixed sink; which one it acts as falls out of what it is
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
  pumps              MP and VP pass flow regardless of on/off; running a pump
                     drives flow but a stopped one does not seal its line.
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
                     but see SENSING LEGS.

SENSING LEGS

SPT hangs off a stub that reaches the rest of the rig only through SPTV. Since
nothing is ever transported through a gauge, a strict flow model leaves that
stub dark even with SPTV wide open, and the operator cannot tell from the panel
whether the transducer is actually reading the vessel or is isolated from it.

So: a dead-ended single-port instrument whose leg holds exactly one other port,
belonging to a gated valve, is a SENSING LEG. While that valve is open the leg
adopts the highlight of whatever is on the valve's far side (here, the chamber);
while it is shut the leg stays dark. This is derived from the topology, not from
the tags "SPT" and "SPTV".

Be clear about what that highlight claims. It does NOT say gas is moving down
the leg -- it says the gauge is coupled to a pipe that is on a live path. It is
a sensing connection drawn in the flow colour because the operator's real
question ("is SPT reading the vessel right now?") has the same answer either
way.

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
    "Mixing Pump",        # passes whether or not it is running
    "Vacuum Pump",
    "HF Scrubber",
})
_GATED = frozenset({"Motor 2-Way Valve", "Solenoid 2-Way Valve"})
_THREE_WAY = "Solenoid 3-Way Valve"
_CHECK_VALVE = "Check Valve"

#: Every category that can put an edge in the graph. A device in none of these
#: moves no gas at all, which is what makes it a candidate instrument leg.
_MOVES_GAS = _ALWAYS_PASSABLE | _GATED | {_THREE_WAY, _CHECK_VALVE}

_SOURCE_CATEGORY = "Gas Inlet"          # always high pressure
_SINK_CATEGORIES = frozenset({"Vacuum Pump", "HF Scrubber"})   # always low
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
    common_port: str | None = None            # three-way: the perpendicular one
    mixing_port: str | None = None            # three-way: the mixing-line side
    alternate_port: str | None = None         # three-way: manifold / vacuum side
    flow_from: str | None = None              # check valve: upstream port
    flow_to: str | None = None                # check valve: downstream port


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
        self.devices: list[Device] = []
        self.sources: set[int] = set()
        self.sinks: set[int] = set()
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

        for pipe in self.scene.pipes:
            union(pipe.start_id, pipe.end_id)
        # Implicit tees, including four of the chamber's six connections --
        # without these, half the rig is unreachable. See pnid_scene.junctions.
        pipe_by_id = {p.id: p for p in self.scene.pipes}
        for point_id, pipe_id in pnid_scene.junctions(self.scene):
            union(point_id, pipe_by_id[pipe_id].start_id)

        roots = sorted({find(p) for p in self.scene.points})
        index = {root: i for i, root in enumerate(roots)}
        self.segment_of_point = {p: index[find(p)] for p in self.scene.points}
        self.segment_of_pipe = {p.id: self.segment_of_point[p.start_id]
                                for p in self.scene.pipes}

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

        if component.category == _SOURCE_CATEGORY:
            self.sources.update(ports.values())
            return
        if component.category in _SINK_CATEGORIES:
            self.sinks.update(ports.values())

        device = Device(component.id, component.tag, component.category, ports)
        if component.category == _THREE_WAY:
            device = self._resolve_three_way(component, ports)
        elif component.category == _CHECK_VALVE and {"portL", "portR"} <= set(ports):
            # portR -> portL: the plumbing's direction, not the arrow's.
            device = Device(component.id, component.tag, component.category, ports,
                            flow_from="portR", flow_to="portL")
        self.devices.append(device)

    def _resolve_three_way(self, component, ports):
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
            return Device(component.id, component.tag, component.category, ports)

        mixing_segments = {seg for d in self.devices if d.category == _MIXING_PUMP
                           for seg in d.ports.values()}
        rest = [p for p in ports if p != common]
        mixing = next((p for p in rest if ports[p] in mixing_segments), None)
        if mixing is None:
            logger.error("P&ID flow: %s has no port reaching the mixing pump; "
                         "cannot tell its states apart.", component.tag)
            return Device(component.id, component.tag, component.category, ports)
        alternate = next(p for p in rest if p != mixing)
        return Device(component.id, component.tag, component.category, ports,
                      common_port=common, mixing_port=mixing, alternate_port=alternate)

    # -- solving -------------------------------------------------------------
    def _edges(self, hardware):
        """[(from_segment, to_segment, tag)] passable under the current states.

        Undirected devices contribute both orientations, so the reachability
        walks below can stay purely directional.
        """
        edges = []

        def both_ways(a, b, tag):
            edges.append((a, b, tag))
            edges.append((b, a, tag))

        for device in self.devices:
            segments = device.ports
            if device.category in _ALWAYS_PASSABLE:
                names = list(segments)
                for i, a in enumerate(names):
                    for b in names[i + 1:]:
                        both_ways(segments[a], segments[b], device.tag)
            elif device.category in _GATED:
                component = hardware.get(device.tag)
                if component is not None and component.is_elevated and len(segments) >= 2:
                    names = list(segments)
                    both_ways(segments[names[0]], segments[names[1]], device.tag)
            elif device.category == _THREE_WAY and device.common_port:
                component = hardware.get(device.tag)
                if component is not None:
                    selected = self._three_way_selection(device, component)
                    if selected in segments:
                        both_ways(segments[device.common_port], segments[selected],
                                  device.tag)
            elif device.category == _CHECK_VALVE and device.flow_from:
                edges.append((segments[device.flow_from], segments[device.flow_to],
                              device.tag))
        return edges

    @staticmethod
    def _three_way_selection(device, component):
        """Which side the valve is routing to right now.

        Driven by the STATE NAME rather than by assuming elevated means one
        side: components.yaml calls the mixing-line route
        "mixing_line_to_chamber" on both valves, while the other route differs
        per valve ("manifold_to_chamber" vs "vacuum_to_chamber").
        """
        state = (component.elevated_state if component.is_elevated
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

        Only inline pumps qualify. VP already IS a low terminal by category, so
        giving it a second role would just let it feed itself.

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
            if component is None or not component.is_elevated:
                continue
            a, b = (device.ports[name] for name in list(device.ports)[:2])
            detour = {}
            for start, end, tag in edges:
                if tag != device.tag:
                    detour.setdefault(start, set()).add(end)
            if b in _reach({a}, detour):
                pairs.append((b, a))
            else:
                logger.debug("P&ID flow: %s is running but its circuit is not "
                             "closed; not treating it as a driver.", device.tag)
        return pairs

    def solve(self, hardware) -> FlowState:
        edges = self._edges(hardware)
        forward: dict[int, set[int]] = {}
        backward: dict[int, set[int]] = {}
        for a, b, _tag in edges:
            forward.setdefault(a, set()).add(b)
            backward.setdefault(b, set()).add(a)

        highs, lows = set(self.sources), set(self.sinks)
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
        # would never light on its own. Applied AFTER the walk, as a copy of
        # the far side's result rather than as an edge: an edge would make the
        # solver think gas can travel down the stub, which is the one thing a
        # gauge tapping cannot do. See SENSING LEGS in the module docstring.
        sensing = []
        for leg in self.sensing_legs:
            gate = hardware.get(leg.gate_tag)
            if gate is not None and gate.is_elevated and leg.far_segment in carrying:
                sensing.append(leg)
        highlighted = carrying | {leg.segment for leg in sensing}

        # Report the chamber's role from the ORIGINAL terminals, never the
        # augmented ones. Once the fixed point has added the chamber to `lows`
        # it is trivially in `to_low`, so asking the augmented sets whether the
        # chamber is a source answers "yes" purely because we just said so.
        chamber_fed = (self.chamber is not None
                       and self.chamber in _reach(self.sources, forward))
        chamber_drains = (self.chamber is not None
                          and self.chamber in _reach(self.sinks, backward))
        return FlowState(
            segments=highlighted,
            pipes={pid for pid, seg in self.segment_of_pipe.items()
                   if seg in highlighted},
            components={tag for a, b, tag in edges
                        if a in from_high and b in to_low and tag}
                       | {tag for leg in sensing
                          for tag in (leg.instrument_tag, leg.gate_tag) if tag},
            chamber_is_source=chamber_drains,
            chamber_is_sink=chamber_fed,
        )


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
