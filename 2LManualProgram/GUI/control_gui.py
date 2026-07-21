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
import re
import socket
import sys
import threading
import time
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

from baritronMensorClasses import (  # noqa: E402
    BaratronGauge,
    MensorCPT6100Gauge,
    OmegaGauge,
    WallaceTiernanGauge,
    run_dial_calibration,
    run_omega_calibration,
    run_omega_calibration_edit,
)

# ---------------------------------------------------------------------------
# Relay control (adapted from Modbus/modbus.py)
# ---------------------------------------------------------------------------
MOD_1_IP = "192.168.1.201"
MOD_2_IP = "192.168.1.202"
MODBUS_PORT = 502
MOD_ID = 1

NUM_RELAYS = 32
POLL_INTERVAL_SEC = 2.0

# Shared hardware lock: the automated program (2LAutomatedProgram) and this
# manual GUI must never drive the relay hardware at the same time (both pulse
# the watchdog and open sockets to the same modules). Both apps take an OS-level
# lock on this one well-known file; the OS releases it on exit or crash.
HARDWARE_LOCK_PATH = Path(__file__).resolve().parent.parent / ".hardware.lock"


class HardwareBusyError(RuntimeError):
    pass


def acquire_hardware_lock():
    """Returns an open, OS-locked file handle. Raise HardwareBusyError if the
    hardware is already in use by another program. Keep the handle alive for the
    life of the process; the OS drops the lock automatically on exit/crash."""
    fh = open(HARDWARE_LOCK_PATH, "a+")
    try:
        try:
            import msvcrt
            fh.seek(0)   # lock a fixed byte range regardless of file position
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except ImportError:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        fh.close()
        raise HardwareBusyError(
            "The relay hardware is already in use by another program "
            "(2LAutomatedProgram or another copy of this app). Close it first."
        ) from e
    return fh

# The relay controller requires the watchdog relay to be toggled at least
# once a minute, or it locks out all relay commands. Relay 32 is wired as
# the watchdog (see RELAY_LABELS below).
WATCHDOG_RELAY_NUM = 32
WATCHDOG_ON_SEC = 0.25
WATCHDOG_OFF_SEC = 44.75


def _fc05(unit_id, coil_addr, val_h, val_l):
    header = bytes([0x00, 0x00, 0x00, 0x00, 0x00, 0x06, unit_id])
    addr_h = (coil_addr >> 8) & 0xFF
    addr_l = coil_addr & 0xFF
    payload = bytes([0x05, addr_h, addr_l, val_h, val_l])
    return header + payload


# The GUI spawns a new thread per button click and per typed command (e1/d1/t1),
# unlike Modbus/modbus.py's blocking-on-input() CLI where only one relay command
# was ever in flight at a time. The relay modules can't handle overlapping
# connections cleanly (dropped/misordered responses), so this lock restores that
# same "one relay transaction in flight at a time" guarantee across all callers
# (button clicks, typed commands, and the watchdog pulse).
_relay_lock = threading.Lock()

# One persistent TCP connection per module IP, reused for every command instead
# of the connect/close-per-command pattern in Modbus/modbus.py. The embedded
# relay controllers only track a handful of sockets, and rapid open/close
# churn (e.g. "clr" or the shutdown burst = 32 connections in a row) can leave
# them backlogged. Access only while holding _relay_lock.
_connections = {}


def _get_connection(ip):
    s = _connections.get(ip)
    if s is None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(5.0)
        try:
            s.connect((ip, MODBUS_PORT))
        except Exception:
            s.close()
            raise
        _connections[ip] = s
    return s


def _drop_connection(ip):
    s = _connections.pop(ip, None)
    if s is not None:
        try:
            s.close()
        except OSError:
            pass


def _transact(ip, data):
    """Sends one Modbus frame on the module's persistent connection and returns
    the response. Drops (closes) the connection on any failure so the next
    attempt starts from a fresh connect."""
    s = _get_connection(ip)
    try:
        s.sendall(data)
        return s.recv(1024)
    except Exception:
        _drop_connection(ip)
        raise


