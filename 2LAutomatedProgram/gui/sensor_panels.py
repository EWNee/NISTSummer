"""Live pressure sensor display panels.

Both the GUI display and the procedure engine read pressure through the SAME
SensorHub, so a gauge's serial port / camera is opened exactly once per
*panel* (the hub serializes access per gauge with its own lock, so having both
a SensorGroup panel and a SingleSensorReadout poll the same gauge concurrently
is safe -- just two reads instead of one). These panels poll the hub on a
background thread and update via Qt signals -- the thread-safe pattern from
control_gui.py's SensorPanel, but sourced from the shared hub instead of an
independent gauge.

The DPT is NOT part of the hub -- it's a DAQ channel, not a serial/camera gauge,
and it needs its own zero handling -- so it gets DptSensorPanel, driven directly
by the DptSensor from hardware/dpt.py.
"""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

_POLL_SEC = 1.0

# (gauge_name, display_label, decimals) -- shared by SensorGroup and
# SingleSensorReadout so the two stay in sync.
_SPT_GAUGES = [
    ("mensor", "SPT: Mensor CPT6100", 3),
    ("baritron", "SPT: Baratron", 1),
    ("omega", "SPT: OMEGA", 2),
]


class HubSensorPanel(QGroupBox):
    """Displays one named gauge from the SensorHub, with live value + rate."""

    value_ready = Signal(object)   # float or None

    def __init__(self, title, hub, gauge_name, unit="Torr", decimals=3, parent=None):
        super().__init__(title, parent)
        self._hub = hub
        self._gauge = gauge_name
        self._unit = unit
        self._decimals = decimals
        self._last_value = None
        self._last_time = None
        self._stop = threading.Event()
        self._thread = None

        self.value_ready.connect(self._on_value)

        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.reading_label = QLabel(f"-- {unit}")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: gray;")
        self.reading_label.setAlignment(Qt.AlignCenter)
        row.addWidget(self.reading_label)

        self.rate_label = QLabel(f"-- {unit}/s")
        self.rate_label.setStyleSheet("font-size: 13px; color: gray;")
        self.rate_label.setAlignment(Qt.AlignCenter)
        row.addWidget(self.rate_label)
        layout.addLayout(row)

        self.status_label = QLabel("Idle")
        self.status_label.setStyleSheet("color: gray;")
        self.status_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.status_label)

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll_loop, daemon=True,
                                        name=f"sensor-{self._gauge}")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _poll_loop(self):
        while not self._stop.is_set():
            try:
                value = self._hub.read(self._gauge)
            except Exception:
                value = None
            self.value_ready.emit(value)
            self._stop.wait(_POLL_SEC)

    @Slot(object)
    def _on_value(self, value):
        if value is None:
            self.reading_label.setText(f"-- {self._unit}")
            self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #c0392b;")
            self.status_label.setText("No reading")
            self.status_label.setStyleSheet("color: #c0392b;")
            self._last_value = None
            self._last_time = None
            return

        now = time.monotonic()
        if self._last_value is not None and self._last_time is not None:
            dt = now - self._last_time
            if dt > 0:
                rate = (value - self._last_value) / dt
                self.rate_label.setText(f"{rate:+.{self._decimals}f} {self._unit}/s")
                self.rate_label.setStyleSheet("font-size: 13px; color: black;")
        self._last_value = value
        self._last_time = now

        self.reading_label.setText(f"{value:.{self._decimals}f} {self._unit}")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: black;")
        self.status_label.setText("OK")
        self.status_label.setStyleSheet("color: #27ae60;")


class StubSensorPanel(QGroupBox):
    """Greyed-out placeholder for a sensor whose hardware isn't available."""

    def __init__(self, title, message="Hardware not yet integrated", parent=None):
        super().__init__(title, parent)
        self.setEnabled(False)
        layout = QVBoxLayout(self)
        label = QLabel(message)
        label.setStyleSheet("color: gray; font-style: italic;")
        label.setAlignment(Qt.AlignCenter)
        label.setWordWrap(True)
        layout.addWidget(label)


