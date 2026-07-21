"""Live pressure sensor display panels.

Both the GUI display and the procedure engine read pressure through the SAME
SensorHub, so a gauge's serial port / camera is opened exactly once (the hub
serializes access per gauge). These panels poll the hub on a background thread
and update via Qt signals -- the thread-safe pattern from control_gui.py's
SensorPanel, but sourced from the shared hub instead of an independent gauge.

DPT gets a permanently-disabled StubSensorPanel until its hardware exists.
"""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QVBoxLayout

_POLL_SEC = 1.0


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
    """Greyed-out placeholder for a sensor whose hardware isn't available (DPT)."""

    def __init__(self, title, message="Hardware not yet integrated", parent=None):
        super().__init__(title, parent)
        self.setEnabled(False)
        layout = QVBoxLayout(self)
        label = QLabel(message)
        label.setStyleSheet("color: gray; font-style: italic;")
        label.setAlignment(Qt.AlignCenter)
        label.setWordWrap(True)
        layout.addWidget(label)


class SensorGroup(QGroupBox):
    """Container for all sensor panels (the three SPT gauges + DPT stub)."""

    def __init__(self, hub, parent=None):
        super().__init__("Pressure Sensors", parent)
        layout = QVBoxLayout(self)
        self.panels = [
            HubSensorPanel("SPT: Mensor CPT6100", hub, "mensor", decimals=3),
            HubSensorPanel("SPT: Baratron", hub, "baritron", decimals=1),
            HubSensorPanel("SPT: OMEGA", hub, "omega", decimals=2),
        ]
        for p in self.panels:
            layout.addWidget(p)
        self.dpt_panel = StubSensorPanel("DPT (Dynamic Pressure Transducer)",
                                         "DPT hardware not yet integrated")
        layout.addWidget(self.dpt_panel)

    def start(self):
        for p in self.panels:
            p.start()

    def stop(self):
        for p in self.panels:
            p.stop()
