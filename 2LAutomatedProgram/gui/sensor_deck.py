"""SensorDeck: pick any subset of gauges; the panel splits between them.

Replaces the old fixed pair of "one selectable readout" (Control Center) and
"all four full-size panels" (Sensors tab). Neither was right during a run: one
gauge hides the cross-check between gauges, four full-size panels crowd out the
Job Queue and Manual Control.

Here every gauge has a toggle. The selected ones share the display area, and
the type scales to how many are showing -- one selected fills the panel at
large type, four split into a 2x2 of smaller tiles. So the same widget covers
"watch the Mensor closely while dosing" and "watch everything at once".

Only SELECTED gauges are polled. Deselecting a gauge stops reading it, which
matters for the real hardware: each gauge read is a serial round-trip or a
camera frame, and the DPT read touches the same DAQ channel the ignition
capture needs.
"""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from gui import theme

_POLL_SEC = 1.0

# Semantic states for the big value readout, resolved to an actual colour at
# stylesheet-build time (see _state_color) rather than stored as a literal hex
# -- "black" was hardcoded here for the normal-reading case, which is invisible
# on a dark palette. NORMAL now means "inherit the palette's default text
# colour" (no color: rule at all), which is correct in either theme by
# construction rather than by picking the right hex ourselves.
_STATE_IDLE = "idle"
_STATE_NORMAL = "normal"
_STATE_WARN = "warn"
_STATE_ERROR = "error"


def _state_color(state):
    if state == _STATE_IDLE:
        return theme.hint()
    if state == _STATE_WARN:
        return theme.warning()
    if state == _STATE_ERROR:
        return theme.error()
    return None   # normal: inherit the palette's default text colour

# (key, button text, tile title, decimals). The three hub gauges plus the DPT,
# which is not a hub gauge -- see hardware/dpt.py.
_GAUGES = [
    ("mensor", "Mensor", "Mensor CPT6100", 3),
    ("baritron", "Baratron", "Baratron", 1),
    ("omega", "OMEGA", "OMEGA", 2),
    ("dpt", "DPT", "DPT (dynamic)", 2),
]

_DEFAULT_SELECTION = ("mensor",)

# Type sizes by how many tiles are showing: fewer tiles, bigger numbers.
_VALUE_PT = {1: 40, 2: 30, 3: 24, 4: 22}
_LABEL_PT = {1: 14, 2: 12, 3: 11, 4: 11}

#: Compact decks shrink every tile by this factor. Used in the Control Center,
#: where the deck shares a narrow column under the Job Queue rather than owning
#: a column of its own. Every gauge is still shown -- only the type gets
#: smaller -- because dropping tiles would mean re-selecting a gauge to read it.
_COMPACT_SCALE = 0.62
_COMPACT_MIN_VALUE_PT = 15
_COMPACT_MIN_LABEL_PT = 8