def close_relay_connections():
    """Closes the persistent per-module connections. Call once on shutdown."""
    with _relay_lock:
        for ip in list(_connections):
            _drop_connection(ip)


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

    with _relay_lock:
        fresh = target_ip not in _connections
        try:
            response = _transact(target_ip, relay_cmd)
        except Exception:
            if fresh:
                raise
            # The reused connection had gone stale (module rebooted, idle
            # timeout on the controller, cable pulled) - retry once on a
            # fresh connection before reporting failure.
            response = _transact(target_ip, relay_cmd)
        return len(response) > 0


# ---------------------------------------------------------------------------
# UI helpers
# ---------------------------------------------------------------------------
ON_STYLE = "background-color: #2ecc71;"
OFF_STYLE = "background-color: #d9d9d9;"
BUSY_STYLE = "background-color: #f1c40f;"

# Relay number (1-32) -> descriptive label, for relays with a known function.
RELAY_LABELS = {
    1: "V1 (CO2 or R1)",
    2: "V2 (CH4 or R2)",
    3: "V3 (R3)",
    4: "V4 (Air)",
    5: "V5 (O2)",
    6: "V6 (N2)",
    7: "MVV",
    8: "N2IV",
    9: "MPIV",
    10: "GIV",
    11: "SPTV",
    12: "PVV",
    13: "LIPV",
    14: "MP31",
    15: "MP32",
    16: "VRV",
    29: "HV PSU",
    30: "VP",
    31: "MP",
    32: "Watchdog",
}


class RelayPanel(QGroupBox):
    """32 buttons that actuate relays and light up while ON."""

    relay_result = Signal(int, str, bool, bool, str)

    def __init__(self, log_fn, parent=None):
        super().__init__("Relays (1-32)", parent)
        self.log_fn = log_fn
        self.state = [False] * NUM_RELAYS
        self.buttons = {}
        self.relay_result.connect(self._on_result)

        grid = QGridLayout(self)

        for i in range(NUM_RELAYS):
            relay_num = i + 1
            r, c = divmod(i, 8)
            label = RELAY_LABELS.get(relay_num)
            text = f"{relay_num}\n{label}" if label else str(relay_num)
            btn = QPushButton(text)
            btn.setFixedSize(70, 44)
            btn.setStyleSheet(OFF_STYLE)
            btn.clicked.connect(lambda checked=False, idx=i: self._toggle(idx))
            grid.addWidget(btn, r, c)
            self.buttons[i] = btn

    def _toggle(self, idx):
        self._set_relay(idx, not self.state[idx])

    def _set_relay(self, idx, desired_on):
        action = "ON" if desired_on else "OFF"
        btn = self.buttons[idx]
        btn.setEnabled(False)
        btn.setStyleSheet(BUSY_STYLE)
        threading.Thread(target=self._send, args=(idx, action, desired_on), daemon=True).start()

    def energize(self, idx):
        self._set_relay(idx, True)

    def deenergize(self, idx):
        self._set_relay(idx, False)

    def toggle(self, idx):
        self._toggle(idx)

    def deenergize_all(self):
        for idx in range(NUM_RELAYS):
            self._set_relay(idx, False)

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

    def __init__(
        self, name, config_fields, create_fn, read_fn, unit_label, log_fn, parent=None, decimals=3
    ):
        super().__init__(name, parent)
        self.gauge_name = name
        self.create_fn = create_fn
        self.read_fn = read_fn
        self.unit_label = unit_label
        self.log_fn = log_fn
        self.decimals = decimals
        self.stop_event = None
        self.poll_thread = None
        self._last_value = None
        self._last_time = None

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

        readings_row = QHBoxLayout()

        self.reading_label = QLabel(f"-- {unit_label}")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: gray;")
        self.reading_label.setAlignment(Qt.AlignCenter)
        readings_row.addWidget(self.reading_label)

        self.rate_label = QLabel(f"-- {unit_label}/s")
        self.rate_label.setStyleSheet("font-size: 14px; color: gray;")
        self.rate_label.setAlignment(Qt.AlignCenter)
        readings_row.addWidget(self.rate_label)

        layout.addLayout(readings_row)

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
        self.rate_label.setStyleSheet("font-size: 14px; color: gray;")
        self.rate_label.setText(f"-- {self.unit_label}/s")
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
        self._last_value = None
        self._last_time = None
        stop_event = threading.Event()
        self.stop_event = stop_event
        self.poll_thread = threading.Thread(target=self._poll_loop, args=(stop_event,), daemon=True)
        self.poll_thread.start()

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

        now = time.monotonic()
        if self._last_value is not None:
            dt = now - self._last_time
            if dt > 0:
                rate = (value - self._last_value) / dt
                self.rate_label.setText(f"{rate:+.{self.decimals}f} {self.unit_label}/s")
                self.rate_label.setStyleSheet("font-size: 14px; color: black;")
        self._last_value = value
        self._last_time = now

        self.reading_label.setText(f"{value:.{self.decimals}f} {self.unit_label}")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: black;")
        self.status_label.setText("OK")
        self.status_label.setStyleSheet("color: #27ae60;")

    @Slot(str)
    def _show_error(self, message):
        if not self.checkbox.isChecked():
            return
        # Drop the rate baseline so a stale reading from before the error
        # isn't used to compute a rate across the gap once readings resume.
        self._last_value = None
        self._last_time = None
        self.reading_label.setText(f"-- {self.unit_label}")
        self.reading_label.setStyleSheet("font-size: 20px; font-weight: bold; color: #c0392b;")
        self.rate_label.setText(f"-- {self.unit_label}/s")
        self.rate_label.setStyleSheet("font-size: 14px; color: #c0392b;")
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


