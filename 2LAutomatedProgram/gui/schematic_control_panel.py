"""Manual Control Panel, drawn as the rig's actual P&ID.

This is the schematic the placeholder in gui/schematic_layout.py was always
waiting for. Every valve, pump and pipe on screen comes out of
config/Automated2L.pnid.json (decoded by gui/pnid_scene.py), which is exported
straight from the operator's own OpnPnID editor. Nothing is traced or
hand-placed: re-export after a plumbing change and the panel follows, because
there are no coordinates in this file at all.

WHAT IS CLICKABLE. The 23 relay-backed actuators, identified by drawing
category rather than by a hardcoded list (pnid_scene.ACTUATOR_CATEGORIES), and
bound to config/components.yaml by exact tag equality. Passive plumbing (the
hand BV/NV valves, check valves, gas inlets, the HF scrubber) is drawn as the
P&ID draws it and is inert.

AN ACTUATOR IS DRAWN AS A LABELLED BUTTON, NOT AS A VALVE SYMBOL. The P&ID
glyph is deliberately not drawn for the 23 controls: on a control surface the
operator reads and aims at the tag -- "GIV", "MFGV", "VP" -- and a symbol
underneath it only competed for the same space, forcing the text too small to
read at fit-to-window zoom. The button sits inline, centered on the
component's own position, so it occupies the gap in the run where its valve
actually is.

Each actuator therefore has TWO state-colored, clickable pieces:
  - the labelled button, which is what the operator normally hits, and
  - a valve mark: a heavy stroke joining the component's ports through its
    origin, drawn on the pipe itself. It closes the hole left by dropping the
    symbol (pipes are drawn up to a symbol's ports, and the symbol was what
    bridged them), draws the Y junction of a 3-way valve for free, and shows
    open/closed at the place in the plumbing where it matters.
Both actuate the same component, so it does not matter which one is clicked.

Where the drawing is too crowded for two readable buttons -- MPIV/MP32 sit 100
units apart, GIV/MP31 about 85 -- _separate_overlapping_buttons nudges the
label clear and draws a leader back to its valve. Only the LABEL moves; the
valve mark stays inline, so position and state are never what got displaced.

STATE AND COLOR are not decided here. gui/actuation.py owns the state machine
and the palette, shared with the button-grid panel, so the two views cannot
disagree about what a given yellow means. Read that module's docstring for the
rules -- particularly solid yellow ("unconfirmed") versus flashing yellow
("moving"), which is the distinction an operator's safety actually rests on.

FLOW IS DRAWN ON THE PIPES, AND IT MOVES. Pipes on a live source-to-sink route
are recoloured cyan and drawn heavier; gui/pnid_flow.py decides which, and this
file only paints the answer. Where that solver can also say which WAY the gas
is going, the pipe is drawn as dashes travelling that way, because direction is
precisely the thing an operator cannot recover from a still picture: "GIV is on
a live path" and "gas is going into the chamber through GIV" light exactly the
same pipes. Pipes the solver will NOT commit to -- a recirculating mixing loop
has no net direction, and SPT's sensing leg carries no gas at all -- stay solid
cyan rather than being given a guessed arrow. A pulse confidently running the
wrong way would be worse than no pulse at all.

ONE QPainterPath PER PIPE, AND A PIPE IS NOT A DRAWN RUN. gui/pnid_scene.py
cuts a run that passes through a tee into pieces at that tee, so a line the
editor drew once can arrive here as two items. Nothing in this file cares:
pipes are looked up by id, valve marks are placed from a component's own ports,
and the pulse animation keys off the ids pnid_flow hands back. The one visible
consequence is that a dash pattern restarts at the seam, exactly as it already
does at every joint between two separately drawn runs -- and the seam is where
the two halves are travelling in OPPOSITE directions anyway, which is the whole
reason the run was cut.

CLICKING ACTUATES IMMEDIATELY, with no confirmation step -- the same semantics
as the button grid, including reversing a valve mid-travel. That is a
deliberate choice carried over from the panel this replaces, so that muscle
memory transfers; the schematic is a different picture of the same controls,
not a different control scheme.

THE VIEW IS FIXED -- no zoom, no pan, no scrollbars, and no toolbar. The whole
drawing is always on screen, so what the operator sees is always the whole rig
rather than possibly a corner of it that somebody scrolled to. Clicking a
control is the only interaction.

WHAT IS NOT HERE. The drawing is plumbing, so the `ignition` group (HVPS,
IGT_IGB, DPT) has no symbol on it and cannot be shown. Those controls are NOT
dropped: main_window passes a compact ManualControlPanel(groups=["ignition"])
in as `corner_widget`, pinned to this panel's top-left, so nothing that used to
be reachable in the Control Center stops being reachable. Passing it in rather
than building it here keeps this panel from having to know what ignition is.
If you add a component to components.yaml that has no symbol in the drawing,
bind_actuators() logs it loudly rather than letting it vanish.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QGroupBox,
    QHBoxLayout,
    QVBoxLayout,
)

from gui import actuation, pnid_flow, pnid_scene, theme
from gui.actuation import State

# Drawing-unit widths. The scene is ~2900 x 1520 units, so these are chosen to
# read at fit-to-window zoom rather than to match the PDF export exactly.
_PIPE_WIDTH = 4.0
_SYMBOL_WIDTH = 4.0
_CHIP_PADDING = 10.0     # how far a state chip extends past its label
_CHIP_RADIUS = 10.0
_TAG_POINT_SIZE = 22          # passive plumbing labels (BV, NV, CV, HF SCRUBBER...)
_GLYPH_POINT_SIZE = 20        # the M/S/MP/VP glyph inside a passive symbol
# Actuator labels are the thing the operator actually reads and aims at, so
# they are sized to be legible at fit-to-window zoom rather than to match the
# P&ID's own lettering.
_ACTUATOR_TAG_POINT_SIZE = 40
# Floor on chip size, so a short label like "MP" still gives a comfortable
# click target rather than a tiny square.
_MIN_CHIP_SIZE = 64.0
# Valve bodies are drawn heavier than pipe so they read as a device rather
# than as a length of line.
_MARK_WIDTH = 16.0
# Pipes carrying flow are drawn heavier as well as recoloured, so the live
# route is followable at fit-to-window zoom without hunting for a hue.
_FLOW_WIDTH = 9.0
# Leader line from a displaced button back to its valve.
_LEADER_WIDTH = 2.0

# -- direction-of-flow pulses -------------------------------------------------
# A pipe whose direction the solver can name is drawn as dashes travelling that
# way. Everything below is sized against the FITTED scale rather than in the
# abstract: the drawing is ~2900 x 1520 units and the view always fits all of it
# into a panel a few hundred pixels tall, which works out at roughly 0.26 screen
# pixels per scene unit -- so a length that reads fine in scene coordinates can
# be a sub-pixel shimmer by the time it is on glass. These numbers were picked
# by rendering the panel and looking at it (tests_manual/check_flow_animation.py
# grabs the same two frames), not by arithmetic alone.
#
# Qt measures BOTH the dash pattern and the dash offset in PEN WIDTHS, so at
# _FLOW_WIDTH = 9 these are 27 scene units of ink and 27 of gap: about 7 screen
# pixels each once fitted, which is the smallest gap that still reads as gap
# rather than as a slightly ragged solid line.
_PULSE_DASH = 3.0
_PULSE_GAP = 3.0
_PULSE_PERIOD = _PULSE_DASH + _PULSE_GAP     # one full dash+gap, in pen widths

# How fast a pulse travels, in SCENE units per second. ~200 units/s is about
# 52 px/s once fitted -- brisk enough to read as motion at a glance from across
# the room, slow enough that a 54-unit pattern does not strobe.
_PULSE_SPEED = 200.0

# The animation runs on its own timer, far faster than actuation.TICK_MS (250
# ms). At 250 ms a pulse would advance 50 units per frame -- almost a whole
# pattern period -- and read as a jitter with an ambiguous direction rather than
# as travel. 50 ms advances it 10 units, comfortably under a fifth of a period,
# which is what makes the motion continuous. This timer NEVER re-solves the flow
# graph; it only nudges dash offsets on pipes _repaint_flow already resolved.
_PULSE_MS = 50
_PULSE_STEP = _PULSE_SPEED * (_PULSE_MS / 1000.0) / _FLOW_WIDTH   # in pen widths

# Inset of the overlaid corner widget from the view's top-left, in pixels.
_CORNER_MARGIN = 6

# Offsets tried, in order, when a button collides with one already placed.
# (0, 0) first so an uncrowded button never moves at all; then straight up and
# down, which is where the free space usually is on a drawing whose runs are
# mostly horizontal, before sideways and diagonal.
_NUDGES = [
    (0.0, 0.0),
    (0.0, -70.0), (0.0, 70.0),
    (0.0, -120.0), (0.0, 120.0),
    (-110.0, 0.0), (110.0, 0.0),
    (-110.0, -80.0), (110.0, -80.0),
    (-110.0, 80.0), (110.0, 80.0),
]

# Z order: chips sit under everything, so symbol ink stays legible on top of a
# saturated state color and clicks still land on the chip.
_Z_CHIP = 0
_Z_PIPE = 1
_Z_MARK = 2      # valve bodies, drawn over the pipe run they sit in
_Z_SYMBOL = 3
_Z_TEXT = 4


class _ClickablePath(QGraphicsPathItem):
    """A path that toggles one component when clicked.

    Used for both halves of an actuator: the labelled chip (filled) and the
    valve mark on the pipe itself (stroked). Both carry the same state color
    and both actuate, so it does not matter which one the operator hits.
    """

    def __init__(self, label, on_click, z, parent=None):
        super().__init__(parent)
        self._label = label
        self._on_click = on_click
        self.setZValue(z)
        self.setPen(QPen(Qt.NoPen))
        self.setCursor(Qt.PointingHandCursor)

    @property
    def label(self):
        return self._label

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._on_click(self._label)
            event.accept()
            return
        super().mousePressEvent(event)


class SchematicView(QGraphicsView):
    """A FIXED view of the whole drawing. No zoom, no pan, no scrollbars.

    The operator asked for a fixed view, and for a wall-mounted control surface
    that is the right call: a panel that can be scrolled or zoomed can be left
    showing a corner of one pipe, and the next person to walk up has no way to
    know they are looking at part of the rig rather than all of it. Always
    fitting the whole drawing means what is on screen is always the whole
    plumbing picture.

    Interaction is therefore limited to clicking a control. The wheel is
    swallowed rather than ignored so it cannot be handed up to a parent scroll
    area and move the view indirectly.
    """

    def __init__(self, scene, parent=None):
        super().__init__(scene, parent)
        self.setRenderHint(QPainter.Antialiasing, True)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QGraphicsView.NoFrame)

    def fit(self):
        """Scale the whole drawing into view.

        A degenerate viewport (before the first layout pass) is not fittable --
        fitInView against a zero-sized viewport quietly produces a meaningless
        transform rather than failing, which once shrank the entire P&ID to a
        speck in the middle of the panel. So it is refused outright.
        """
        rect = self.scene().itemsBoundingRect()
        viewport = self.viewport()
        if rect.isEmpty() or viewport.width() <= 0 or viewport.height() <= 0:
            return
        self.fitInView(rect, Qt.KeepAspectRatio)

    def showEvent(self, event):
        super().showEvent(event)
        self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def wheelEvent(self, event):
        event.accept()      # fixed view: never zoom, never scroll


class SchematicControlPanel(QGroupBox):
    """The P&ID as a live, clickable control surface.

    Exposes the same lock()/unlock() contract as the button-grid panel, since
    main_window locks every manual surface for the duration of an automated run.
    """

    def __init__(self, hardware, log_fn=None, parent=None, ignition=None,
                 controller=None, pnid_path=None, corner_widget=None):
        """`corner_widget` is pinned to the panel's top-left, above the drawing.

        It exists because the ignition group (HVPS, IGT_IGB) is electrical and
        has no symbol on a plumbing P&ID, yet still has to be reachable from
        the Control Center. Passing it in rather than building it here keeps
        this panel from needing to know what ignition is -- it just hosts
        whatever the window hands it.
        """
        super().__init__("Manual Control Panel", parent)
        self._hw = hardware
        self._log = log_fn or (lambda m: None)
        # A caller may share one controller across several views so they agree
        # by construction; otherwise this panel owns its own.
        self._controller = controller or actuation.ActuationController(
            hardware, log_fn=self._log, parent=self, ignition=ignition)
        self._controller.changed.connect(self._repaint_states)

        self._chips: dict[str, _ClickablePath] = {}
        self._marks: dict[str, _ClickablePath] = {}
        self._pipe_items: dict[str, object] = {}
        self._tag_items: dict[str, QGraphicsSimpleTextItem] = {}

        self._pnid = pnid_scene.load(pnid_path)
        self._bound = pnid_scene.bind_actuators(self._pnid, hardware, log_fn=self._log)
        # Topology is static; only the valve states change, so this is built once.
        self._flow = pnid_flow.FlowNetwork(self._pnid)
        self._flow_state = pnid_flow.FlowState()

        # Direction-of-flow pulses. `_pulsing` is the pipes _repaint_flow last
        # resolved a direction for (pipe id -> True if gas runs along the
        # stroke's own point order); `_pulse_phase` is how far the dash pattern
        # has travelled, shared by every pulsing pipe because they all move at
        # the same speed -- direction is applied as a SIGN on the offset, so one
        # scalar drives the whole drawing.
        self._pulsing: dict[str, bool] = {}
        self._pulse_phase = 0.0
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(_PULSE_MS)
        self._pulse_timer.timeout.connect(self._advance_pulses)

        root = QVBoxLayout(self)
        self._scene = QGraphicsScene(self)
        self._build_scene()
        self._view = SchematicView(self._scene, self)
        root.addWidget(self._view, stretch=1)

        # The corner widget OVERLAYS the view rather than taking a row above
        # it. The drawing is about 1.9:1, so fitted into a tall column it
        # letterboxes and leaves its own top-left corner empty -- putting the
        # controls there costs the schematic no height at all, where a row
        # would have pushed it down and shrunk it. The view is fixed (no zoom,
        # no pan), so an overlay at a fixed offset can never drift off the
        # thing it is sitting on.
        self._corner_widget = corner_widget
        if corner_widget is not None:
            corner_widget.setParent(self._view)
            corner_widget.setStyleSheet(
                "QGroupBox { border: 0; margin: 0; padding: 0; }")
            # An overlay has no layout managing it, so it must size itself.
            # That only works because the embedded panel pins itself to a single
            # column (ManualControlPanel(chrome=False)); a box that picks its
            # column count from its own width has no stable answer here, since
            # its width is whatever it asks for.
            corner_widget.adjustSize()
            corner_widget.move(_CORNER_MARGIN, _CORNER_MARGIN)
            corner_widget.raise_()

        self._repaint_states()

    # -- construction --------------------------------------------------------
    @staticmethod
    def _ink_pen(width):
        """Pen for plumbing that is NOT on a state chip.

        Resolved from the palette's own text color rather than a fixed hex, so
        the drawing inverts with the theme: near-black ink on a light palette,
        near-white on a dark one. Symbol ink that sits ON a state chip must NOT
        use this -- see _add_component.
        """
        application = QApplication.instance()
        color = (application.palette().color(QPalette.WindowText)
                 if application else QColor(Qt.black))
        pen = QPen(color, width)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        return pen

    @staticmethod
    def _stroke_path(stroke):
        path = QPainterPath()
        points = stroke.points
        path.moveTo(*points[0])
        for x, y in points[1:]:
            path.lineTo(x, y)
        return path

    def _build_scene(self):
        pipe_pen = self._ink_pen(_PIPE_WIDTH)
        for pipe in self._pnid.pipes:
            item = self._scene.addPath(self._stroke_path(pipe.stroke), pipe_pen)
            item.setZValue(_Z_PIPE)
            item.setAcceptedMouseButtons(Qt.NoButton)
            self._pipe_items[pipe.id] = item

        for component in self._pnid.components:
            self._add_component(component)
        self._separate_overlapping_buttons()

    def _separate_overlapping_buttons(self):
        """Nudge apart the few buttons the drawing places too close to coexist.

        Inline placement inherits the drawing's crowding: MPIV and MP32 sit 100
        units apart on the same run and GIV/MP31 about 85, so at a readable
        label size their buttons collide -- MPIV/MP32 overlapped into an
        unreadable "MPIVIP32".

        Displacing the label is safe in a way it would not have been before the
        valve mark existed: the mark stays inline on the pipe, in the state
        color, so the valve's true position and state are never what moved. A
        leader line ties a displaced button back to its valve.

        Deliberately greedy and deterministic rather than a real layout solver
        -- it has two collisions to resolve, and a stable result matters more
        than an optimal one. Buttons are placed in reading order; each one that
        collides tries the nearest free slot and keeps its inline position if
        nothing collides at all.
        """
        placed: list[QRectF] = []
        for label in sorted(self._chips,
                            key=lambda t: (self._bound[t].y, self._bound[t].x)):
            chip = self._chips[label]
            rect = chip.sceneBoundingRect()
            offset = self._free_offset(rect, placed)
            if offset is not None and not offset.isNull():
                chip.setPos(chip.pos() + offset)
                self._tag_items[label].setPos(self._tag_items[label].pos() + offset)
                self._add_leader(self._bound[label], chip)
            placed.append(chip.sceneBoundingRect())

    @staticmethod
    def _free_offset(rect, placed):
        """First offset from _NUDGES that clears everything already placed."""
        for dx, dy in _NUDGES:
            candidate = rect.translated(dx, dy)
            if all(not candidate.intersects(other) for other in placed):
                return QPointF(dx, dy)
        return None

    def _add_leader(self, component, chip):
        """Thin line tying a displaced button back to the valve it controls."""
        center = chip.sceneBoundingRect().center()
        path = QPainterPath()
        path.moveTo(component.x, component.y)
        path.lineTo(center.x(), center.y())
        item = self._scene.addPath(path, self._ink_pen(_LEADER_WIDTH))
        item.setZValue(_Z_PIPE)
        item.setAcceptedMouseButtons(Qt.NoButton)

    def _add_component(self, component):
        if component.tag in self._bound:
            self._add_actuator(component)
        else:
            self._add_passive(component)

    def _add_actuator(self, component):
        """An actuator is drawn as a labelled button sitting on its pipe.

        The valve SYMBOL is deliberately not drawn. On a control surface the
        operator is reading and aiming at the label -- "GIV", "MFGV", "VP" --
        and the P&ID glyph underneath it only competed for the same space,
        forcing the text small enough to be hard to read at fit-to-window zoom.
        The button sits INLINE, centered on the component's own position in
        the drawing, not at the editor's tagOffset. The offset exists to place
        a caption beside a symbol; with the symbol gone it only pushed the
        button off the pipe and left a visible hole where the valve used to
        be. Centering on the component puts the button in that hole, which is
        both where the valve is and where the operator looks for it.

        The cost is that inline placement inherits the drawing's own crowding:
        MPIV/MP32 sit 100 units apart and GIV/MP31 about 85, so at a label size
        big enough to read across the panel those two pairs touch. Padding is
        kept tight to limit it. Overlap is cosmetic rather than dangerous --
        each button only ever toggles its own component, and both it and the
        valve mark on the pipe actuate -- but if it grates, the fixes are
        _ACTUATOR_TAG_POINT_SIZE or moving those components apart in OpnPnID.
        """
        # Ink is the chip's own, never the palette's: the chip background is a
        # fixed state color, so palette-derived text can vanish on it entirely
        # under a dark theme (see actuation.COLORS).
        ink = QColor(actuation.COLORS[State.OFF][1])
        label = self._add_text(component.tag, component.x, component.y,
                               _ACTUATOR_TAG_POINT_SIZE, ink, center=True)
        self._tag_items[component.tag] = label

        chip = _ClickablePath(component.tag, self._on_chip_clicked, _Z_CHIP)
        chip.setPath(self._chip_path(label.sceneBoundingRect()))
        chip.setToolTip(self._tooltip(component.tag))
        self._scene.addItem(chip)
        self._chips[component.tag] = chip

        mark = self._valve_mark(component)
        if mark is not None:
            self._scene.addItem(mark)
            self._marks[component.tag] = mark

    def _valve_mark(self, component):
        """The valve's body, drawn on the pipe run it actually sits in.

        Dropping the P&ID symbol left a HOLE: pipes are drawn up to a symbol's
        ports, and the symbol was what bridged them, so without it the run
        visibly breaks at every valve (most obviously around the chamber).
        Joining each port through the component origin closes that gap and
        handles 3-way valves for free -- three ports meeting at the origin draw
        the Y junction that MP31/MP32 actually are.

        Painting it in the STATE color rather than plain ink then does real
        work: the operator sees open/closed at the place in the plumbing where
        it matters, not only on a label that may sit some distance away
        (MP32's is +144 units off). It is clickable for the same reason -- the
        valve on the pipe is a perfectly natural thing to aim at.
        """
        ports = list(component.ports.values())
        if len(ports) < 2:
            return None
        path = QPainterPath()
        for x, y in ports:
            path.moveTo(component.x, component.y)
            path.lineTo(x, y)
        mark = _ClickablePath(component.tag, self._on_chip_clicked, _Z_MARK)
        mark.setPath(path)
        mark.setToolTip(self._tooltip(component.tag))
        return mark

    def _add_passive(self, component):
        """Inert plumbing: drawn as the P&ID draws it, in palette-aware ink."""
        symbol_pen = self._ink_pen(_SYMBOL_WIDTH)
        for stroke in component.strokes:
            item = self._scene.addPath(self._stroke_path(stroke), symbol_pen)
            item.setZValue(_Z_SYMBOL)
            item.setAcceptedMouseButtons(Qt.NoButton)

        if component.glyph:
            self._add_text(component.glyph, component.x, component.y, _GLYPH_POINT_SIZE,
                           symbol_pen.color(), center=True)
        if component.tag:
            self._add_text(component.tag, component.tag_x, component.tag_y,
                           _TAG_POINT_SIZE, QColor(theme.accent()), center=True)

    def _add_text(self, text, x, y, point_size, color, *, center=False):
        item = QGraphicsSimpleTextItem(text)
        font = QFont()
        font.setPointSize(point_size)
        item.setFont(font)
        item.setBrush(QBrush(color))
        rect = item.boundingRect()
        item.setPos(x - rect.width() / 2 if center else x, y - rect.height() / 2)
        item.setZValue(_Z_TEXT)
        item.setAcceptedMouseButtons(Qt.NoButton)
        self._scene.addItem(item)
        return item

    @staticmethod
    def _chip_path(label_rect):
        """Rounded rect around an actuator's label, padded and floored.

        Sized to the TEXT so a long tag like HFGV is never clipped and a short
        one like MP still gets a comfortable click target, then re-centered on
        the label so growing to the floor size does not shift it off its pipe.
        """
        rect = label_rect.adjusted(-_CHIP_PADDING, -_CHIP_PADDING,
                                   _CHIP_PADDING, _CHIP_PADDING)
        if rect.width() < _MIN_CHIP_SIZE or rect.height() < _MIN_CHIP_SIZE:
            center = rect.center()
            rect.setWidth(max(rect.width(), _MIN_CHIP_SIZE))
            rect.setHeight(max(rect.height(), _MIN_CHIP_SIZE))
            rect.moveCenter(center)
        path = QPainterPath()
        path.addRoundedRect(rect, _CHIP_RADIUS, _CHIP_RADIUS)
        return path

    def _tooltip(self, label):
        component = self._hw[label]
        relay = getattr(component, "relay_num", None)
        relay_text = f"relay {relay}" if relay is not None else "no relay"
        description = getattr(component, "description", "") or ""
        return f"{label} ({relay_text})\n{description}".strip()

    # -- interaction ---------------------------------------------------------
    def _on_chip_clicked(self, label):
        self._controller.toggle(label)

    # -- live state ----------------------------------------------------------
    def _repaint_states(self):
        self._repaint_flow()
        flash_on = self._controller.flash_on
        for label, chip in self._chips.items():
            state = self._controller.state_of(label)
            background, _ink = actuation.colors_for(state, flash_on)
            color = QColor(background)
            status = (self._hw[label].state_label if self._controller.is_configured(label)
                      else "No assigned relay — configure in the Relay Map")
            tooltip = f"{self._tooltip(label)}\n{status}"
            chip.setBrush(QBrush(color))
            chip.setToolTip(tooltip)
            # The valve body on the pipe carries the same color as its button,
            # so a run reads open/closed without hunting for the label.
            mark = self._marks.get(label)
            if mark is not None:
                pen = QPen(color, _MARK_WIDTH)
                pen.setCapStyle(Qt.RoundCap)
                pen.setJoinStyle(Qt.RoundJoin)
                mark.setPen(pen)
                mark.setToolTip(tooltip)

    def _repaint_flow(self):
        """Recolor pipes that are currently on a source-to-sink path.

        Solved fresh each tick from live valve states -- the graph is ~49
        segments, so this is far cheaper than trying to invalidate it
        incrementally, and it cannot go stale.

        Flow is drawn on PIPES only, never on the valve buttons, because the two
        are different claims. A button paints the state machine's answer about
        ONE component: what it was commanded to, and how sure we are of that. A
        pipe paints the SOLVER's answer about a whole route. Collapsing them
        into one color would quietly turn "open" into "flowing", which is the
        misreading most worth preventing here -- an open valve with both ends
        shut carries nothing.

        Whether a pipe can actually disagree with the button sitting on it is
        gui/pnid_flow.py's business, not this file's: this method paints
        whatever solve() returns, and that module decides what "passable" means.
        Its rule is travel-aware -- a valve counts as passable only once its
        opening travel has elapsed, and keeps counting until its closing travel
        has -- so a run genuinely stays dark through a motor valve's ~15 s swing
        while that valve's button is already flashing toward green. Read
        pnid_flow's docstring before relying on that; it is a property of the
        solver, not something drawing pipes in a second color earns for free,
        and it is paid for by re-solving against live component state on every
        250 ms tick.

        DIRECTION is applied here as pen dashes rather than as separate arrow
        items: a dashed QPen costs one setPen per pipe and reuses the
        QGraphicsPathItem that is already on the scene, where arrowheads would
        mean building and tearing down geometry every time a valve moved.
        """
        self._flow_state = self._flow.solve(self._hw)
        flowing = self._flow_state.pipes
        # Read defensively. Older FlowStates have no such field at all, and even
        # where they do it deliberately OMITS pipes whose direction is not
        # determinable -- both ends equivalent, or a recirculating loop with no
        # net direction. Missing is not an error and is not a reason to guess;
        # it falls through to the solid pen below, which is the permanently
        # correct rendering for those pipes.
        directions = getattr(self._flow_state, "pipe_directions", None) or {}
        self._pulsing = {pipe_id: directions[pipe_id]
                         for pipe_id in flowing if pipe_id in directions}

        base_pen = self._ink_pen(_PIPE_WIDTH)
        solid_flow = self._flow_pen()
        for pipe_id, item in self._pipe_items.items():
            if pipe_id not in flowing:
                item.setPen(base_pen)
            elif pipe_id in self._pulsing:
                item.setPen(self._flow_pen(self._pulsing[pipe_id]))
            else:
                item.setPen(solid_flow)
        self._sync_pulse_timer()

    def _flow_pen(self, forward=None):
        """The cyan flow pen: solid for `forward=None`, else dashed and phased.

        `forward` is pnid_flow's own convention -- True when gas runs from the
        pipe's start_id toward its end_id, which is the order the stroke's
        points are already in, so no geometry has to be reversed to draw the
        pulse backwards. Only the SIGN of the dash offset changes.

        The sign was measured, not assumed: raising dashOffset shifts the
        pattern toward the path's START, so a pipe flowing start -> end needs a
        DECREASING (negative) offset to make its dashes travel toward the end.
        Getting this backwards is the one failure mode that would be worse than
        drawing nothing, which is why check_flow_animation.py re-measures it
        from rendered pixels rather than trusting this comment.

        Flat caps, unlike the solid pen's round ones: a round cap adds half a
        pen width of ink to EACH end of EVERY dash, so at a 3:3 pattern it eats
        a third of every gap, and at fit-to-window scale the pulses smear back
        into a solid line.
        """
        pen = QPen(QColor(actuation.FLOW), _FLOW_WIDTH)
        pen.setJoinStyle(Qt.RoundJoin)
        if forward is None:
            pen.setCapStyle(Qt.RoundCap)
            return pen
        pen.setCapStyle(Qt.FlatCap)
        pen.setDashPattern([_PULSE_DASH, _PULSE_GAP])
        pen.setDashOffset(-self._pulse_phase if forward else self._pulse_phase)
        return pen

    def _advance_pulses(self):
        """Animation tick: nudge the dash phase. Deliberately does NOT re-solve.

        Solving is _repaint_flow's job, on the controller's 250 ms tick. This
        runs five times as often and must stay proportionally cheap, so it
        touches only the handful of pipes already known to be pulsing.

        The phase wraps at one dash period rather than growing without bound.
        A panel left up for a shift would otherwise accumulate a phase in the
        hundreds of thousands, where float spacing starts to swallow a 1.1-unit
        step and the animation would visibly stutter and then stop.
        """
        self._pulse_phase = (self._pulse_phase + _PULSE_STEP) % _PULSE_PERIOD
        for pipe_id, forward in self._pulsing.items():
            self._pipe_items[pipe_id].setPen(self._flow_pen(forward))

    def _sync_pulse_timer(self):
        """Run the animation only when it has something to say and someone to say it to.

        Two gates, both of which really happen: nothing is flowing (the resting
        state of an idle rig, which is most of the time), and the panel is not
        on screen (main_window puts it in a tab). Either way an unstopped timer
        would repaint the scene 20 times a second forever for no one.
        """
        wanted = bool(self._pulsing) and self.isVisible()
        if wanted and not self._pulse_timer.isActive():
            self._pulse_timer.start()
        elif not wanted and self._pulse_timer.isActive():
            self._pulse_timer.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_pulse_timer()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_pulse_timer()

    # -- lock / unlock -------------------------------------------------------
    def lock(self, reason="automation running"):
        self._controller.lock(reason)
        for item in (*self._chips.values(), *self._marks.values()):
            item.setCursor(Qt.ArrowCursor)
        self.setTitle(f"Manual Control Panel  (LOCKED - {reason})")

    def unlock(self):
        self._controller.unlock()
        for item in (*self._chips.values(), *self._marks.values()):
            item.setCursor(Qt.PointingHandCursor)
        self.setTitle("Manual Control Panel")