class _SensorTile(QGroupBox):
    """One gauge's readout. Font scales with how many tiles share the deck."""

    def __init__(self, key, title, decimals, parent=None):
        super().__init__(title, parent)
        self.key = key
        self._decimals = decimals
        self._last_value = None
        self._last_time = None
        # Value/time at the start of the current run of unchanged readings --
        # lets a drift too slow for the sensor's resolution to register between
        # consecutive polls (e.g. a vacuum hold ticking up 0.1 Torr only once
        # every ~30s) still show up as a rate, instead of the instantaneous
        # line reading 0 for 29 polls then spiking on the 30th.
        self._window_start_value = None
        self._window_start_time = None
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(2)

        # DPT-only: it reads pressure CHANGE relative to a settable zero point,
        # not absolute pressure like the SPT gauges (Mensor/Baratron/OMEGA) --
        # say so right under the title so the two are never read the same way.
        if key == "dpt":
            subtitle = QLabel("relative to zero point (Δ) — not absolute pressure")
            subtitle.setAlignment(Qt.AlignCenter)
            subtitle.setWordWrap(True)
            subtitle.setStyleSheet(f"color: {theme.hint()}; font-style: italic; font-size: 10px;")
            layout.addWidget(subtitle)

        self.value_label = QLabel("--")
        self.value_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.value_label, stretch=1)

        # Average rate since the reading last actually changed -- shown above
        # the instantaneous rates since it's the useful number precisely when
        # they're not (a held-steady reading with sub-resolution drift).
        self.avg_rate_label = QLabel("")
        self.avg_rate_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.avg_rate_label)

        self.rate_label = QLabel("")
        self.rate_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.rate_label)

        # Same instantaneous slope as rate_label, rescaled to Torr/hour.
        self.rate_hr_label = QLabel("")
        self.rate_hr_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.rate_hr_label)

        self.status_label = QLabel("Idle")
        self.status_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.status_label)

        # DPT-only: it is AC-coupled, so its number is meaningless without a
        # recent zero -- the button belongs next to the reading, not elsewhere.
        # Trigger starts an adaptive capture (4 kHz, stops once the pressure
        # rise settles) independent of the ignition procedure, e.g. for bench
        # testing the sensor or recording a manually-fired event.
        self.zero_btn = None
        self.trigger_btn = None
        if key == "dpt":
            row = QHBoxLayout()
            row.addStretch(1)
            self.zero_btn = QPushButton("Zero")
            self.zero_btn.setToolTip("Capture the current output as the zero reference.")
            row.addWidget(self.zero_btn)
            self.trigger_btn = QPushButton("Trigger")
            self.trigger_btn.setToolTip(
                "Start a capture now: records at 4 kHz and stops automatically once "
                "the pressure rise flattens out, then saves it to data/dpt/.")
            row.addWidget(self.trigger_btn)
            row.addStretch(1)
            layout.addLayout(row)

        self.set_scale(1)

    def set_scale(self, tile_count, compact=False):
        v = _VALUE_PT.get(tile_count, 20)
        s = _LABEL_PT.get(tile_count, 10)
        if compact:
            v = max(_COMPACT_MIN_VALUE_PT, int(v * _COMPACT_SCALE))
            s = max(_COMPACT_MIN_LABEL_PT, int(s * _COMPACT_SCALE))
        self._value_pt = v
        self._apply_value_style()
        self.avg_rate_label.setStyleSheet(f"font-size: {s}px; color: {theme.hint()};")
        self.rate_label.setStyleSheet(f"font-size: {s}px; color: {theme.hint()};")
        self.rate_hr_label.setStyleSheet(f"font-size: {s}px; color: {theme.hint()};")
        self.status_label.setStyleSheet(f"font-size: {s}px; color: {theme.hint()};")

    _value_state = _STATE_IDLE

    def _set_value_state(self, state):
        self._value_state = state
        self._apply_value_style()

    def _apply_value_style(self):
        rule = f"font-size: {self._value_pt}px; font-weight: bold;"
        color = _state_color(self._value_state)
        if color:
            rule += f" color: {color};"
        self.value_label.setStyleSheet(rule)

    # -- updates -------------------------------------------------------------
    def show_busy(self, message):
        self.value_label.setText("capturing…")
        self._set_value_state(_STATE_WARN)
        self.avg_rate_label.setText("")
        self.rate_label.setText("")
        self.rate_hr_label.setText("")
        self.status_label.setText(message)

    def show_value(self, value, *, unit="Torr", signed=False, note=""):
        if value is None:
            self.value_label.setText(f"-- {unit}")
            self._set_value_state(_STATE_ERROR)
            self.avg_rate_label.setText("")
            self.rate_label.setText("")
            self.rate_hr_label.setText("")
            self.status_label.setText(note or "No reading")
            self._last_value = None
            self._last_time = None
            self._window_start_value = None
            self._window_start_time = None
            return

        now = time.monotonic()
        if self._last_value is not None and self._last_time is not None:
            dt = now - self._last_time
            if dt > 0:
                rate = (value - self._last_value) / dt
                self.rate_label.setText(f"{rate:+.{self._decimals}f} {unit}/s")
                self.rate_hr_label.setText(f"{rate * 3600:+.{self._decimals}f} {unit}/hr")

        # A run of unchanged readings just broke: report the average rate over
        # the whole run that just ended, and start timing the next one. This
        # stays on display until the NEXT run ends, rather than resetting to
        # (a meaningless) zero the instant the run starts.
        if self._window_start_value is None:
            self._window_start_value = value
            self._window_start_time = now
        elif value != self._window_start_value:
            window_dt = now - self._window_start_time
            if window_dt > 0:
                avg_rate = (value - self._window_start_value) / window_dt
                self.avg_rate_label.setText(
                    f"avg {avg_rate * 3600:+.{self._decimals}f} {unit}/hr "
                    f"(over {window_dt:.0f}s)")
            self._window_start_value = value
            self._window_start_time = now

        self._last_value = value
        self._last_time = now

        fmt = f"{{:+.{self._decimals}f}}" if signed else f"{{:.{self._decimals}f}}"
        self.value_label.setText(f"{fmt.format(value)} {unit}")
        self._set_value_state(_STATE_NORMAL)
        self.status_label.setText(note or "OK")

    def reset(self):
        self._last_value = None
        self._last_time = None
        self._window_start_value = None
        self._window_start_time = None
        self.value_label.setText("--")
        self._set_value_state(_STATE_IDLE)
        self.avg_rate_label.setText("")
        self.rate_label.setText("")
        self.rate_hr_label.setText("")
        self.status_label.setText("Idle")