def create_wallace(values):
    return WallaceTiernanGauge(camera_index=int(values["Camera Index"]))


def read_wallace(gauge):
    return gauge.read_pressure()


class OmegaSensorPanel(SensorPanel):
    """SensorPanel for the OMEGA gauge, with added calibration controls.

    Calibration opens its own exclusive camera capture (via a popup OpenCV
    window), so if the sensor is currently connected we disconnect it first
    and join the poll thread to make sure the camera is actually released
    before grabbing it again for calibration.
    """

    calibration_done = Signal(bool, bool)  # ok, was_connected

    def __init__(self, log_fn, parent=None):
        super().__init__(
            "OMEGA", [("Camera Index", 1)], create_omega, read_omega, "Torr", log_fn, parent
        )
        self._calibrating = False
        self.calibration_done.connect(self._on_calibration_done)

        cal_row = QHBoxLayout()
        self.calibrate_btn = QPushButton("Calibrate...")
        self.calibrate_btn.clicked.connect(lambda: self._run_calibration(edit=False))
        cal_row.addWidget(self.calibrate_btn)

        self.calibrate_edit_btn = QPushButton("Edit Calibration...")
        self.calibrate_edit_btn.clicked.connect(lambda: self._run_calibration(edit=True))
        cal_row.addWidget(self.calibrate_edit_btn)

        self.layout().addLayout(cal_row)

    def _run_calibration(self, edit):
        if self._calibrating:
            return
        try:
            camera_index = int(self.field_edits["Camera Index"].text())
        except ValueError:
            self.log_fn("Omega calibration error: invalid Camera Index.")
            return

        was_connected = self.checkbox.isChecked()
        if was_connected:
            self.checkbox.setChecked(False)  # stops polling, releases the camera
            if self.poll_thread is not None:
                self.poll_thread.join(timeout=3.0)

        self._calibrating = True
        self.calibrate_btn.setEnabled(False)
        self.calibrate_edit_btn.setEnabled(False)
        self.checkbox.setEnabled(False)

        action_name = "Edit calibration" if edit else "Calibration"
        self.log_fn(
            f"{action_name} starting on camera {camera_index}. Follow the prompts in the popup window."
        )
        threading.Thread(
            target=self._calibration_worker, args=(camera_index, edit, was_connected), daemon=True
        ).start()

    def _calibration_worker(self, camera_index, edit, was_connected):
        action_name = "Edit calibration" if edit else "Calibration"
        try:
            if edit:
                ok = run_omega_calibration_edit(camera_index, OmegaGauge.DEFAULT_COORDS_FILE)
            else:
                ok = run_omega_calibration(camera_index, OmegaGauge.DEFAULT_COORDS_FILE)
        except Exception as e:
            self.log_fn(f"{action_name} failed: {e}")
            ok = False
        self.calibration_done.emit(ok, was_connected)

    @Slot(bool, bool)
    def _on_calibration_done(self, ok, was_connected):
        self._calibrating = False
        self.calibrate_btn.setEnabled(True)
        self.calibrate_edit_btn.setEnabled(True)
        self.checkbox.setEnabled(True)
        self.log_fn("Omega calibration saved." if ok else "Omega calibration cancelled or failed.")
        if was_connected:
            self.checkbox.setChecked(True)  # reconnect; reloads the (possibly new) coords file


