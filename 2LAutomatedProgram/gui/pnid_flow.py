"""Which pipes are actually carrying flow, given what the valves are doing.

Qt-free on purpose, like gui/pnid_scene.py: this is graph work, and
tests_manual/check_schematic_panel.py exercises it without a QApplication.

PRESSURE IS RANKED, NOT SPLIT IN TWO

This module used to sort every terminal into "high" or "low" and light any path
from one to the other. That is enough for a bottle versus a vacuum and wrong
about everything in between, because 1 atm really does sit BETWEEN a regulated
supply and a running pump. The operator's rule -- "when VP is on, everything
that can SEE it should be flowing toward it, because it is the lowest pressure
region" -- cannot even be stated in two classes: a pump and an open vent were
both merely "low", so a region that could see both had no reason to prefer the
pump, and the panel drew the chamber venting out of the scrubber while the
pump was pulling on it.

So terminals carry a RANK, and gas runs from higher rank to lower:

  RANK_SUPPLY       the eight gas inlets and H2O. Regulated bottles sit above
                    everything else in the rig, so they are only ever sources.
  RANK_ATMOSPHERE   the ROOM, wherever the drawing opens into it: the bare leg
                    behind the vacuum-relief check valve, the HF scrubber's
                    vent, and the vacuum pump's exhaust. All three are the same
                    terminal -- the air in the lab -- and they are found the
                    same way (see ROOM VENTS).
  RANK_VACUUM       a RUNNING vacuum pump's suction. The LOWEST rank there is,
                    which is the operator's rule stated directly. A pump that
                    is not running is not a terminal at all: it neither pulls
                    nor passes, so switching VP off has to take the vacuum away
                    with it. See PUMPS.

Every segment then gets two numbers:

  hi(s)   the HIGHEST rank that can push gas to s
  lo(s)   the LOWEST rank s can push gas to

and s is carrying flow exactly when hi(s) > lo(s). Two open supplies plumbed to
each other are still correctly shown as nothing happening -- equal rank, no
flow -- which is the whole reason for modelling pressure rather than asking "is
there an open path". An open path between two equal pressures is not flow, and
drawing it as flow would teach the operator to ignore the colour.

The operator's rule falls out of the arithmetic and is not special-cased
anywhere: a region that can see a running pump has lo(s) = RANK_VACUUM, which
is below every other terminal in the drawing, so whatever else that region can
also see -- a bottle, the scrubber, room air through the relief valve -- ends
up pointing at the pump.

ABSORPTION: A SINK IS WHERE GAS STOPS

Reachability alone would let a source push its rank straight THROUGH a running
pump's suction and out the other side, so opening VRV while the pump ran made
1 atm "reach" the chamber past the very pump that was swallowing it, and the
chamber's own drain lost its direction to a tie. Gas does not do that: the pump
takes it. So a walk carrying rank r stops at any segment holding a REAL sink
below r, and symmetrically a backward walk carrying rank r stops at any segment
holding a REAL source above r. Pressure falls monotonically along a flow path,
and this is that fact.

"Real" is load-bearing: only terminals with a pressure of their own (a bottle,
the room, a running pump) absorb. The derived ranks below are bookkeeping for
regions that have no pressure of their own, and if they absorbed, a chamber
being filled AND pumped would cut its own path in half.

REGIONS WITH NO PRESSURE OF THEIR OWN

The chamber and every DEAD VOLUME (see below) have no rank. They get one from
what they are connected to, by the same two lines in both cases:

  as a SOURCE   lo(s) + 1, just above the lowest thing it can drain into.
  as a SINK     hi(s) - 1, just below the highest thing that can feed it.

taken from the REAL terminals only, never from another derived rank -- one hop
from a real terminal is as far as this reaches, so a filling pocket can never
seed a second pocket "emptying into the one that is filling it".

Both can hold at once. A supply open to the chamber while the vacuum pump pulls
on it is a real (and usually unintended) condition, and the panel shows it
rather than picking one story. Note what "lo(s) + 1" buys: a chamber that can
reach a running pump becomes a source at just above RANK_VACUUM, so it cannot
push gas out of the scrubber -- and the scrubber, at 1 atm, pushes room air in
toward the pump instead. That is the operator's rule again, arrived at without
naming the pump.

The chamber and a dead volume are filled the same way: by ANY real source that
can reach them, a regulated supply included. That used to be one of the few
differences between them -- a supply filled the chamber but not a dead volume,
on the reasoning that the dead volume "equalises and stops" -- but a manifold
with V1-V8 open and nothing further open is not equalising with anything, it
is being fed by the highest pressure in the rig with nowhere else to go, and
refusing to show that left every supply valve looking closed while it was
plainly delivering gas. See DEAD VOLUMES for the guard that keeps this from
also lighting a supply's own upstream plumbing.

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

                     A pump that vents to the room (VP does; see ROOM VENTS) is
                     also DIRECTIONAL, suction -> exhaust. Under a ranked model
                     that is not optional: leaving it bidirectional let the
                     exhaust's 1 atm flow backwards INTO the suction the pump
                     was holding at RANK_VACUUM, i.e. the drawing claimed gas
                     ran up the pump's own throat.

                     VP is also the vacuum SINK, and the two facts have to move
                     together: a stopped pump that still registered its suction
                     as RANK_VACUUM would draw the whole evacuation path cyan
                     into a pump that is not running. So the sink is registered
                     only while the pump is running -- see _real_sinks.

                     A running pump DOES WORK, and that is the one place the
                     rank arithmetic cannot describe: it moves gas from its
                     suction up to its discharge, against the gradient. Both
                     pumps get an explicit rule for that and no other.
                     _pump_driven_pairs gives MP a rank difference across
                     itself so its recirculating loop lights at all;
                     _driven_discharge lights VP's exhaust run whenever VP is
                     running and its suction side is carrying. Gate and driver
                     agree by construction: both ask `passes_flow` of the same
                     component, so there is no state in which a loop is lit by a
                     driver the gas cannot get through, or open through a pump
                     that is not pushing.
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
  SPT                A dead-ended instrument leg. It is not a terminal and
                     carries no flow -- a gauge measures, it does not vent --
                     which is also why it is held out of the DEAD VOLUMES rule
                     below: it is a dead end in the topology, but there is
                     nothing in it to pump out. See SENSING LEGS.

ROOM VENTS, AND WHEN AIR COMES BACK IN

Three places in this drawing open into the lab, and all three are found the
same way: a port sitting ALONE on its segment -- no pipe to anywhere, no other
symbol -- belonging to a device that opens to the room by its nature. That is
the bare leg behind check valve CV#9 (the vacuum-relief inlet), the HF
scrubber's far side, and the vacuum pump's exhaust. Derived, not tagged: all
nine check valves in the export share the tag "CV", so there is no name to key
off even if hardcoding were acceptable, and the eight supply check valves all
share their upstream segment with the hand valve feeding them, so they fail the
test and stay inert. Restricting it to check valves, scrubbers and pumps is
what stops a capped stub off some future valve from being read as a hole in the
rig.

All three are SINKS at RANK_ATMOSPHERE unconditionally: gas above 1 atm leaves
the rig through them. Air coming back IN is the interesting half, and it is not
unconditional, because room air only moves if something is pulling it:

  a plain vent (the scrubber, the exhaust) is a source only while the region
  behind it can reach something BELOW 1 atm -- i.e. a running pump. Pulling on
  the chamber with PVV open really does drag room air in through the scrubber,
  and the operator should see that rather than a phantom vent flow.

  the RELIEF INLET is a check valve, and a check valve cracks on a pressure
  difference. So it opens on the same condition, PLUS one more: a region
  sealed off from every real terminal is presumed EVACUATED, because that is
  the only reason anyone opens a relief valve. That second clause is what
  makes VRV work with the pump already stopped, which is how it is actually
  used.

The second clause is deliberately narrow, and narrowing it is what retired this
module's old KNOWN LIMITATION. Modelled as a plain always-on 1 atm source, the
relief inlet drew air "flowing" toward a chamber a supply was busy filling --
physically impossible, since the check valve would simply stay shut against it.
Now the region downstream of the inlet is asked what is holding it: a bottle
holds it above 1 atm and the valve stays shut; a running pump holds it below
and the valve opens; the scrubber holds it AT 1 atm and it stays shut; nothing
at all holds it and it is presumed to have been pumped out.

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

A run that dead-ends at a shut valve has no terminal on it, so a strict
terminal-to-terminal model leaves it dark -- and pumping the manifold down
through MVV, with the chamber shut out of it entirely, drew nothing at all.
That is the operator's most common use of the vacuum pump, and the panel said
nothing was happening. It IS happening: a dead volume open to a vacuum is
emptying.

So a DEAD VOLUME is any segment carrying at least one DEAD END -- a port gas
cannot leave through, which covers a shut valve, a three-way routed to its
other side, a check valve facing the wrong way, a stopped pump, a cap and a
gauge tapping alike. It is derived from the edge list rather than from
categories, so all of those come out as the same thing and nothing has to be
tagged.

Like the chamber, a dead volume has no pressure of its own and takes the two
derived ranks above:

  emptying   it can reach a real sink -> SOURCE at lo(s) + 1, and the gas runs
             from the dead end toward that sink. This is the operator's case.
  filling    ANY real source can reach it -> SINK at hi(s) - 1, and gas runs
             in from wherever that source is. A regulated bottle counts the
             same as the relief inlet: V1-V8 are the highest pressure in the
             rig, so a manifold with one open and nothing further open is
             manifestly gaining gas, the same way an evacuated run is
             manifestly losing it to the pump.

Emptying wins if somehow both apply: a running pump is the lowest thing in the
rig, and everything that can see it flows toward it.

The two guards that keep this from lighting the whole drawing:

  - the chamber is not a dead volume, and neither is a real terminal or a
    SENSING LEG. A gauge tapping is a dead end in the topology, but nothing is
    ever transported down it, so pumping on it moves nothing; see SENSING LEGS.
    This is the one place two rules would otherwise collide, and the sensing
    rule wins.
  - EQUILIBRIUM. A volume coupled to its terminal only through devices the
    software cannot move -- BV, NV, a check valve, the scrubber -- has been
    sitting at that terminal's pressure since the rig was plumbed, so nothing
    is moving in it now. Only a coupling that runs through a COMMANDED device
    (a valve, a three-way, a pump) can have changed, so only that kind counts.
    Without this, the stub between every supply's check valve and its shut Vn
    would be drawn as permanently filling, the shut PVV's scrubber stub would
    be drawn as permanently emptying, and the inch of pipe between CV#9 and a
    shut VRV would be drawn as permanently admitting air.

A REGULATED SUPPLY fills a dead volume the same way the relief inlet does --
both are just members of `sources` by the time this rule runs (see
_real_sources). What the ranking still refuses is TWO sources reaching the
SAME pocket and disagreeing about it, which is a different shape of problem
and is handled where it actually lives, at the check valve: the relief inlet
now has to argue its way open (see ROOM VENTS) rather than being believed on
sight, so it cannot force air backward into a bottle's own run. A single
supply filling its own dead-ended downstream, with nothing else reaching that
pocket, was never that case -- gas comes from exactly one place, and refusing
to show it left V1-V8 looking closed while they were plainly delivering gas
to the manifold.

The EQUILIBRIUM guard is what keeps this from lighting a supply's own
upstream plumbing: everything between the bottle and its OWN commanded valve
has been at bottle pressure since the rig was plumbed and is excluded on that
basis, whether or not some other valve happens to tap the same stretch
further upstream (V6's own hand-valve run and N2IV's feed off it are the same
segment for exactly this reason, and neither lights merely because V6 is
open -- only the manifold on the far side of V6's own solenoid does).

DIRECTION

`FlowState.pipe_directions` says which WAY each flowing pipe runs, so the panel
can animate it. It is solved in two steps, because a pipe lives INSIDE a segment
and a segment is a single node to everything above. Nothing here counts pipes or
knows how many a segment is drawn with; a re-export that splits one run into
three gets three answers from the same arithmetic.

STEP ONE, which way each DEVICE passes gas. The obvious test -- "hi(a) > lo(b)"
-- is the test for whether an edge is live at all, and it is true in BOTH
orientations for essentially every edge on a live path, since everything on such
a path is downstream of the high and upstream of the low. So each device is
judged with ITSELF cut out of the graph: gas runs a -> b only if gas can reach
`a` at a rank above what `b` can get away to, without coming back through this
same device.

The ranks used for that are the solve's own, INCLUDING the pump drivers. A
driven pump is modelled as a pressure difference so its loop lights up, and
that difference points: _orient_inline_pumps reads an inline pump's
suction -> discharge off the symbol's own port order, so the arrow round a
mixing loop is the pump's nameplate rather than a coin flip. VP's discharge is
the exception
and does not go through this test at all: a running pump's direction is a fact
about the pump, not something to be inferred from the pressures it is working
against, so _driven_discharge orients that one edge itself.

Everything else -- the chamber's two roles, every dead volume's one role -- is
already conditional on the honest question ("can it actually drain?", "can
anything actually feed it?"), so no second, separate set of terminals has to be
built for direction any more.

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
  - a genuinely two-sided question, such as a chamber that a bottle is filling
    while the scrubber vent is open and the pump is pulling: gas may be leaving
    through the scrubber or air may be coming in through it, and which one
    depends on a pressure this model does not have;
  - a segment step one could not orient at all, having neither an entry nor an
    exit that survived the detour test;
  - SPT's sensing leg, which is highlighted without carrying anything and is
    never even considered.

A missing pipe is not an error and the renderer simply leaves it un-animated. A
pulse confidently running the wrong way would be worse than no pulse.

COINCIDENT POINTS

Step two runs on a graph of scene points, and four places in this export are
drawn with TWO point ids at exactly the same coordinate. Taken at face value
that turns a straight run into a triangle -- the junction snapper reports each
of the pair as lying on the other's pipe, quite correctly -- and a pipe on a
triangle is a pipe on a loop, which step two must refuse. One of the four is the
drop from the vacuum line into VP, i.e. the single pipe an operator watches
hardest. So points that share a coordinate are collapsed to one NODE for the
purposes of that graph, and `point_node` records the mapping. It is applied to
the point graph ONLY, never to the segment partition, which stays settled by
shared point ids and pnid_scene.junctions; see _derive_point_nodes for why that
line matters and what is logged if a re-export ever crosses it.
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
#: being the vacuum sink and both pumps also being drivers.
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

_SOURCE_CATEGORY = "Gas Inlet"          # always RANK_SUPPLY
_MIXING_PUMP = "Mixing Pump"
_VACUUM_PUMP = "Vacuum Pump"
#: Devices that open into the LAB where they have a port to themselves. A
#: scrubber is a vent stack, a vacuum pump exhausts to the room, and a check
#: valve with a bare leg is drawing on the room. Nothing else in the drawing is
#: allowed to be a hole in the rig -- see ROOM VENTS.
_ROOM_VENT_CATEGORIES = frozenset({"HF Scrubber", _VACUUM_PUMP})

#: The pressure ranking. Gas runs from a higher rank to a lower one; equal
#: ranks are equilibrium, not flow. Spaced out so the +-1 derived ranks below
#: can never collide with a real terminal. See the module docstring.
RANK_SUPPLY = 100          # a regulated bottle
RANK_ATMOSPHERE = 50       # the room: relief inlet, scrubber vent, VP exhaust
RANK_VACUUM = 0            # a RUNNING vacuum pump's suction -- the lowest there is
#: How far inside its neighbours a region with no pressure of its own sits.
_STEP = 1

_ABOVE_ALL = RANK_SUPPLY + 1000     # stands in for "no source reaches here"
_BELOW_ALL = RANK_VACUUM - 1000     # stands in for "reaches no sink"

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
    #: Upstream/downstream for a device that only passes one way: a check valve
    #: always, and a pump that vents to the room (suction -> exhaust).
    flow_from: str | None = None
    flow_to: str | None = None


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
    #: cases where that happens.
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
        #: gas inlets that never become Devices. Several derivations below ask
        #: "what else is on this segment?", and a supply bubble sitting on one
        #: must count as an answer.
        self.ports_on_segment: dict[int, list[tuple[pnid_scene.Component, str]]] = {}
        #: point id -> the NODE it belongs to, which is the first point id at
        #: its coordinate. Four places in this export are drawn with two point
        #: ids on top of each other; see COINCIDENT POINTS.
        self.point_node: dict[str, str] = {}
        #: node -> neighbouring nodes, one level BELOW segments. The ranking
        #: collapses a segment to a single node; orienting the pipes inside one
        #: needs the shape it collapsed. See DIRECTION in the module docstring.
        self.point_links: dict[str, set[str]] = {}
        #: segment -> the pipes drawn in it, so direction only walks what it must.
        self.pipes_on_segment: dict[int, list[pnid_scene.Pipe]] = {}
        #: segment -> the scene points in it. The reservoir case in
        #: _segment_ends needs "everywhere else in this segment".
        self.points_on_segment: dict[int, set[str]] = {}
        self.devices: list[Device] = []
        #: The nine regulated supplies, at RANK_SUPPLY whenever they are open.
        self.supply_sources: set[int] = set()
        #: Segments open to the LAB, at RANK_ATMOSPHERE: segment -> the tag of
        #: the device venting there. See ROOM VENTS.
        self.room_vents: dict[int, str] = {}
        #: Vacuum-relief inlets: the bare upstream segment -> the segment the
        #: check valve discharges into. Also at RANK_ATMOSPHERE, but only while
        #: the inlet argues its way open; see ROOM VENTS.
        self.relief_inlets: dict[int, int] = {}
        #: segment -> the pump tags whose SUCTION it is. Only pumps appear
        #: here, and only while running -- see _real_sinks.
        self.pump_sinks: dict[int, set[str]] = {}
        #: pump tag -> (suction segment, exhaust segment) for a pump that vents
        #: to the room. That pump is directional, and is a driver.
        self.pump_discharge: dict[str, tuple[int, int]] = {}
        #: Every source the DRAWING has, regulated and atmospheric alike. Static,
        #: so the topology can be checked without a hardware state.
        self.sources: set[int] = set()
        #: The subset of `sources` that is room air rather than bottled gas, and
        #: specifically the RELIEF inlets. Kept apart because a bottle at
        #: regulator pressure and the room are not the same terminal, and
        #: because the relief inlet is the only source that may fill a dead
        #: volume. Plain room vents are in `room_vents`, not here.
        self.atmospheric_sources: set[int] = set()
        #: Every sink the DRAWING has: room vents plus every pump suction.
        #: Static; `_real_sinks` is what solving uses, and it drops a stopped
        #: pump's suction again.
        self.sinks: set[int] = set()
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

        self._derive_point_nodes()

        def link(a, b):
            a, b = self.point_node[a], self.point_node[b]
            if a == b:
                return                  # a zero-length pipe joins a point to itself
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
        for point, segment in self.segment_of_point.items():
            self.points_on_segment.setdefault(segment, set()).add(self.point_node[point])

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

        # All three read self.devices, so they run once every symbol is in.
        self._derive_room_vents()
        self._orient_inline_pumps()
        self._derive_relief_inlets()
        self._derive_sensing_legs()

        self.sources = set(self.supply_sources) | set(self.atmospheric_sources)
        self.sinks = set(self.room_vents) | set(self.pump_sinks)
        self._warn_split_coincidences()

        if self.chamber is None:
            logger.error("P&ID flow: no chamber found; chamber-relative flow is disabled.")

    def _derive_point_nodes(self):
        """Collapse point ids that sit on top of each other into ONE node.

        COINCIDENT POINTS. Four places in this export are drawn with two point
        ids at exactly the same coordinate -- the tee where the vacuum line
        drops to VP is (1840, 640) twice, once as the end of the run coming down
        and once as the start of the run going on. That is a drafting artefact,
        not plumbing: it is one place.

        Left as two, the junction snapper faithfully reports each of them as
        lying ON the other's pipe and links both ends of each, which turns a
        straight run into a TRIANGLE. Direction then has to refuse both pipes,
        because a pipe on a loop can be flowed round either way -- and the two
        it refused were the drop into the vacuum pump itself, the pipe an
        operator watches hardest during a pump-down. The same artefact costs the
        H2O leg, the mixing-pump line and the MFGV/HFGV leg one pipe each, and
        turns the export's one zero-length pipe (ln_basemui, whose ends are both
        at (620, 460)) into a third edge of yet another triangle.

        This is deliberately NOT applied to the segment partition, only to the
        point graph direction walks. Connectivity is settled by shared point ids
        and by pnid_scene.junctions, and it stays that way: the drawing uses
        r=20 semicircles as LINE HOPS to say "these two lines cross without
        connecting", and anything that starts inferring connection from
        proximity would tie the manifold's vertical to the two horizontals it
        merely steps over. Every coincident group in this export is inside a
        single segment already, so the two views cannot disagree -- and if a
        re-export ever produces one that is not, that is a real ambiguity in the
        drawing and it is logged rather than resolved silently.
        """
        by_coordinate: dict[tuple[float, float], list[str]] = {}
        for point_id, position in self.scene.points.items():
            by_coordinate.setdefault(position, []).append(point_id)
        for position, group in by_coordinate.items():
            node = min(group)
            for point_id in group:
                self.point_node[point_id] = node
            if len(group) > 1:
                logger.info("P&ID flow: %d point ids share %s; treating them as "
                            "one place for flow direction.", len(group), position)

    def _warn_split_coincidences(self):
        """Log any coincident group whose members landed in different segments."""
        seen: dict[str, set[int]] = {}
        for point_id, node in self.point_node.items():
            segment = self.segment_of_point.get(point_id)
            if segment is not None:
                seen.setdefault(node, set()).add(segment)
        for node, segments in seen.items():
            if len(segments) > 1:
                logger.error("P&ID flow: the point ids at %s are in different "
                             "segments (%s). The drawing says these lines touch "
                             "and the connectivity walk says they do not; one of "
                             "the two is wrong.",
                             self.scene.points.get(node), sorted(segments))

    def _other_ports_on(self, segment, component_id):
        """Everything on `segment` that does not belong to `component_id`."""
        return [(component, name)
                for component, name in self.ports_on_segment.get(segment, ())
                if component.id != component_id]

    def _bare_ports(self, device):
        """[(port name, segment)] for ports with nothing else on their segment.

        "Nothing else" means no other symbol AND, since ports_on_segment covers
        every symbol in the export, no gas inlet bubble either. A leg like that
        does not go anywhere in the drawing, which is the drawing's way of
        saying the far side is the room.
        """
        return [(name, segment) for name, segment in device.ports.items()
                if not self._other_ports_on(segment, device.id)]

    def _derive_room_vents(self):
        """Find the ports that open into the lab, and make VP directional.

        See ROOM VENTS. The shape being matched is a port alone on its segment,
        on a device that vents to the room by its nature. That finds the HF
        scrubber's far side and the vacuum pump's exhaust; the relief inlet's
        check valve is handled separately by _derive_relief_inlets, because a
        check valve is directional and has to argue its way open.

        A pump whose exhaust is found here becomes DIRECTIONAL, suction ->
        exhaust, and its SUCTION -- not both its ports -- is what
        RANK_VACUUM attaches to. A pump with no bare port is left
        bidirectional and both its ports stay suction, which is the old
        behaviour and is loudly logged: under a ranked model it lets 1 atm run
        backwards up the pump's throat.
        """
        for index, device in enumerate(self.devices):
            if device.category not in _ROOM_VENT_CATEGORIES:
                continue
            bare = self._bare_ports(device)
            for _name, segment in bare:
                self.room_vents[segment] = device.tag
                logger.info("P&ID flow: %s (%s) has a bare leg on segment %d; "
                            "treating it as open to the room at 1 atm.",
                            device.tag, device.category, segment)
            if device.category != _VACUUM_PUMP:
                continue
            if len(bare) != 1 or len(device.ports) != 2:
                logger.error("P&ID flow: %s has %d bare port(s) of %d; cannot tell "
                             "its suction from its exhaust, so it stays "
                             "bidirectional and both ports stay suction.",
                             device.tag, len(bare), len(device.ports))
                for segment in device.ports.values():
                    self.pump_sinks.setdefault(segment, set()).add(device.tag)
                continue
            exhaust_name, exhaust = bare[0]
            suction_name = next(n for n in device.ports if n != exhaust_name)
            self.devices[index] = Device(
                device.id, device.tag, device.category, device.ports,
                device.port_points, flow_from=suction_name, flow_to=exhaust_name)
            self.pump_sinks.setdefault(device.ports[suction_name], set()).add(device.tag)
            self.pump_discharge[device.tag] = (device.ports[suction_name], exhaust)

    def _orient_inline_pumps(self):
        """Give an INLINE pump (one with no room vent) its suction -> discharge
        direction, the way _derive_room_vents gives a vented one its.

        WHY THIS IS NEEDED. A pump was left bidirectional unless a bare exhaust
        leg identified its outlet, and the mixing pump has no bare leg -- both
        its ports are inside the loop. `_pump_driven_pairs` already ranks that
        loop correctly (the pump's outlet a step above atmosphere, its inlet a
        step below), so the loop LIGHTS; but with a bidirectional edge through
        the pump, gas can go round the ring either way, both orientations
        survive `_pipe_carries`, and they cancel to no arrow anywhere. Running
        the mixing loop lit eighteen pipes and animated none of them.

        The old reasoning for leaving it alone -- "a closed loop is symmetric,
        so which side is called the outlet does not change which pipes light
        up" -- is true of LIGHTING and false of DIRECTION, which is the whole
        question here. A pump is the least ambiguous thing in the drawing: it
        is the one component that MAKES the pressure difference, so the arrow
        round a mixing loop is not a coin flip, it is the pump's own nameplate.

        THE RULE: a pump's first port is its inlet and its second its
        discharge, which is the symbol's own port order and so survives however
        the symbol is rotated on the sheet. Two independent things corroborate
        it in this drawing. VP's suction/exhaust, derived quite separately from
        which port has a bare leg, comes out as port0 -> port1. And
        `_pump_driven_pairs` already ranks the second port high and the first
        low, which is where the mixing loop's pressures were already being put
        before anything here had an opinion about arrows.

        Cross-checked against geometry rather than trusted: the operator states
        that MP draws on its LEFT and discharges to its RIGHT, so the inlet
        should be the port with the smaller x. That is a fact about how this
        sheet is drawn, not a rule (a pump rotated on some future sheet would
        break it), so a disagreement is LOGGED rather than obeyed -- it means a
        re-export has renumbered the ports and the port-order rule above needs
        re-checking against the drawing.
        """
        for index, device in enumerate(self.devices):
            if device.category not in _PUMPS or len(device.ports) != 2:
                continue
            if device.tag in self.pump_discharge:
                continue            # vented: already oriented by its bare leg
            inlet, outlet = list(device.ports)[:2]
            self.devices[index] = Device(
                device.id, device.tag, device.category, device.ports,
                device.port_points, flow_from=inlet, flow_to=outlet)

            inlet_point = self.scene.points.get(device.port_points.get(inlet))
            outlet_point = self.scene.points.get(device.port_points.get(outlet))
            if inlet_point and outlet_point and inlet_point[0] > outlet_point[0]:
                logger.error(
                    "P&ID flow: %s's first port (%s) is drawn to the RIGHT of "
                    "its second (%s), so port order and the sheet disagree "
                    "about which side draws. Arrows round its loop may be "
                    "backwards; re-check the symbol's ports after this export.",
                    device.tag, inlet, outlet)

    def _derive_relief_inlets(self):
        """Find the check valves whose upstream side is the open room.

        A check valve is drawn with two ports; CV#9 beside VRV has NOTHING on
        its portR side -- no pipe, no other symbol. That is not a drafting
        omission, it is the vacuum-relief inlet, and what lies beyond it is the
        room at 1 atm. Opening VRV under vacuum then lights air coming in to
        break it.

        Derived from "is anything else attached?" rather than from a tag: all
        nine check valves in the export share the tag "CV", so there is no name
        to match on even if hardcoding were acceptable. The eight supply-line
        valves each share their upstream segment with the hand valve (BV)
        feeding them, so they are never selected -- a phantom atmospheric
        source part-way down a gas line would be a genuinely dangerous
        misreading, and check_schematic_panel.py asserts it does not happen.

        Whether the inlet is actually admitting air is a per-solve question,
        not a topology one; see ROOM VENTS and _real_sources.
        """
        for device in self.devices:
            if device.category != _CHECK_VALVE or not device.flow_from:
                continue
            upstream = device.ports[device.flow_from]
            if self._other_ports_on(upstream, device.id):
                continue          # something is plumbed to it: not open air
            self.relief_inlets[upstream] = device.ports[device.flow_to]
            self.atmospheric_sources.add(upstream)
            logger.info("P&ID flow: check valve %s (%s) has a bare upstream leg; "
                        "treating it as a vacuum-relief inlet at 1 atm.",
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
        ordinary rank rules already describe it correctly.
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
            self.supply_sources.update(ports.values())
            return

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

        Bidirectional devices contribute both orientations, so the walks below
        can stay purely directional. A check valve, and a pump that vents to
        the room, contribute ONE orientation: they only pass one way.

        Every valve AND PUMP here is asked `passes_flow` / `flow_position`,
        NEVER `is_elevated` -- see WHAT "OPEN" MEANS HERE in the module
        docstring. The `None` position (last write unacknowledged) is handled by
        adding no edge at all, in the gated, pump and three-way cases. For a
        three-way that distinction is the reason `flow_position` is tri-state
        rather than a bool: `False` there means "routed to the alternate port",
        which is a real, load-bearing connection, so an unknown position must
        not collapse into it.
        """
        edges = []

        def one_way(device, a_name, b_name):
            edges.append(Edge(device.ports[a_name], device.ports[b_name], device.tag,
                              device.port_points.get(a_name),
                              device.port_points.get(b_name), device.id))

        def both_ways(device, a_name, b_name):
            one_way(device, a_name, b_name)
            one_way(device, b_name, a_name)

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
                if component is None or not component.passes_flow or len(segments) < 2:
                    continue
                if device.flow_from and device.flow_to:
                    one_way(device, device.flow_from, device.flow_to)
                else:
                    names = list(segments)
                    both_ways(device, names[0], names[1])
            elif device.category == _THREE_WAY and device.common_port:
                component = hardware.get(device.tag)
                if component is not None:
                    selected = self._three_way_selection(device, component)
                    if selected in segments:
                        both_ways(device, device.common_port, selected)
            elif device.category == _CHECK_VALVE and device.flow_from:
                one_way(device, device.flow_from, device.flow_to)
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

    def _real_sinks(self, hardware):
        """The terminals gas can leave into: segment -> rank.

        Room vents are unconditional -- a hole in the rig is a hole whatever
        the relays are doing. A pump suction is RANK_VACUUM only while that
        pump is RUNNING: a stopped pump is not a low terminal, and leaving its
        suction in would undo the pump-as-gate rule from the other side. The
        edge THROUGH the pump would correctly disappear, but the segment it
        sits on would still be the lowest thing in the drawing, so an
        evacuation path would light all the way up to a pump that is doing
        nothing. The gate and the terminal have to switch off together.

        Same `passes_flow` question as everywhere else, so an unacknowledged
        write takes the vacuum away too -- a vacuum we cannot confirm is not a
        vacuum we should draw the rig into.
        """
        sinks = {segment: RANK_ATMOSPHERE for segment in self.room_vents}
        for segment, tags in self.pump_sinks.items():
            if any(self._pump_passes(hardware, tag) for tag in tags):
                sinks[segment] = RANK_VACUUM
        return sinks

    def _real_sources(self, forward, backward, sinks):
        """The terminals gas can arrive from: segment -> rank.

        Supplies are unconditional. Room air is not: it only moves if something
        is pulling it, so a vent becomes a source only while the region behind
        it can reach something BELOW 1 atm, and the relief check valve gets one
        extra clause for the sealed-and-presumed-evacuated case that is the
        whole reason a relief valve exists. See ROOM VENTS for why that
        narrowing is the honest fix for what used to be a documented
        limitation.

        `lo_base`/`hi_base` deliberately ask the question WITHOUT any room air
        in the answer: a vent cannot be its own justification for opening.
        """
        supplies = {segment: RANK_SUPPLY for segment in self.supply_sources}
        lo_base = _propagate(sinks, backward, supplies, prefer_high=False)
        hi_base = _propagate(supplies, forward, sinks, prefer_high=True)

        sources = dict(supplies)
        for segment in self.room_vents:
            if lo_base.get(segment, _ABOVE_ALL) < RANK_ATMOSPHERE:
                sources[segment] = RANK_ATMOSPHERE
        for segment, downstream in self.relief_inlets.items():
            drawn_on = lo_base.get(downstream, _ABOVE_ALL) < RANK_ATMOSPHERE
            sealed = downstream not in hi_base and downstream not in lo_base
            if drawn_on or sealed:
                sources[segment] = RANK_ATMOSPHERE
        return sources

    @staticmethod
    def _pump_passes(hardware, tag):
        component = hardware.get(tag)
        return component is not None and component.passes_flow

    def _pump_driven_pairs(self, hardware, edges):
        """(high, low) segment pairs created by a RUNNING inline pump.

        The mixing loop runs chamber -> MP -> chamber, so both of its ends are
        the same reservoir and a strict terminal-to-terminal model shows
        nothing during mixing -- even though the pump is plainly driving gas
        round it. A running pump IS a pressure difference, so it is modelled as
        one rather than special-cased: its outlet goes one step above
        atmosphere and its inlet one step below, and the loop then solves like
        any other path down the ranking.

        Only INLINE pumps qualify -- a pump with no room vent of its own. VP
        already holds its suction at RANK_VACUUM whenever it is running, and
        its exhaust is handled by _driven_discharge, so giving it a third role
        here would just let it feed itself.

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
            if device.category not in _PUMPS or len(device.ports) < 2:
                continue
            if device.tag in self.pump_discharge:
                continue          # vents to the room: not an inline pump
            # passes_flow, not is_elevated: an unacknowledged write leaves
            # flow_position None, and a pump we cannot confirm is running must
            # not be trusted to be driving a loop. Pumps have no travel time, so
            # the two agree in every other case. Deliberately the SAME question
            # _edges asks, so the gate and the driver cannot disagree.
            if not self._pump_passes(hardware, device.tag):
                continue
            a, b = (device.ports[name] for name in list(device.ports)[:2])
            detour = {}
            for edge in edges:
                if edge.device_id != device.id:
                    detour.setdefault(edge.a, set()).add(edge.b)
            if b in _reach({a}, detour):
                pairs.append((b, a))
            else:
                logger.debug("P&ID flow: %s is running but its circuit is not "
                             "closed; not treating it as a driver.", device.tag)
        return pairs

    def _driven_discharge(self, hardware, edges, carrying):
        """The edges a running vented pump drives, whatever the ranks say.

        This is the one place the ranking cannot describe what is happening,
        and it is worth being explicit about why. Every other edge in this
        module carries gas because one end is at a higher pressure than the
        other. A pump is the opposite: it does WORK, taking gas from its
        suction at RANK_VACUUM and pushing it out into a room at
        RANK_ATMOSPHERE, i.e. straight up the gradient. No arrangement of ranks
        makes that edge live, and if it is not live the exhaust run goes dark
        during every pump-down -- which is when it is most obviously moving gas.

        So it is stated directly instead: while the pump is running and its
        suction side is carrying, the exhaust run carries too, in the one
        direction a pump can push. The guard is what keeps a pump idling
        against a shut manifold from drawing an exhaust plume out of nothing.
        """
        driven = []
        for tag, (suction, exhaust) in self.pump_discharge.items():
            if not self._pump_passes(hardware, tag) or suction not in carrying:
                continue
            driven.extend(edge for edge in edges
                          if edge.tag == tag and edge.a == suction and edge.b == exhaust)
        return driven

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

    def _settled_reach(self, edges, sources, sinks):
        """(settled-from-source, settled-from-sink) segment sets: everywhere a
        real terminal reaches through UNCOMMANDED devices alone -- BV, NV, a
        check valve, the scrubber -- and so has sat at that terminal's own
        pressure since the rig was plumbed, whatever else is open right now.

        Used twice, for the same reason both times: something that has always
        been at a terminal's pressure is not NEWLY doing anything, so it must
        not be credited as a fresh fill or drain merely because some unrelated
        commanded valve elsewhere made its SEGMENT carry. See _dead_volumes for
        the case this exists to catch on the terminal's own segment, and
        _branch_direction for the case one hop further out on a dead-end
        branch (a supply's own hand-valve stretch, tapped by some other valve
        entirely, must not appear to be actively filling toward that valve
        merely because a THIRD valve, downstream of the supply's own solenoid,
        opened and made the containing segment carry).
        """
        commanded = {device.id for device in self.devices
                     if device.category in _COMMANDED}
        settled_forward: dict[int, set[int]] = {}
        settled_backward: dict[int, set[int]] = {}
        for edge in edges:
            if edge.device_id not in commanded:
                settled_forward.setdefault(edge.a, set()).add(edge.b)
                settled_backward.setdefault(edge.b, set()).add(edge.a)
        return (_reach(set(sources), settled_forward),
                _reach(set(sinks), settled_backward))

    def _dead_volumes(self, edges, sources, sinks, lo, settled_from_source,
                      settled_from_sink):
        """(emptying, filling): dead volumes acting as a source / as a sink.

        See DEAD VOLUMES in the module docstring for the emptying rule. Filling
        is now symmetric with it: ANY real source -- a regulated bottle same as
        the relief inlet -- fills a dead volume it can reach, because a bottle
        is the highest pressure in the rig and a dead-ended manifold with a
        supply valve open is manifestly gaining gas, not sitting in some
        equilibrium the ranking is refusing to render.

        That is NOT the "two open supplies plumbed together" case the ranking
        exists to refuse -- that case is TWO sources reaching the SAME pocket
        and disagreeing about it (the CH4 run being drawn as if the relief
        valve could force air backward through a check valve holding regulator
        pressure), which is a check valve's own physics, handled at the check
        valve (see ROOM VENTS) and unaffected by this. A single supply filling
        its own dead-ended downstream, with nothing else reaching that pocket,
        is not ambiguous at all -- gas comes from exactly one place.

        The EQUILIBRIUM guard below is what keeps this from over-firing on a
        supply's own upstream plumbing. V6's hand valve and check valve sit
        between the bottle and V6's OWN solenoid, and N2IV taps that same
        stretch a T-junction upstream of V6 entirely -- so that stretch has
        been at bottle pressure since the rig was plumbed, filling being open
        or shut has never touched it, and the guard (reachable from a source
        through UNCOMMANDED devices alone) correctly leaves it unlit. Only the
        segment on the far side of the COMMANDED valve -- the manifold V6
        actually gates -- is new when V6 opens, and only that lights.

        `lo` is the REAL terminals' answer only -- "the lowest rank each
        segment can reach" over supplies, room vents and a running pump -- never
        the augmented one the solver goes on to build. A dead volume seeded by
        another dead volume would run the far end of a filling pocket backwards
        ("this stub is emptying into the pocket that is filling it"), and once
        one of these is wrong there is nothing in the graph to catch it. One hop
        from a real terminal is as far as this rule reaches.
        """
        dead = self._dead_ends(edges)
        dead -= set(sources) | set(sinks) | {self.chamber}
        dead -= {leg.segment for leg in self.sensing_legs}   # a gauge does not vent
        if not dead:
            return set(), set()

        # EQUILIBRIUM guard: without it the stub between each supply's check
        # valve and its shut Vn reads as forever filling. See _settled_reach.
        forward: dict[int, set[int]] = {}
        for edge in edges:
            forward.setdefault(edge.a, set()).add(edge.b)

        emptying = {segment for segment in dead if segment in lo}
        emptying -= settled_from_sink
        # ANY real source fills, not just the relief inlet -- see the docstring
        # above. The relief inlet used to be singled out here; it needs no
        # special mention any more, because it is simply one more member of
        # `sources` once it has cracked open (see _real_sources).
        filling = (dead & _reach(set(sources), forward)) - settled_from_source
        # ...UNLESS more than one DISTINCT source newly reaches the same dead
        # volume. The ranking gives every regulated supply the same rank, so
        # two of them opened into one otherwise-closed pocket are, by the
        # model's own information, pushing equally hard from both sides --
        # exactly the "two sources disagreeing about one pocket" shape the
        # ranking exists to refuse (see the module docstring), just with two
        # real bottles playing the parts fault #2 found a bottle and the
        # relief inlet playing. One source filling its own dead end is
        # unambiguous; two is a coin flip dressed up as an answer, so it is
        # refused the same way _oriented_edges refuses one.
        ambiguous = set()
        for segment in filling:
            reached_by = {src for src in sources
                          if segment in _reach({src}, forward)}
            if len(reached_by) > 1:
                ambiguous.add(segment)
        filling -= ambiguous
        # A running pump is the lowest thing in the rig, so if a pocket can see
        # one it is emptying toward it, whatever else is also open to it.
        filling -= emptying
        return emptying, filling

    def solve(self, hardware) -> FlowState:
        edges = self._edges(hardware)
        forward: dict[int, set[int]] = {}
        backward: dict[int, set[int]] = {}
        for edge in edges:
            forward.setdefault(edge.a, set()).add(edge.b)
            backward.setdefault(edge.b, set()).add(edge.a)

        # STEP 1: the terminals with a pressure of their own.
        real_sinks = self._real_sinks(hardware)
        real_sources = self._real_sources(forward, backward, real_sinks)
        hi0 = _propagate(real_sources, forward, real_sinks, prefer_high=True)
        lo0 = _propagate(real_sinks, backward, real_sources, prefer_high=False)

        # STEP 2: the regions with no pressure of their own, ranked one step
        # inside whatever the REAL terminals say about them. Both the chamber
        # and every dead volume use the same two lines; they differ only in
        # what is allowed to fill them. See the module docstring.
        settled_from_source, settled_from_sink = self._settled_reach(
            edges, real_sources, real_sinks)
        emptying, filling = self._dead_volumes(edges, real_sources, real_sinks, lo0,
                                               settled_from_source, settled_from_sink)
        sources = dict(real_sources)
        sinks = dict(real_sinks)

        def rank_floating(segment, may_source, may_sink):
            # ONE-SIDED, and that is the whole content of "no pressure of its
            # own". A region that a real source feeds AND that can reach a real
            # sink is already carrying that source's gas to that sink; giving
            # it a rank of its own on top would let it act as a second, weaker
            # source pointing back the way the gas came. Filling the chamber
            # from a bottle while the pump pulled on it did exactly that: the
            # chamber's "just above the vacuum" source role made HFGV look
            # orientable in BOTH directions, and the whole manifold lost its
            # arrows to the tie.
            if may_source and segment in lo0 and segment not in hi0:
                sources[segment] = lo0[segment] + _STEP
            if may_sink and segment in hi0 and segment not in lo0:
                sinks[segment] = hi0[segment] - _STEP

        for segment in emptying:
            rank_floating(segment, may_source=True, may_sink=False)
        for segment in filling:
            rank_floating(segment, may_source=False, may_sink=True)
        # Report the chamber's role from the REAL terminals: "is the vessel
        # draining?" has to keep meaning what it says, and a chamber equalising
        # into a pocket of stagnant gas is not the chamber venting. Note this
        # is deliberately NOT the same question as whether the chamber gets a
        # rank above -- both are reported when both are true, which is how a
        # supply open to a vessel the pump is pulling on gets shown as the
        # unintended thing it is.
        chamber_drains = self.chamber is not None and self.chamber in lo0
        chamber_fed = self.chamber is not None and self.chamber in hi0
        if self.chamber is not None:
            rank_floating(self.chamber, may_source=True, may_sink=True)

        # The inline pump's driver pair. These are the only ranks in the whole
        # model that do not describe a pressure anything actually sits at --
        # they exist to make a closed recirculating loop light up at all.
        #
        # They are used for DIRECTION too, which they did not used to be. The
        # old reasoning was that which of MP's two ports is called the outlet
        # is arbitrary, so an arrow read off it would be a coin flip. It is not
        # arbitrary: _orient_inline_pumps gives an inline pump its
        # suction -> discharge direction from the symbol's own port order, and
        # the pump is the one component in the drawing that MAKES the pressure
        # difference. Holding these back left the mixing loop lighting eighteen
        # pipes with no arrow on any of them, because a ring with a
        # bidirectional pump in it survives the detour test both ways round and
        # cancels to nothing.
        driven_sources = dict(sources)
        driven_sinks = dict(sinks)
        for high, low in self._pump_driven_pairs(hardware, edges):
            driven_sources[high] = RANK_ATMOSPHERE + _STEP
            driven_sinks[low] = RANK_ATMOSPHERE - _STEP

        hi = _propagate(driven_sources, forward, real_sinks, prefer_high=True)
        lo = _propagate(driven_sinks, backward, real_sources, prefer_high=False)
        carrying = {segment for segment in set(hi) | set(lo)
                    if hi.get(segment, _BELOW_ALL) > lo.get(segment, _ABOVE_ALL)}

        # The edges on a live path, in either orientation. This is what names a
        # component as "carrying flow"; it deliberately does NOT decide which
        # way, because for almost every edge on a live path it holds both ways
        # round -- see _oriented_edges.
        live = [edge for edge in edges
                if hi.get(edge.a, _BELOW_ALL) > lo.get(edge.b, _ABOVE_ALL)]

        # A running pump pushes gas up the gradient, which is the one thing the
        # ranking cannot express. See _driven_discharge.
        discharge = self._driven_discharge(hardware, edges, carrying)
        carrying |= {edge.b for edge in discharge}
        live += discharge

        # A sensing leg is a dead end, so it can never reach a sink and would
        # never light on its own. Applied AFTER the walk, and never as an edge:
        # an edge would make the solver think gas can travel down the stub,
        # which is the one thing a gauge tapping cannot do.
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

        oriented = self._oriented_edges(edges, driven_sources, driven_sinks,
                                        real_sources, real_sinks) + discharge

        return FlowState(
            segments=highlighted,
            pipes={pid for pid, seg in self.segment_of_pipe.items()
                   if seg in highlighted},
            pipe_directions=self._pipe_directions(carrying, oriented, sources,
                                                  sinks, lo, settled_from_source,
                                                  settled_from_sink),
            components={edge.tag for edge in live if edge.tag}
                       | {tag for leg in sensing
                          for tag in (leg.instrument_tag, leg.gate_tag) if tag},
            chamber_is_source=chamber_drains,
            chamber_is_sink=chamber_fed,
        )

    # -- direction -----------------------------------------------------------
    def _oriented_edges(self, edges, sources, sinks, real_sources, real_sinks):
        """The subset of `edges` whose direction the topology actually decides.

        THE TRAP this avoids: "hi(a) > lo(b)" -- the test that decides whether
        an edge is live at all -- is true in BOTH orientations for essentially
        every edge on a live path, because everything on such a path is
        downstream of the high AND upstream of the low. Used as a direction
        test it says "both ways" everywhere, which cancels to nothing.

        So each edge is judged with its OWN device cut out of the graph: gas
        runs a -> b only if it can reach `a` from something higher than
        anywhere `b` can get away to, without passing back through this very
        device. That breaks the circularity -- an edge can no longer justify
        its own direction.

        Edges that survive in both orientations are genuinely ambiguous (a ring
        fed and drained at two points, or a vent that gas could be leaving
        through while air could be coming in) and both survivors are returned,
        which cancels to "no direction" one level down. Better than a coin flip.

        `real_sources`/`real_sinks` are what may ABSORB, exactly as in `solve`
        and for the same reason. Handing the augmented ranks to _propagate
        instead makes a region's own derived rank a wall across itself: the
        chamber's "just above the scrubber" source role stopped the scrubber's
        own pull from being seen one segment further back, and a filling
        manifold's sink role stopped the relief inlet's air from reaching the
        chamber it was filling. Both went silently undirected.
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
            hi = _propagate(sources, forward, real_sinks, prefer_high=True)
            lo = _propagate(sinks, backward, real_sources, prefer_high=False)
            oriented.extend(edge for edge in group
                            if hi.get(edge.a, _BELOW_ALL) > lo.get(edge.b, _ABOVE_ALL))
        return oriented

    def _pipe_directions(self, carrying, oriented, sources, sinks, lo,
                         settled_from_source, settled_from_sink) -> dict[str, bool]:
        """Which way each flowing pipe runs. See DIRECTION in the docstring.

        Only pipes inside `carrying` are considered, which is what keeps an
        arrow off SPT's sensing leg: that stub is highlighted without
        transporting anything, so it is not in `carrying` at all.

        `settled_from_source`/`settled_from_sink` are the SAME equilibrium
        exclusion `_dead_volumes` uses on a terminal's own segment, applied
        here one hop further out: a segment can become `carrying` because a
        COMMANDED valve somewhere on it just opened, while its OWN entry is
        still just a supply's permanently-open hand valve. The ordinary
        through-route pipes in that segment are unaffected -- gas genuinely is
        newly moving through them toward whatever the commanded valve just
        opened onto -- but a DEAD-END BRANCH off that same settled entry (V6's
        own hand-valve run, tapped by N2IV entirely upstream of V6's solenoid)
        has been sitting at that entry's pressure since the rig was plumbed and
        must not be drawn as freshly filling merely because the segment it
        happens to share now carries elsewhere.
        """
        entries, exits = self._segment_terminals(carrying, oriented)
        directions: dict[str, bool] = {}
        for segment in carrying:
            pipes = self.pipes_on_segment.get(segment)
            if not pipes:
                continue
            ends = self._segment_ends(segment, entries.get(segment),
                                      exits.get(segment), sources, sinks)
            if ends is None:
                continue
            ins, outs = ends
            # Is this region LOSING gas? A stub hanging off it fills when the
            # region is gaining and drains when it is losing, and the only
            # thing that settles which is whether a running pump can be reached
            # from here: the pump is the lowest rank there is, so anything that
            # can see it is being emptied no matter what else is also connected.
            # That is the operator's rule, applied one level down to the stubs.
            draining = lo.get(segment, _ABOVE_ALL) <= RANK_VACUUM
            # EQUILIBRIUM, one hop out from _dead_volumes: a branch may only
            # claim to be freshly filling/draining if this segment is not
            # ALREADY settled at that terminal's pressure regardless of what
            # just opened. See the docstring above.
            may_fill = segment not in settled_from_source
            may_drain = segment not in settled_from_sink
            for pipe in pipes:
                forward = self._pipe_carries(pipe, pipe.start_id, pipe.end_id, ins, outs)
                reverse = self._pipe_carries(pipe, pipe.end_id, pipe.start_id, ins, outs)
                if forward == reverse:
                    # Neither way, or both. A pipe on a LOOP inside the segment
                    # has gas on both sides of itself and stays omitted -- gas
                    # really can go round either way. A BRANCH has it on
                    # neither, and that is not the same thing: see
                    # _branch_direction, which is what animates the stub past a
                    # shut valve instead of leaving it a still cyan line.
                    if not forward:
                        branch = self._branch_direction(pipe, ins, outs, draining,
                                                       may_fill, may_drain)
                        if branch is not None:
                            directions[pipe.id] = branch
                    continue
                directions[pipe.id] = forward
        return directions

    def _segment_ends(self, segment, ins, outs, sources, sinks):
        """(entry points, exit points) to orient this segment against, or None.

        The ordinary case has gas entering at one port and leaving by another,
        and both sets come straight from the oriented device edges.

        The one-sided cases are the RESERVOIRS at the ends of the network,
        which have no port for gas to continue through because they are where
        it stops: the vessel being filled takes gas in at one port and there is
        no other, and the vacuum pump's exhaust run takes gas from the pump and
        there is nothing past it. Gas spreads out through the whole of one and
        converges from the whole of the other, so EVERY point that is not an
        entry counts as somewhere gas ends up (and vice versa). That is worth
        drawing: the stub joining GIV to the chamber wall is exactly the pipe
        an operator watches during a fill. Guarded on the segment REALLY having
        a rank of its own on that side, so a dead leg that merely failed to get
        an exit stays undirected.
        """
        ins = {self.point_node[p] for p in ins or ()}
        outs = {self.point_node[p] for p in outs or ()}
        if ins and outs:
            return ins, outs
        points = self.points_on_segment.get(segment, set())
        if ins and segment in sinks:
            spread = points - ins
            return (ins, spread) if spread else None
        if outs and segment in sources:
            converge = points - outs
            return (converge, outs) if converge else None
        return None

    def _branch_direction(self, pipe, ins, outs, draining, may_fill, may_drain):
        """Which way a DEAD-END BRANCH runs, or None if it is not one.

        `may_fill`/`may_drain` veto a claim this segment's OWN entry cannot
        support: see the EQUILIBRIUM note in _pipe_directions. A branch whose
        segment is settled from the source can still get a DRAIN answer (and
        vice versa) -- the veto is per-direction, not all-or-nothing, because
        a segment can be settled from one terminal and live from the other.

        `_pipe_carries` asks whether gas can reach one end and get AWAY from
        the other, which is the right question for a pipe on the through-route
        and the wrong one for a stub. A stub's far end is where gas stops:
        nothing gets away from it, so the test says False both ways round and
        the pipe was left highlighted but never animated. That is what the
        operator saw on the run above VRV -- with MVV shut, the section from
        the tee out to the valve sat still while air came in through the relief
        inlet and plainly had to be filling it.

        So a branch is oriented by the ONE thing that is true of it: gas
        arrives at the end that joins the route, and stops at the end that does
        not.

        `draining` settles which way that goes when the region has both an
        entry and an exit. A region that can see a RUNNING PUMP is being
        emptied whatever else is also connected to it -- the pump is the lowest
        rank there is -- so its stubs drain outward into the route. Any other
        region is gaining, and its stubs fill. Preferring one blanket answer is
        wrong both ways round: filling always would point the manifold's dead
        legs away from the pump during a pump-down, and emptying always would
        leave the relief inlet apparently sucking air out of the stub it is
        filling.

        Returns None unless the far end really is reachable only through this
        pipe. A pipe on a loop never gets here (the caller has already sorted
        those), and a pipe whose far end has some other way round is part of a
        route, not a stub.
        """
        links = self.point_links
        start = self.point_node[pipe.start_id]
        end = self.point_node[pipe.end_id]
        if start == end:
            return None             # a zero-length pipe goes nowhere
        cut = {(start, end), (end, start)}

        def reach(starts):
            seen = set(starts)
            stack = list(seen)
            while stack:
                node = stack.pop()
                for nxt in links.get(node, ()):
                    if nxt not in seen and (node, nxt) not in cut:
                        seen.add(nxt)
                        stack.append(nxt)
            return seen

        from_entries = reach(ins)
        to_exits = reach(outs)
        for near, far, forward in ((start, end, True), (end, start, False)):
            if far in from_entries or far in to_exits:
                continue            # not a dead end: it has another way round
            reaches_entries = near in from_entries
            reaches_exits = near in to_exits
            if reaches_entries and reaches_exits:
                # The ordinary shape for an interior point of a two-sided
                # segment -- ins and outs are opposite ends of the SAME route,
                # so any point between them reaches both, whether or not it is
                # actually where a branch happens to sit. That is what makes
                # this genuinely ambiguous rather than merely unresolved, and
                # `draining` is domain knowledge, not a fallback: it says which
                # of the two stories this rig actually tells. A veto on that
                # preferred story does NOT hand the branch to the other one --
                # the other one was only structurally present because this
                # point sits on an ordinary route, not because anything is
                # independently filling or draining through it. Falling back
                # was exactly the fault: a supply's own settled header (fills
                # vetoed) fell back to reading as DRAINING toward a manifold
                # that opened somewhere else on the same segment, animating a
                # dead branch as though gas were leaving it.
                if draining:
                    return (not forward) if may_drain else None
                return forward if may_fill else None
            if reaches_entries:
                return forward if may_fill else None
            if reaches_exits:
                return (not forward) if may_drain else None
        return None

    def _pipe_carries(self, pipe, a, b, ins, outs):
        """Can gas reach `a` and get away from `b` WITHOUT using this pipe?

        The same detour test `_oriented_edges` applies to devices, one level
        down and applied to a single drawn pipe. It has to be a detour test for
        the same reason: "gas enters this segment somewhere and leaves it
        somewhere" is true at both ends of every pipe on the route, so it
        decides nothing until the pipe under test is taken out of the picture.

        On a pipe that is the only route between its two ends -- which is all
        but a handful of them -- this is exactly "the gas comes in on one side
        and goes out on the other", and it is decided by WHICH SIDE of the pipe
        each port lands on. That is the whole point: it does not measure any
        distances.

        It used to. Each point got "hops from the nearest entry minus hops to
        the nearest exit", and that was wrong twice over. It let an entry's
        distance be measured THROUGH A DOWNSTREAM BRANCH, so at a converging
        tee -- gas arriving from both ends of a run and leaving down the middle,
        which is the shape of every pump-down -- the far entry came out closer
        than the near one and the two halves cancelled to a flat potential and
        no direction at all. And it counted HOPS, which is a count of how many
        separate line entities the CAD export happened to cut a straight run
        into: one leg of that same run is drawn as six short pipes and another
        as one long one, so the arithmetic was reading the draughtsman's habits
        as geometry. Neither fault survives a question that only asks which side
        of the cut something is on.

        A pipe on a LOOP inside its own segment answers True both ways, because
        removing it leaves both its ends connected to everything. The caller
        reads that as "no direction", which is the honest answer: gas really can
        go round either way, and the drawing has a few real loops (the chamber
        wall is a circle, and MFGV parallels HFGV).
        """
        links = self.point_links
        a, b = self.point_node[a], self.point_node[b]
        start, end = self.point_node[pipe.start_id], self.point_node[pipe.end_id]
        if start == end:
            return False        # a zero-length pipe goes nowhere, either way
        cut = {(start, end), (end, start)}

        def reach(starts):
            seen = set(starts)
            stack = list(starts)
            while stack:
                node = stack.pop()
                for nxt in links.get(node, ()):
                    if nxt not in seen and (node, nxt) not in cut:
                        seen.add(nxt)
                        stack.append(nxt)
            return seen

        return a in reach(ins) and b in reach(outs)

    def _segment_terminals(self, carrying, oriented):
        """(entries, exits): segment -> the points gas arrives at / leaves by.

        Device edges give both ends at once -- an oriented edge a -> b leaves
        segment a at the device's port there and arrives in b at its port
        there.

        A gas inlet gives what no edge can: it is simply where gas appears on
        its segment, and it moves nothing through itself, so it never produces
        an edge to read that off. Nothing else needs the same treatment -- the
        room vents are all attached to a two-port device (a scrubber, a pump, a
        check valve) whose oriented edge already says which of its sides gas
        arrives on, and claiming the vent as an exit on top of that would put
        an exit over the entry and cancel the run's direction.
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
                if point is None or component.category != _SOURCE_CATEGORY:
                    continue
                entries.setdefault(segment, set()).add(point)
        return entries, exits


def _propagate(seeds, adjacency, absorbing, prefer_high):
    """node -> the best rank that reaches it along `adjacency`.

    "Best" is the highest for a forward walk from sources and the lowest for a
    backward walk from sinks, which is the only difference between the two
    directions; `prefer_high` picks which.

    ABSORPTION. A walk carrying rank r does not continue out of a node held at
    a rank on the far side of r by a REAL terminal: a running pump swallows the
    gas that reaches it, so 1 atm from the relief inlet cannot go on to "reach"
    the chamber past it, and a bottle's pressure does not get pulled through
    from behind. Pressure falls monotonically along a flow path, and this is
    that fact. See ABSORPTION in the module docstring for why only REAL
    terminals may absorb.
    """
    best: dict[int, int] = {}
    for rank in sorted(set(seeds.values()), reverse=prefer_high):
        starts = {node for node, r in seeds.items() if r == rank}
        seen = set(starts)
        stack = list(starts)
        while stack:
            node = stack.pop()
            barrier = absorbing.get(node)
            if barrier is not None and (barrier < rank if prefer_high
                                        else barrier > rank):
                continue
            for nxt in adjacency.get(node, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        for node in seen:
            best.setdefault(node, rank)
    return best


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
