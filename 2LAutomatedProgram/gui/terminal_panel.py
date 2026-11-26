"""Terminal: typed relay commands + a live log of manual and automated activity.

Reuses the e<N>/d<N>/t<N>/clr command grammar from control_gui.py, but resolves
relay numbers to components through the Hardware registry so commands and the
component model stay consistent. Automated-procedure narration (from the engine)
is appended to the same log, so manual and automated activity interleave.

set_commands_enabled(False) locks command entry in lockstep with the Manual
Control Panel -- otherwise the terminal would be a backdoor around the lock.
"""

from __future__ import annotations

import datetime
import re
import threading

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import (
    QGroupBox,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
)

from gui import theme

# relay number (1-32) -> component label, built from the registry at construction.
_CMD_RE = re.compile(r"([edt])(\d{1,2})")


class TerminalPanel(QGroupBox):
    _append = Signal(str)
    _result = Signal(str)

    def __init__(self, hardware, parent=None):
        super().__init__("Terminal", parent)
        self._hw = hardware
        self._locked = False
        self._threads = []
        self._relay_to_label = {
            c.relay_num: c.label for c in hardware.actuators()
            if getattr(c, "relay_num", None) is not None
        }

        self._append.connect(self._on_append)
        self._result.connect(self._on_append)

        layout = QVBoxLayout(self)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        layout.addWidget(self.log_view)

        help_label = QLabel("Commands: e<N> energize, d<N> de-energize, t<N> toggle, "
                            "clr = all off (N = 1-32). Locked during automation.")
        help_label.setStyleSheet(f"color: {theme.hint()};")
        layout.addWidget(help_label)

        self.input = QLineEdit()
        self.input.setPlaceholderText("Type a command and press Enter (e.g. e1, d12, t32, clr)")
        self.input.returnPressed.connect(self._handle_command)
        layout.addWidget(self.input)

        self.log("Terminal ready.")

    # -- logging -------------------------------------------------------------
    def log(self, message):
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")
        self._append.emit(f"[{timestamp}] {message}")

    @Slot(str)
    def _on_append(self, line):
        self.log_view.appendPlainText(line)

    # -- command handling ----------------------------------------------------
    def _handle_command(self):
        text = self.input.text().strip()
        self.input.clear()
        if not text:
            return
        if self._locked:
            self.log("Terminal locked (automation running).")
            return
        self.log(f"> {text}")
        self._process(text.lower())

    def _process(self, cmd):
        if cmd in ("help", "?"):
            self.log("Commands: e<N> energize, d<N> de-energize, t<N> toggle, clr = all off.")
            return
        if cmd == "clr":
            self._all_off()
            return
        m = _CMD_RE.fullmatch(cmd)
        if not m:
            self.log(f"Unrecognized command: {cmd!r}")
            return
        action, num = m.group(1), int(m.group(2))
        if not (1 <= num <= 32):
            self.log(f"Relay number out of range (1-32): {num}")
            return
        label = self._relay_to_label.get(num)
        if label is None:
            self.log(f"Relay {num} is not mapped to a controllable component.")
            return
        self._actuate(label, action)

    def _actuate(self, label, action):
        def worker():
            try:
                c = self._hw[label]
                if action == "e":
                    c.elevate()
                elif action == "d":
                    c.default()
                else:
                    (c.default if c.is_elevated else c.elevate)()
                self._result.emit(f"{label} -> {c.state_label}")
            except Exception as e:
                self._result.emit(f"{label} actuation FAILED: {e}")

        self._start_worker(worker)

    def _all_off(self):
        def worker():
            labels = [c.label for c in self._hw.actuators()
                     if getattr(c, "relay_num", None) is not None]
            # CONCURRENT (see Hardware.close_many): this is the emergency "off
            # everything" command, so it above all must not stack every
            # motor-ball valve's real travel-time wait one after another --
            # that would turn "all off" into several minutes with the relays
            # still mid-sequence the whole time.
            self._hw.close_many(labels, log_fn=lambda m: self._result.emit(f"{m} (all off)"))
            self._result.emit("All relays de-energized.")

        self._start_worker(worker)

    @property
    def is_running(self):
        return any(t.is_alive() for t in self._threads)

    def _start_worker(self, worker):
        self._threads = [t for t in self._threads if t.is_alive()]
        thread = threading.Thread(target=worker, daemon=True)
        self._threads.append(thread)
        thread.start()

    # -- lock ----------------------------------------------------------------
    def set_commands_enabled(self, enabled):
        self._locked = not enabled
        self.input.setEnabled(enabled)
        self.input.setPlaceholderText(
            "Type a command and press Enter (e.g. e1, d12, t32, clr)" if enabled
            else "Locked while automation is running"
        )