class SensorDeck(QGroupBox):
    """Toggle any subset of gauges; selected ones share the display area."""

    value_ready = Signal(object)   # (key, value_or_None_or_"busy")
    trigger_done = Signal(object)  # dict: ok, message, and (if ok) path/summary

    def __init__(self, hub, dpt=None, dpt_recorder=None, parent=None, compact=False):
        super().__init__("Pressure Monitoring", parent)
        self._compact = compact
        self._hub = hub
        self._dpt = dpt
        self._recorder = dpt_recorder
        self._stop = threading.Event()
        self._thread = None
        self._trigger_thread = None
        self._selection_lock = threading.Lock()

        self.value_ready.connect(self._on_value)
        self.trigger_done.connect(self._on_trigger_done)

        root = QVBoxLayout(self)

        # -- gauge toggles --
        toggle_row = QHBoxLayout()
        toggle_row.setSpacing(4)
        self._toggles = {}
        for key, btn_text, _title, _dec in _GAUGES:
            btn = QToolButton()
            btn.setText(btn_text)
            btn.setCheckable(True)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            if key == "dpt" and dpt is None:
                btn.setEnabled(False)
                btn.setToolTip("No DPT configured.")
            btn.toggled.connect(self._on_toggle)
            toggle_row.addWidget(btn)
            self._toggles[key] = btn
        root.addLayout(toggle_row)

        # -- tile area --
        self._tile_host = QWidget()
        self._grid = QGridLayout(self._tile_host)
        self._grid.setContentsMargins(0, 4, 0, 0)
        root.addWidget(self._tile_host, stretch=1)

        self._empty_label = QLabel("No gauge selected — pick one above.")
        self._empty_label.setAlignment(Qt.AlignCenter)
        self._empty_label.setStyleSheet(f"color: {theme.hint()}; font-style: italic;")
        root.addWidget(self._empty_label)

        self._tiles = {}
        for key in _DEFAULT_SELECTION:
            if self._toggles[key].isEnabled():
                self._toggles[key].setChecked(True)
        self._relayout()

    # -- selection -----------------------------------------------------------
    def selected(self):
        return [key for key, btn in self._toggles.items() if btn.isChecked()]

    def _on_toggle(self, _checked):
        self._relayout()

    def _relayout(self):
        """Rebuild the tile grid for the current selection.

        Tiles are created/destroyed rather than hidden so a deselected gauge
        also drops its stale last-value (a reading from five minutes ago
        reappearing on reselect would be worse than a dash)."""
        selected = self.selected()

        for key in list(self._tiles):
            if key not in selected:
                tile = self._tiles.pop(key)
                self._grid.removeWidget(tile)
                tile.setParent(None)
                tile.deleteLater()

        for key, _btn_text, title, decimals in _GAUGES:
            if key in selected and key not in self._tiles:
                tile = _SensorTile(key, title, decimals)
                if tile.zero_btn is not None:
                    tile.zero_btn.clicked.connect(self._zero_dpt)
                if tile.trigger_btn is not None:
                    tile.trigger_btn.clicked.connect(self._trigger_dpt)
                self._tiles[key] = tile

        # Place in _GAUGES order so tiles don't jump around as you toggle.
        ordered = [k for k, *_ in _GAUGES if k in selected]
        n = len(ordered)
        cols = 1 if n <= 1 else 2
        for i, key in enumerate(ordered):
            tile = self._tiles[key]
            tile.set_scale(n, compact=self._compact)
            self._grid.addWidget(tile, i // cols, i % cols)

        self._tile_host.setVisible(n > 0)
        self._empty_label.setVisible(n == 0)

    # -- polling -------------------------------------------------------------
    def start(self):
        self._stop.clear()
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._poll_loop, daemon=True,
                                        name="sensor-deck")
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        return self._thread is None or not self._thread.is_alive()

    @property
    def is_capturing(self):
        return (self._capture_in_progress()
                or (self._trigger_thread is not None and self._trigger_thread.is_alive()))

    def _capture_in_progress(self):
        return self._recorder is not None and self._recorder.is_armed

    def _poll_loop(self):
        while not self._stop.is_set():
            for key in self.selected():
                if self._stop.is_set():
                    break
                if key == "dpt":
                    # Never touch the DAQ while a capture (ignition shot or a
                    # manual Trigger) holds it.
                    if self._capture_in_progress():
                        self.value_ready.emit(("dpt", "busy"))
                        continue
                    try:
                        value = self._dpt.read() if self._dpt is not None else None
                    except Exception:
                        value = None
                else:
                    try:
                        value = self._hub.read(key)
                    except Exception:
                        value = None
                self.value_ready.emit((key, value))
            self._stop.wait(_POLL_SEC)

    @Slot(object)
    def _on_value(self, payload):
        key, value = payload
        tile = self._tiles.get(key)
        if tile is None:
            return   # deselected between the read and this callback
        if value == "busy":
            tile.show_busy("DPT capture in progress")
            return
        if key == "dpt":
            zeroed = self._dpt is not None and self._dpt.is_zeroed
            tile.show_value(value, unit="Δ Torr", signed=True,
                            note="zeroed" if zeroed else "not zeroed — drift-relative")
        else:
            tile.show_value(value)

    # -- DPT zero ------------------------------------------------------------
    def _zero_dpt(self):
        tile = self._tiles.get("dpt")
        if self._dpt is None or tile is None:
            return
        if self._capture_in_progress():
            tile.status_label.setText("cannot zero during a capture")
            return
        tile.zero_btn.setEnabled(False)
        try:
            offset = self._dpt.zero()
        except Exception as e:
            tile.status_label.setText(f"zero failed: {e}")
        else:
            tile.reset()
            tile.status_label.setText(f"zeroed at {offset * 1000:.2f} mV")
        finally:
            tile.zero_btn.setEnabled(True)

    # -- DPT trigger -----------------------------------------------------------
    def _trigger_dpt(self):
        """Fire an adaptive DPT capture on demand and save it to data/dpt/.

        Runs arm()/read_capture() on a background thread -- read_capture() now
        blocks for however long the pressure rise takes to settle (up to
        max_capture_sec), which would freeze the GUI if called directly from
        this (UI-thread) click handler."""
        tile = self._tiles.get("dpt")
        if self._recorder is None or tile is None:
            return
        if self._capture_in_progress():
            tile.status_label.setText("capture already in progress")
            return

        tile.trigger_btn.setEnabled(False)
        tile.zero_btn.setEnabled(False)
        tile.status_label.setText("armed — waiting for the pressure rise…")

        def _worker():
            try:
                self._recorder.arm()
            except Exception as e:
                self.trigger_done.emit({"ok": False, "message": f"could not arm: {e}"})
                return
            try:
                trace = self._recorder.read_capture()
            except Exception as e:
                self.trigger_done.emit({"ok": False, "message": f"capture failed: {e}"})
                return

            path = None
            try:
                path = self._recorder.save_trace(trace, tag="manual")
            except Exception as e:
                self.trigger_done.emit({
                    "ok": True,
                    "message": f"{trace.summary()} (save failed: {e})",
                })
                return
            self.trigger_done.emit({
                "ok": True,
                "message": f"{trace.summary()} — saved {path.name}",
            })

        self._trigger_thread = threading.Thread(
            target=_worker, daemon=True, name="dpt-trigger")
        self._trigger_thread.start()

    @Slot(object)
    def _on_trigger_done(self, result):
        tile = self._tiles.get("dpt")
        if tile is not None:
            tile.status_label.setText(result["message"])
            tile.trigger_btn.setEnabled(True)
            tile.zero_btn.setEnabled(True)
