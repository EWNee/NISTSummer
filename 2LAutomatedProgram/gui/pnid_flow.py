"""Which pipes are actually carrying flow, given what the valves are doing.

Qt-free on purpose, like gui/pnid_scene.py: this is graph work, and
tests_manual/check_schematic_panel.py exercises it without a QApplication.

THE MODEL, as specified by the operator:

  ALWAYS HIGH   the eight gas inlets, and H2O. Supplies are regulated and sit
                above everything else, so they are only ever sources.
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
                     are believed to be mirrored; the plumbing wins. This is
                     nearly moot in practice, since inlets are never sinks and
                     CV#9's far side is a dead end, so no source->sink path
                     would traverse one backwards anyway.
  SPT               A dead-ended instrument leg. It is not a terminal and
                     carries no flow -- a gauge measures, it does not vent.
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


@dataclass
class FlowState:
    """What is carrying flow right now."""

    segments: set[int] = field(default_factory=set)
    pipes: set[str] = field(default_factory=set)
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
        self.devices: list[Device] = []
        self.sources: set[int] = set()
        self.sinks: set[int] = set()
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

        for pipe in self.scene.pipes:
            if pipe.arc and pipe.arc[2] >= _CHAMBER_MIN_RADIUS:
                self.chamber = self.segment_of_point[pipe.start_id]
                break

        for component in self.scene.components:
            self._add_device(component)

        if self.chamber is None:
            logger.error("P&ID flow: no chamber found; chamber-relative flow is disabled.")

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
        # Report the chamber's role from the ORIGINAL terminals, never the
        # augmented ones. Once the fixed point has added the chamber to `lows`
        # it is trivially in `to_low`, so asking the augmented sets whether the
        # chamber is a source answers "yes" purely because we just said so.
        chamber_fed = (self.chamber is not None
                       and self.chamber in _reach(self.sources, forward))
        chamber_drains = (self.chamber is not None
                          and self.chamber in _reach(self.sinks, backward))
        return FlowState(
            segments=carrying,
            pipes={pid for pid, seg in self.segment_of_pipe.items() if seg in carrying},
            components={tag for a, b, tag in edges
                        if a in from_high and b in to_low and tag},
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
