"""
Single-window GUI for actuating relays 1-32 (via Modbus) and displaying
live readings from the Baritron, Mensor CPT6100, and OMEGA pressure gauges.

Relay control logic is adapted from Modbus/modbus.py (kept as a self-contained
function here so it can run safely on background threads without touching
the console-oriented original script). Pressure gauge classes are used
directly from "Pressure Sensors/baritronMensorClasses.py".

Cross-thread UI updates use Qt signals/slots: background threads emit
signals, and Qt automatically queues delivery onto the GUI thread since the
receiving objects live there.
"""

import datetime
import socket
import sys
import threading
from pathlib import Path

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

BASE_DIR = Path(__file__).resolve().parent.parent  # MichaelCode/
sys.path.insert(0, str(BASE_DIR / "Pressure Sensors"))

from baritronMensorClasses import BaratronGauge, MensorCPT6100Gauge, OmegaGauge  # noqa: E402

# ---------------------------------------------------------------------------
# Relay control (adapted from Modbus/modbus.py)
# ---------------------------------------------------------------------------
MOD_1_IP = "192.168.1.201"
MOD_2_IP = "192.168.1.202"
MODBUS_PORT = 502
MOD_ID = 1

NUM_RELAYS = 32
POLL_INTERVAL_SEC = 2.0


def _fc05(unit_id, coil_addr, val_h, val_l):
    header = bytes([0x00, 0x00, 0x00, 0x00, 0x00, 0x06, unit_id])
    addr_h = (coil_addr >> 8) & 0xFF
    addr_l = coil_addr & 0xFF
    payload = bytes([0x05, addr_h, addr_l, val_h, val_l])
    return header + payload


def control_relay(channel_in, control_action):
    """Sends an ON/OFF command for relay index channel_in (0-31) to the correct module."""
    if channel_in < 16:
        target_ip = MOD_1_IP
        modbus_addr = channel_in
    else:
        target_ip = MOD_2_IP
        modbus_addr = channel_in - 16

    action_str = control_action.upper()
    if action_str == "ON":
        value_high, value_low = 0xFF, 0x00
    elif action_str == "OFF":
        value_high, value_low = 0x00, 0x00
    else:
        raise ValueError(f"Invalid action: {control_action}")

    relay_cmd = _fc05(MOD_ID, modbus_addr, value_high, value_low)

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(5.0)
    try:
        s.connect((target_ip, MODBUS_PORT))
        s.sendall(relay_cmd)
        response = s.recv(1024)
        return len(response) > 0
    finally:
        s.close()


# ---------------------------------------------------------------------------
# UI helpers
# ---------------------------------------------------------------------------
ON_STYLE = "background-color: #2ecc71;"
OFF_STYLE = "background-color: #d9d9d9;"
BUSY_STYLE = "background-color: #f1c40f;"


class RelayPanel(QGroupBox):
    """32 buttons that actuate relays and light up while ON."""

    relay_result = Signal(int, str, bool, bool, str)

    def __init__(self, log_fn, parent=None):
        super().__init__("Relays (1-32)", parent)
        self.log_fn = log_fn
        self.state = [False] * NUM_RELAYS
        self.buttons = {}
        self.relay_result.connect(self._on_result)

        outer = QVBoxLayout(self)
        module_boxes = [QGroupBox("Module 1 (Relays 1-16)"), QGroupBox("Module 2 (Relays 17-32)")]
        module_grids = [QGridLayout(module_boxes[0]), QGridLayout(module_boxes[1])]
        for box in module_boxes:
            outer.addWidget(box)

        for i in range(NUM_RELAYS):
            grid = module_grids[0] if i < 16 else module_grids[1]
            local_index = i if i < 16 else i - 16
            r, c = divmod(local_index, 8)
            btn = QPushButton(str(i + 1))
            btn.setFixedSize(48, 40)
            btn.setStyleSheet(OFF_STYLE)
            btn.clicked.connect(lambda checked=False, idx=i: self._toggle(idx))
            grid.addWidget(btn, r, c)
            self.buttons[i] = btn

    def _toggle(self, idx):
        desired_on = not self.state[idx]
        action = "ON" if desired_on else "OFF"
        btn = self.buttons[idx]
        btn.setEnabled(False)
        btn.setStyleSheet(BUSY_STYLE)
        threading.Thread(target=self._send, args=(idx, action, desired_on), daemon=True).start()

    def _send(self, idx, action, desired_on):
        ok = False
        error = ""
        try:
            ok = control_relay(channel_in=idx, control_action=action)
        except Exception as e:
            error = str(e)
        self.relay_result.emit(idx, action, desired_on, ok, error)

    @Slot(int, str, bool, bool, str)
    def _on_result(self, idx, action, desired_on, ok, error):
        btn = self.buttons[idx]
        btn.setEnabled(True)
        if ok:
            self.state[idx] = desired_on
            btn.setStyleSheet(ON_STYLE if desired_on else OFF_STYLE)
            self.log_fn(f"Relay {idx + 1} -> {action}")
        else:
            btn.setStyleSheet(ON_STYLE if self.state[idx] else OFF_STYLE)
            suffix = f": {error}" if error else " (no response)"
            self.log_fn(f"Relay {idx + 1} -> {action} FAILED{suffix}")


