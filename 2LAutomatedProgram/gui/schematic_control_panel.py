"""Manual Control Panel, drawn as the rig's actual P&ID.

This is the schematic the placeholder in gui/schematic_layout.py was always
waiting for. Every valve, pump and pipe on screen comes out of
config/Automated2L.pnid.json (decoded by gui/pnid_scene.py), which is exported
straight from the operator's own OpnPnID editor. Nothing is traced or
hand-placed: re-export after a plumbing change and the panel follows, because
there are no coordinates in this file at all.

WHAT IS CLICKABLE. The 23 relay-backed actuators, identified by drawing
category rather than by a hardcoded list (pnid_scene.ACTUATOR_CATEGORIES), and
bound to config/components.yaml by exact tag equality. Each gets a colored
"chip" behind its symbol -- the symbol itself stays line art so it is still
readable as a P&ID, and the chip carries the state color and the click target.
Passive plumbing (the hand BV/NV valves, check valves, gas inlets, the HF
scrubber) is drawn in plain ink and is inert.

The chip, not the symbol strokes, is what receives clicks: strokes, glyphs and
tags are all setAcceptedMouseButtons(NoButton) so a click anywhere on a symbol
lands on the chip underneath regardless of where the ink happens to fall.

STATE AND COLOR are not decided here. gui/actuation.py owns the state machine
and the palette, shared with the button-grid panel, so the two views cannot
disagree about what a given yellow means. Read that module's docstring for the
rules -- particularly solid yellow ("unconfirmed") versus flashing yellow
("moving"), which is the distinction an operator's safety actually rests on.

CLICKING ACTUATES IMMEDIATELY, with no confirmation step -- the same semantics
as the button grid, including reversing a valve mid-travel. That is a
deliberate choice carried over from the panel this replaces, so that muscle
memory transfers; the schematic is a different picture of the same controls,
not a different control scheme.

WHAT IS NOT HERE. The drawing is plumbing, so the `ignition` group (HVPS,
IGT_IGB, DPT) has no symbol on it and cannot be shown. Those controls are NOT
dropped: main_window pairs this panel with a compact
ManualControlPanel(groups=["ignition"]) strip so nothing that used to be
reachable in the Control Center stops being reachable. If you add a component
to components.yaml that has no symbol in the drawing, bind_actuators() logs it
loudly rather than letting it vanish.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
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
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui import actuation, pnid_scene, theme
from gui.actuation import State

# Drawing-unit widths. The scene is ~2900 x 1520 units, so these are chosen to
# read at fit-to-window zoom rather than to match the PDF export exactly.
_PIPE_WIDTH = 4.0
_SYMBOL_WIDTH = 4.0
_CHIP_PADDING = 14.0     # how far the state chip extends past the symbol ink
_CHIP_RADIUS = 10.0
_TAG_POINT_SIZE = 22
_GLYPH_POINT_SIZE = 20

# Z order: chips sit under everything, so symbol ink stays legible on top of a
# saturated state color and clicks still land on the chip.
_Z_CHIP = 0
_Z_PIPE = 1
_Z_SYMBOL = 2
_Z_TEXT = 3

_ZOOM_STEP = 1.15
_MIN_SCALE = 0.05
_MAX_SCALE = 8.0


class _ActuatorChip(QGraphicsPathItem):
    """The clickable, state-colored patch behind one actuator symbol."""

    def __init__(self, label, on_click, parent=None):
        super().__init__(parent)
        self._label = label
        self._on_click = on_click
        self.setZValue(_Z_CHIP)
        self.setPen(QPen(Qt.NoPen))
        self.setCursor(Qt.PointingHandCursor)
        self.setAcceptHoverEvents(True)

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
    """Zoom/pan view that fits the whole drawing by default.

    The drawing is far wider than any tab, so the default has to be
    fit-to-window or the operator opens the panel onto a corner of a pipe.
    Wheel zooms about the cursor; dragging pans; "Fit" restores.
    """

    def __init__(self, scene, parent=None):
        super().__init__(scene, parent)
        self.setRenderHint(QPainter.Antialiasing, True)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._fitted = False

    def fit(self):
        rect = self.scene().itemsBoundingRect()
        if not rect.isEmpty():
            self.fitInView(rect, Qt.KeepAspectRatio)
        self._fitted = True

    def showEvent(self, event):
        super().showEvent(event)
        if not self._fitted:
            self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Re-fit only while the operator has not zoomed themselves; once they
        # have, a window resize must not throw away their chosen view.
        if self._fitted and self._is_at_fit_scale():
            self.fit()

    def _is_at_fit_scale(self):
        rect = self.scene().itemsBoundingRect()
        if rect.isEmpty() or self.viewport().width() == 0:
            return True
        current = self.transform().m11()
        target = min(self.viewport().width() / rect.width(),
                     self.viewport().height() / rect.height())
        return abs(current - target) < target * 0.01

    def wheelEvent(self, event):
        factor = _ZOOM_STEP if event.angleDelta().y() > 0 else 1 / _ZOOM_STEP
        scale = self.transform().m11() * factor
        if _MIN_SCALE <= scale <= _MAX_SCALE:
            self.scale(factor, factor)
        event.accept()


class SchematicControlPanel(QGroupBox):
    """The P&ID as a live, clickable control surface.

    Exposes the same lock()/unlock() contract as the button-grid panel, since
    main_window locks every manual surface for the duration of an automated run.
    """

    def __init__(self, hardware, log_fn=None, parent=None, ignition=None,
                 controller=None, pnid_path=None):
        super().__init__("Manual Control Panel", parent)
        self._hw = hardware
        self._log = log_fn or (lambda m: None)
        # A caller may share one controller across several views so they agree
        # by construction; otherwise this panel owns its own.
        self._controller = controller or actuation.ActuationController(
            hardware, log_fn=self._log, parent=self, ignition=ignition)
        self._controller.changed.connect(self._repaint_states)

        self._chips: dict[str, _ActuatorChip] = {}
        self._tag_items: dict[str, QGraphicsSimpleTextItem] = {}

        self._pnid = pnid_scene.load(pnid_path)
        self._bound = pnid_scene.bind_actuators(self._pnid, hardware, log_fn=self._log)

        root = QVBoxLayout(self)
        root.addLayout(self._build_toolbar())

        self._scene = QGraphicsScene(self)
        self._build_scene()
        self._view = SchematicView(self._scene, self)
        root.addWidget(self._view, stretch=1)

        self._repaint_states()

    # -- construction --------------------------------------------------------
    def _build_toolbar(self):
        row = QHBoxLayout()
        self._status = QLabel("")
        self._status.setStyleSheet(f"color: {theme.hint()}; font-style: italic;")
        row.addWidget(self._status, stretch=1)
        for text, slot in (("Fit", lambda: self._view.fit()),
                           ("Zoom in", lambda: self._view.scale(_ZOOM_STEP, _ZOOM_STEP)),
                           ("Zoom out", lambda: self._view.scale(1 / _ZOOM_STEP, 1 / _ZOOM_STEP))):
            button = QPushButton(text)
            button.clicked.connect(slot)
            row.addWidget(button)
        return row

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

        for component in self._pnid.components:
            self._add_component(component)

    def _add_component(self, component):
        interactive = component.tag in self._bound
        # Symbol ink sits ON the state chip for actuators, so it must use the
        # chip's explicit ink color rather than the palette (see actuation.COLORS).
        if interactive:
            symbol_pen = QPen(QColor(actuation.COLORS[State.OFF][1]), _SYMBOL_WIDTH)
            symbol_pen.setCapStyle(Qt.RoundCap)
            symbol_pen.setJoinStyle(Qt.RoundJoin)
        else:
            symbol_pen = self._ink_pen(_SYMBOL_WIDTH)

        if interactive:
            chip = _ActuatorChip(component.tag, self._on_chip_clicked)
            chip.setPath(self._chip_path(component))
            chip.setToolTip(self._tooltip(component.tag))
            self._scene.addItem(chip)
            self._chips[component.tag] = chip

        for stroke in component.strokes:
            item = self._scene.addPath(self._stroke_path(stroke), symbol_pen)
            item.setZValue(_Z_SYMBOL)
            item.setAcceptedMouseButtons(Qt.NoButton)

        if component.glyph:
            self._add_text(component.glyph, component.x, component.y, _GLYPH_POINT_SIZE,
                           symbol_pen.color(), center=True)
        if component.tag:
            color = QColor(theme.accent())
            item = self._add_text(component.tag, component.tag_x, component.tag_y,
                                  _TAG_POINT_SIZE, color, center=True)
            if interactive:
                self._tag_items[component.tag] = item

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
    def _chip_path(component):
        min_x, min_y, max_x, max_y = component.bounds()
        rect = QRectF(min_x - _CHIP_PADDING, min_y - _CHIP_PADDING,
                      (max_x - min_x) + 2 * _CHIP_PADDING,
                      (max_y - min_y) + 2 * _CHIP_PADDING)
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
        flash_on = self._controller.flash_on
        for label, chip in self._chips.items():
            state = self._controller.state_of(label)
            background, _ink = actuation.colors_for(state, flash_on)
            chip.setBrush(QBrush(QColor(background)))
            chip.setToolTip(f"{self._tooltip(label)}\n{self._hw[label].state_label}")
        self._status.setText(self._status_text())

    def _status_text(self):
        if self._controller.locked:
            return "LOCKED - automation running. Scroll to zoom, drag to pan."
        return (f"{len(self._chips)} controls - click a valve or pump to toggle it. "
                "Scroll to zoom, drag to pan.")

    # -- lock / unlock -------------------------------------------------------
    def lock(self, reason="automation running"):
        self._controller.lock(reason)
        for chip in self._chips.values():
            chip.setCursor(Qt.ArrowCursor)
        self.setTitle(f"Manual Control Panel  (LOCKED - {reason})")

    def unlock(self):
        self._controller.unlock()
        for chip in self._chips.values():
            chip.setCursor(Qt.PointingHandCursor)
        self.setTitle("Manual Control Panel")