class WallaceTiernanSensorPanel(SensorPanel):
    """SensorPanel for the Wallace & Tiernan analog dial, with a calibration control.

    Like the OMEGA panel, calibration opens its own exclusive camera capture (a popup
    OpenCV window driven from the console), so if the sensor is currently connected we
    disconnect it first and join the poll thread to make sure the camera is released
    before the wizard grabs it.
    """

    calibration_done = Signal(bool, bool)  # ok, was_connected

    def __init__(self, log_fn, parent=None):
        super().__init__(
            "Wallace & Tiernan", [("Camera Index", 1)], create_wallace, read_wallace,
            "mmHg", log_fn, parent, decimals=1,
        )
        self._calibrating = False
        self.calibration_done.connect(self._on_calibration_done)

        cal_row = QHBoxLayout()
        self.calibrate_btn = QPushButton("Calibrate...")
        self.calibrate_btn.clicked.connect(self._run_calibration)
        cal_row.addWidget(self.calibrate_btn)
        self.layout().addLayout(cal_row)

    def _run_calibration(self):
        if self._calibrating:
            return
        try:
            camera_index = int(self.field_edits["Camera Index"].text())
        except ValueError:
            self.log_fn("Wallace & Tiernan calibration error: invalid Camera Index.")
            return

        was_connected = self.checkbox.isChecked()
        if was_connected:
            self.checkbox.setChecked(False)  # stops polling, releases the camera
            if self.poll_thread is not None:
                self.poll_thread.join(timeout=3.0)

        self._calibrating = True
        self.calibrate_btn.setEnabled(False)
        self.checkbox.setEnabled(False)
        self.log_fn(
            f"Wallace & Tiernan calibration starting on camera {camera_index}. "
            "Follow the prompts in the popup window and console."
        )
        threading.Thread(
            target=self._calibration_worker, args=(camera_index, was_connected), daemon=True
        ).start()

    def _calibration_worker(self, camera_index, was_connected):
        try:
            ok = run_dial_calibration(camera_index)
        except Exception as e:
            self.log_fn(f"Wallace & Tiernan calibration failed: {e}")
            ok = False
        self.calibration_done.emit(ok, was_connected)

    @Slot(bool, bool)
    def _on_calibration_done(self, ok, was_connected):
        self._calibrating = False
        self.calibrate_btn.setEnabled(True)
        self.checkbox.setEnabled(True)
        self.log_fn(
            "Wallace & Tiernan calibration saved." if ok
            else "Wallace & Tiernan calibration cancelled or failed."
        )
        if was_connected:
            self.checkbox.setChecked(True)  # reconnect; reloads the (possibly new) coords file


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

        # Created up front so closeEvent can always signal shutdown safely,
        # even if it fires before the watchdog thread has actually started.
        self._closing = False
        self._watchdog_stop = threading.Event()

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
                "Baritron", [("Port Index", 3)], create_baritron, read_baritron, "Torr", self.log,
                decimals=1,  # the Baratron only reports one decimal place
            ),
            SensorPanel(
                "Mensor CPT6100", [("COM Port", "COM1"), ("Address", "*"), ("Unit", "kpa")],
                create_mensor, read_mensor, "Torr", self.log,
            ),
            OmegaSensorPanel(self.log),
            WallaceTiernanSensorPanel(self.log),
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

        instructions = QLabel(
            "Commands: e<N> energize, d<N> de-energize, t<N> toggle, clr = de-energize all "
            "(N = 1-32, e.g. e1, d12, t32). Type 'help' for this message again."
        )
        instructions.setStyleSheet("color: gray;")
        log_layout.addWidget(instructions)

        self.command_input = QLineEdit()
        self.command_input.setPlaceholderText("Type a command and press Enter (e.g. e1, d1, t1, clr)")
        self.command_input.returnPressed.connect(self._handle_command)
        log_layout.addWidget(self.command_input)

        root_layout.addWidget(log_group)

        self.log(
            "Command log ready. Commands: e<N> energize, d<N> de-energize, t<N> toggle, "
            "clr = de-energize all (e.g. e1, d12, t32)."
        )

        self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
        self._watchdog_thread.start()
        self.log(
            f"Watchdog started: pulsing relay {WATCHDOG_RELAY_NUM} on for "
            f"{WATCHDOG_ON_SEC:g}s every {WATCHDOG_ON_SEC + WATCHDOG_OFF_SEC:g}s."
        )

    def _watchdog_loop(self):
        idx = WATCHDOG_RELAY_NUM - 1
        while not self._watchdog_stop.is_set():
            self.relay_panel.energize(idx)
            if self._watchdog_stop.wait(WATCHDOG_ON_SEC):
                break
            self.relay_panel.deenergize(idx)
            self._watchdog_stop.wait(WATCHDOG_OFF_SEC)

    def log(self, message):
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.log_signal.emit(f"[{timestamp}] {message}")

    def _handle_command(self):
        text = self.command_input.text().strip()
        self.command_input.clear()
        if not text:
            return
        self.log(f"> {text}")
        self._process_command(text)

    def _process_command(self, text):
        cmd = text.strip().lower()

        if cmd in ("help", "?"):
            self.log(
                "Commands: e<N> energize, d<N> de-energize, t<N> toggle, "
                "clr = de-energize all (N = 1-32, e.g. e1, d12, t32)."
            )
            return

        if cmd == "clr":
            self.relay_panel.deenergize_all()
            self.log("De-energizing all relays")
            return

        match = re.fullmatch(r"([edt])(\d{1,2})", cmd)
        if not match:
            self.log(f"Unrecognized command: {text!r} (type 'help' for instructions)")
            return

        action_letter, num_str = match.groups()
        relay_num = int(num_str)
        if not (1 <= relay_num <= NUM_RELAYS):
            self.log(f"Relay number out of range (1-{NUM_RELAYS}): {relay_num}")
            return

        idx = relay_num - 1
        if action_letter == "e":
            self.relay_panel.energize(idx)
        elif action_letter == "d":
            self.relay_panel.deenergize(idx)
        elif action_letter == "t":
            self.relay_panel.toggle(idx)

    @Slot(str)
    def _append_log(self, line):
        self.log_text.appendPlainText(line)

    def closeEvent(self, event):
        self._closing = True
        self._watchdog_stop.set()
        for panel in self.sensor_panels:
            panel._stop_polling()
        self._deenergize_all_relays_sync()
        event.accept()

    def _deenergize_all_relays_sync(self):
        """Blocking de-energize of every relay, run synchronously so the
        commands are guaranteed to be sent before the process exits (daemon
        threads are killed outright on interpreter shutdown)."""
        self.log("Shutting down: de-energizing all relays...")
        failed_modules = set()
        for idx in range(NUM_RELAYS):
            module = 1 if idx < 16 else 2
            if module in failed_modules:
                continue
            try:
                control_relay(channel_in=idx, control_action="OFF")
            except Exception as e:
                self.log(f"Relay {idx + 1} -> OFF FAILED on shutdown: {e}")
                # Unreachable module: don't burn a 5s timeout on each of its
                # remaining relays (the window would appear frozen for
                # over a minute), skip the rest of that module.
                failed_modules.add(module)
        close_relay_connections()


if __name__ == "__main__":
    app = QApplication(sys.argv)

    try:
        _hardware_lock_fh = acquire_hardware_lock()
    except HardwareBusyError as e:
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(None, "Hardware in use", str(e))
        sys.exit(1)

    window = MainWindow()
    window.show()
    sys.exit(app.exec())