class SensorPanel(QGroupBox):
    """A single pressure gauge's config + live reading. Greys itself out when disconnected."""

    value_ready = Signal(float)
    error_ready = Signal(str)

    def __init__(self, name, config_fields, create_fn, read_fn, unit_label, log_fn, parent=None):
        super().__init__(name, parent)
        self.gauge_name = name
        self.create_fn = create_fn
        self.read_fn = read_fn
        self.unit_label = unit_label
        self.log_fn = log_fn
        self.stop_event = None

        self.value_ready.connect(self._show_reading)
        self.error_ready.connect(self._show_error)

        layout = QVBoxLayout(self)

        self.checkbox = QCheckBox("Sensor connected")
        self.checkbox.toggled.connect(self._on_toggle)
        layout.addWidget(self.checkbox)

        form = QGridLayout()
        self.field_edits = {}
        for row, (field_name, default) in enumerate(config_fields):
            label = QLabel(field_name + ":")
            edit = QLineEdit(str(default))
            edit.setFixedWidth(90)
            form.addWidget(label, row, 0, Qt.AlignRight)
            form.addWidget(edit, row, 1, Qt.AlignLeft)
            self.field_edits[field_name] = edit
        layout.addLayout(form)

        self.reading_label = QLabel(f"-- {unit_label}")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: gray;")
        self.reading_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.reading_label)

        self.status_label = QLabel("Not connected")
        self.status_label.setStyleSheet("color: gray;")
        self.status_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.status_label)

        self._set_disconnected_visual()

    def _field_values(self):
        return {name: edit.text() for name, edit in self.field_edits.items()}

    def _set_disconnected_visual(self):
        for edit in self.field_edits.values():
            edit.setEnabled(True)
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: gray;")
        self.reading_label.setText(f"-- {self.unit_label}")
        self.status_label.setText("Not connected")
        self.status_label.setStyleSheet("color: gray;")

    def _set_connecting_visual(self):
        for edit in self.field_edits.values():
            edit.setEnabled(False)
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: black;")
        self.status_label.setText("Connecting...")
        self.status_label.setStyleSheet("color: #e67e22;")

    def _on_toggle(self, checked):
        if checked:
            self._set_connecting_visual()
            self._start_polling()
        else:
            self._stop_polling()
            self._set_disconnected_visual()

    def _start_polling(self):
        stop_event = threading.Event()
        self.stop_event = stop_event
        threading.Thread(target=self._poll_loop, args=(stop_event,), daemon=True).start()

    def _stop_polling(self):
        if self.stop_event is not None:
            self.stop_event.set()

    def _poll_loop(self, stop_event):
        try:
            gauge = self.create_fn(self._field_values())
        except Exception as e:
            self.log_fn(f"{self.gauge_name} init error: {e}")
            self.error_ready.emit("Init failed")
            return

        while not stop_event.is_set():
            value = None
            try:
                value = self.read_fn(gauge)
            except Exception as e:
                self.log_fn(f"{self.gauge_name} read error: {e}")

            if value is None:
                self.error_ready.emit("No reading")
            else:
                self.value_ready.emit(value)

            stop_event.wait(POLL_INTERVAL_SEC)

        release = getattr(gauge, "release", None)
        if callable(release):
            try:
                release()
            except Exception:
                pass

    @Slot(float)
    def _show_reading(self, value):
        if not self.checkbox.isChecked():
            return
        self.reading_label.setText(f"{value:.3f} {self.unit_label}")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: black;")
        self.status_label.setText("OK")
        self.status_label.setStyleSheet("color: #27ae60;")

    @Slot(str)
    def _show_error(self, message):
        if not self.checkbox.isChecked():
            return
        self.reading_label.setText(f"-- {self.unit_label}")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #c0392b;")
        self.status_label.setText(message)
        self.status_label.setStyleSheet("color: #c0392b;")


# ---------------------------------------------------------------------------
# Sensor factory / read functions
# ---------------------------------------------------------------------------
def create_baritron(values):
    return BaratronGauge(port_input=int(values["Port Index"]))


def read_baritron(gauge):
    return gauge.read_pressure()


def create_mensor(values):
    return MensorCPT6100Gauge(
        port=values["COM Port"], address=values["Address"], native_unit=values["Unit"]
    )


def read_mensor(gauge):
    return gauge.read_pressure_torr()


def create_omega(values):
    return OmegaGauge(camera_index=int(values["Camera Index"]))


def read_omega(gauge):
    return gauge.read_pressure()


# ---------------------------------------------------------------------------
# Main application
# ---------------------------------------------------------------------------
class MainWindow(QMainWindow):
    log_signal = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Relay & Pressure Sensor Control")
        self.resize(1150, 760)

        self.log_signal.connect(self._append_log)

        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)

        top_layout = QHBoxLayout()
        root_layout.addLayout(top_layout, stretch=1)

        self.relay_panel = RelayPanel(self.log)
        top_layout.addWidget(self.relay_panel)

        sensors_group = QGroupBox("Pressure Sensors")
        sensors_layout = QVBoxLayout(sensors_group)
        self.sensor_panels = [
            SensorPanel(
                "Baritron", [("Port Index", 3)], create_baritron, read_baritron, "Torr", self.log
            ),
            SensorPanel(
                "Mensor CPT6100", [("COM Port", "COM1"), ("Address", "*"), ("Unit", "kpa")],
                create_mensor, read_mensor, "Torr", self.log,
            ),
            SensorPanel(
                "OMEGA", [("Camera Index", 1)], create_omega, read_omega, "Torr", self.log
            ),
        ]
        for panel in self.sensor_panels:
            sensors_layout.addWidget(panel)
        top_layout.addWidget(sensors_group, stretch=1)

        log_group = QGroupBox("Log")
        log_layout = QVBoxLayout(log_group)
        self.log_text = QPlainTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFixedHeight(140)
        log_layout.addWidget(self.log_text)
        root_layout.addWidget(log_group)

    def log(self, message):
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.log_signal.emit(f"[{timestamp}] {message}")

    @Slot(str)
    def _append_log(self, line):
        self.log_text.appendPlainText(line)

    def closeEvent(self, event):
        for panel in self.sensor_panels:
            panel._stop_polling()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