class DptSensorPanel(QGroupBox):
    """Live DPT readout, in Torr RELATIVE TO THE LAST ZERO.

    The DPT is piezoelectric and AC-coupled: it reads pressure *change* and
    drifts, so the displayed number is meaningless without a recent zero. That's
    why this panel owns a Zero button and shows when it was last zeroed, rather
    than presenting the value as if it were an absolute pressure like SPT.

    Polling pauses while an ignition capture is armed -- the slow display read
    and the high-rate capture would otherwise contend for the same DAQ channel.
    """

    value_ready = Signal(object)

    def __init__(self, dpt, recorder=None, parent=None):
        super().__init__("DPT (Dynamic Pressure Transducer)", parent)
        self._dpt = dpt
        self._recorder = recorder
        self._stop = threading.Event()
        self._thread = None

        self.value_ready.connect(self._on_value)

        layout = QVBoxLayout(self)

        note = QLabel("Pressure CHANGE relative to zero — not absolute (see SPT).")
        note.setStyleSheet("color: gray; font-size: 11px;")
        note.setAlignment(Qt.AlignCenter)
        note.setWordWrap(True)
        layout.addWidget(note)

        self.reading_label = QLabel("-- Torr")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: gray;")
        self.reading_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.reading_label)

        row = QHBoxLayout()
        self.zero_btn = QPushButton("Zero")
        self.zero_btn.setToolTip("Capture the current output as the zero reference.")
        self.zero_btn.clicked.connect(self._zero)
        row.addWidget(self.zero_btn)
        self.status_label = QLabel("Not zeroed")
        self.status_label.setStyleSheet("color: gray;")
        row.addWidget(self.status_label, stretch=1)
        layout.addLayout(row)

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll_loop, daemon=True, name="sensor-dpt")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _capture_in_progress(self):
        return self._recorder is not None and self._recorder.is_armed

    def _poll_loop(self):
        while not self._stop.is_set():
            if self._capture_in_progress():
                self.value_ready.emit("busy")
            else:
                try:
                    value = self._dpt.read()
                except Exception:
                    value = None
                self.value_ready.emit(value)
            self._stop.wait(_POLL_SEC)

    def _zero(self):
        if self._capture_in_progress():
            self.status_label.setText("Cannot zero during an ignition capture")
            self.status_label.setStyleSheet("color: #b9770e;")
            return
        self.zero_btn.setEnabled(False)
        self.status_label.setText("Zeroing...")
        try:
            offset = self._dpt.zero()
        except Exception as e:
            self.status_label.setText(f"Zero failed: {e}")
            self.status_label.setStyleSheet("color: #c0392b;")
        else:
            self.status_label.setText(f"Zeroed at {offset * 1000:.2f} mV")
            self.status_label.setStyleSheet("color: #27ae60;")
        finally:
            self.zero_btn.setEnabled(True)

    @Slot(object)
    def _on_value(self, value):
        if value == "busy":
            self.reading_label.setText("capturing…")
            self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #b9770e;")
            return
        if value is None:
            self.reading_label.setText("-- Torr")
            self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #c0392b;")
            if not self._dpt.is_zeroed:
                self.status_label.setText("No reading (DAQ unavailable)")
                self.status_label.setStyleSheet("color: #c0392b;")
            return
        self.reading_label.setText(f"{value:+.2f} Torr")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: black;")
        if not self._dpt.is_zeroed:
            self.status_label.setText("Not zeroed — value is drift-relative")
            self.status_label.setStyleSheet("color: #b9770e;")


class SensorGroup(QGroupBox):
    """Container for all sensor panels (the three SPT gauges + the DPT)."""

    def __init__(self, hub, dpt=None, dpt_recorder=None, parent=None):
        super().__init__("Pressure Sensors", parent)
        layout = QVBoxLayout(self)
        self.panels = [
            HubSensorPanel(label, hub, gauge, decimals=decimals)
            for gauge, label, decimals in _SPT_GAUGES
        ]
        for p in self.panels:
            layout.addWidget(p)

        if dpt is not None:
            self.dpt_panel = DptSensorPanel(dpt, recorder=dpt_recorder)
            self.panels.append(self.dpt_panel)
        else:
            self.dpt_panel = StubSensorPanel("DPT (Dynamic Pressure Transducer)",
                                             "No DPT configured")
        layout.addWidget(self.dpt_panel)

    def start(self):
        for p in self.panels:
            p.start()

    def stop(self):
        for p in self.panels:
            p.stop()


class SingleSensorReadout(QGroupBox):
    """One selectable live pressure reading -- a compact alternative to the
    full Sensors tab, for the Control Center tab. Polls independently of
    SensorGroup on its own background thread (see module docstring on why
    that's safe); switching the dropdown just changes which gauge that thread
    reads, so at most one gauge is polled from here at a time."""

    value_ready = Signal(object)   # (gauge_name, value or None)

    def __init__(self, hub, parent=None):
        super().__init__("Pressure Readout", parent)
        self._hub = hub
        self._gauge, _, self._decimals = _SPT_GAUGES[0]
        self._last_value = None
        self._last_time = None
        self._stop = threading.Event()
        self._thread = None

        self.value_ready.connect(self._on_value)

        layout = QVBoxLayout(self)

        self.selector = QComboBox()
        for gauge, label, _ in _SPT_GAUGES:
            self.selector.addItem(label, userData=gauge)
        self.selector.currentIndexChanged.connect(self._on_selection_changed)
        layout.addWidget(self.selector)

        row = QHBoxLayout()
        self.reading_label = QLabel("-- Torr")
        self.reading_label.setStyleSheet("font-size: 24px; font-weight: bold; color: gray;")
        self.reading_label.setAlignment(Qt.AlignCenter)
        row.addWidget(self.reading_label)

        self.rate_label = QLabel("-- Torr/s")
        self.rate_label.setStyleSheet("font-size: 14px; color: gray;")
        self.rate_label.setAlignment(Qt.AlignCenter)
        row.addWidget(self.rate_label)
        layout.addLayout(row)

        self.status_label = QLabel("Idle")
        self.status_label.setStyleSheet("color: gray;")
        self.status_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.status_label)

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll_loop, daemon=True,
                                        name="single-sensor-readout")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _on_selection_changed(self, index):
        gauge, _, decimals = _SPT_GAUGES[index]
        self._gauge = gauge
        self._decimals = decimals
        self._last_value = None
        self._last_time = None
        self.reading_label.setText("-- Torr")
        self.reading_label.setStyleSheet("font-size: 24px; font-weight: bold; color: gray;")
        self.rate_label.setText("-- Torr/s")
        self.status_label.setText("Idle")
        self.status_label.setStyleSheet("color: gray;")

    def _poll_loop(self):
        while not self._stop.is_set():
            gauge = self._gauge   # snapshot -- may change between iterations
            try:
                value = self._hub.read(gauge)
            except Exception:
                value = None
            self.value_ready.emit((gauge, value))
            self._stop.wait(_POLL_SEC)

    @Slot(object)
    def _on_value(self, payload):
        gauge, value = payload
        if gauge != self._gauge:
            return   # stale reading for a gauge the user has since switched away from

        if value is None:
            self.reading_label.setText("-- Torr")
            self.reading_label.setStyleSheet("font-size: 24px; font-weight: bold; color: #c0392b;")
            self.rate_label.setText("-- Torr/s")
            self.status_label.setText("No reading")
            self.status_label.setStyleSheet("color: #c0392b;")
            self._last_value = None
            self._last_time = None
            return

        now = time.monotonic()
        if self._last_value is not None and self._last_time is not None:
            dt = now - self._last_time
            if dt > 0:
                rate = (value - self._last_value) / dt
                self.rate_label.setText(f"{rate:+.{self._decimals}f} Torr/s")
                self.rate_label.setStyleSheet("font-size: 14px; color: black;")
        self._last_value = value
        self._last_time = now

        self.reading_label.setText(f"{value:.{self._decimals}f} Torr")
        self.reading_label.setStyleSheet("font-size: 24px; font-weight: bold; color: black;")
        self.status_label.setText("OK")
        self.status_label.setStyleSheet("color: #27ae60;")
