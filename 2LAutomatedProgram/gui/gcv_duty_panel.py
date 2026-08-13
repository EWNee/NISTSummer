"""Standalone GCV duty-cycle control -- jog GCV open by a fixed duty (0-100%)
without running a fill test or any procedure.

This is deliberately NOT part of Fill Testing: that tab opens SPTV, the
supply valve and GIV and runs a full dosing sequence before it ever lets you
touch GCV. Sometimes you just want to pulse GCV itself -- checking relay
response, jogging it open a known amount, whatever -- with nothing else
actuated. This panel does exactly that and nothing more.

PWM REALIZATION mirrors core/fill_test_runner.py's _pulse: `period_sec` is
how long one duty commitment lasts, `switch_sec` is the (shorter) interval
GCV actually toggles at inside that period, so a fractional duty looks like a
proportional flow rather than one long pulse. Duty/period/switch are all
live-editable while running -- the worker thread reads them fresh every tick.

SAFETY. Shares hardware.registry.Hardware.actuation_lock with automation and
Fill Testing (non-blocking acquire, refuse rather than wait -- same pattern
as FillTestRunner.run()), so this can never actuate GCV at the same time as
either. It also enforces the same absolute pressure ceiling FillTestRunner
does, independently, since nothing here is guarded by a controller that
would otherwise stop admitting gas at a sane point.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from core.fill_test_runner import ABSOLUTE_PRESSURE_CEILING_TORR
from gui import theme


class _CeilingBreach(Exception):
    pass


class GcvDutyPanel(QGroupBox):
    running_changed = Signal(bool)

    _status = Signal(str)
    _finished = Signal(str)   # error message, "" on a clean stop

    def __init__(self, hw, log_fn=None, parent=None):
        super().__init__("GCV Manual Duty Cycle", parent)
        self._hw = hw
        self._log = log_fn or (lambda m: None)
        self._thread = None
        self._stop_event = None
        self._have_lock = False
        self._duty_percent = 0.0
        self._period_sec = 2.0
        self._switch_sec = 0.1

        self._status.connect(self._on_status)
        self._finished.connect(self._on_finished)

        root = QVBoxLayout(self)

        note = QLabel(
            "Pulses GCV directly at the duty below -- no other valve is "
            "touched and no dosing sequence runs. Duty/period/switching can "
            "be changed while running.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.hint()};")
        root.addWidget(note)

        form = QFormLayout()
        self.duty_field = QDoubleSpinBox()
        self.duty_field.setRange(0.0, 100.0)
        self.duty_field.setDecimals(1)
        self.duty_field.setSingleStep(1.0)
        self.duty_field.setSuffix(" %")
        self.duty_field.valueChanged.connect(self._on_duty_changed)
        form.addRow("Duty:", self.duty_field)

        self.period_field = QDoubleSpinBox()
        self.period_field.setRange(0.05, 300.0)
        self.period_field.setDecimals(2)
        self.period_field.setValue(2.0)
        self.period_field.setSuffix(" s")
        self.period_field.setToolTip(
            "How long one duty commitment lasts before recomputing.")
        self.period_field.valueChanged.connect(self._on_period_changed)
        form.addRow("Period:", self.period_field)

        self.switch_field = QDoubleSpinBox()
        self.switch_field.setRange(0.02, 300.0)
        self.switch_field.setDecimals(2)
        self.switch_field.setValue(0.1)
        self.switch_field.setSuffix(" s")
        self.switch_field.setToolTip(
            "How often GCV actually toggles on/off within a period, for a "
            "fractional duty (clamped to the period).")
        self.switch_field.valueChanged.connect(self._on_switch_changed)
        form.addRow("PWM switching:", self.switch_field)
        root.addLayout(form)

        row = QHBoxLayout()
        self.start_btn = QPushButton("Start")
        self.start_btn.clicked.connect(self._start)
        row.addWidget(self.start_btn)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop)
        row.addWidget(self.stop_btn)
        root.addLayout(row)

        self.status_label = QLabel("Idle.")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

    # -- live field edits --------------------------------------------------
    def _on_duty_changed(self, value):
        self._duty_percent = value

    def _on_period_changed(self, value):
        self._period_sec = value

    def _on_switch_changed(self, value):
        self._switch_sec = value

    # -- external lock (automation / fill test running) ---------------------
    def set_start_enabled(self, enabled):
        """Called by MainWindow when automation or a fill test is running --
        this panel must not be able to start (and race GCV) against either.
        Does not touch Stop -- if this panel is already running when the
        other one starts, the actuation_lock already prevents that from
        having happened, so there's nothing to reconcile."""
        self.start_btn.setEnabled(enabled and self._thread is None)

    @property
    def is_running(self) -> bool:
        return self._thread is not None

    # -- start/stop -----------------------------------------------------------
    def _start(self):
        if self._thread is not None:
            return
        have_lock = self._hw.actuation_lock.acquire(blocking=False)
        if not have_lock:
            QMessageBox.warning(
                self, "Hardware in use",
                "Hardware is in use elsewhere (automation or another control "
                "is running). Wait for it to finish, or abort it, before "
                "pulsing GCV.")
            return
        self._have_lock = have_lock
        self._duty_percent = self.duty_field.value()
        self._period_sec = self.period_field.value()
        self._switch_sec = self.switch_field.value()

        self._stop_event = threading.Event()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.status_label.setText("Running...")
        self.status_label.setStyleSheet("")
        self._log(f"GCV manual duty started at {self._duty_percent:g}%.")
        self.running_changed.emit(True)

        self._thread = threading.Thread(target=self._run_worker, daemon=True,
                                        name="gcv-duty")
        self._thread.start()

    def _stop(self):
        if self._stop_event is not None:
            self._stop_event.set()
            self.status_label.setText("Stopping...")
            self.stop_btn.setEnabled(False)

    # -- worker thread ---------------------------------------------------------
    def _run_worker(self):
        gcv = self._hw["GCV"]
        spt = self._hw["SPT"]
        error_message = ""
        try:
            while not self._stop_event.is_set():
                self._pulse(gcv, spt, self._duty_percent / 100.0,
                           self._period_sec, self._switch_sec)
                self._status.emit(
                    f"Running: duty={self._duty_percent:g}%   "
                    f"pressure={self._safe_read(spt):g} Torr")
        except _CeilingBreach as e:
            error_message = str(e)
            self._log(f"GCV manual duty HARD FAULT: {e}")
        except Exception as e:
            error_message = str(e)
            self._log(f"GCV manual duty stopped: {e}")
        finally:
            try:
                gcv.default()
            except Exception as e:
                self._log(f"GCV close FAILED after manual duty: {e}")
            if self._have_lock:
                self._hw.actuation_lock.release()
                self._have_lock = False
        self._finished.emit(error_message)

    def _pulse(self, gcv, spt, duty, period, switch):
        if duty <= 0.0:
            gcv.default()
            self._wait(period)
            self._check_ceiling(spt, gcv)
            return
        if duty >= 1.0:
            gcv.elevate()
            self._wait(period)
            self._check_ceiling(spt, gcv)
            return

        switch = min(switch, period) if switch > 0 else period
        remaining = period
        while remaining > 1e-9 and not self._stop_event.is_set():
            this_switch = min(switch, remaining)
            on_t = duty * this_switch
            off_t = this_switch - on_t
            gcv.elevate()
            self._wait(on_t)
            gcv.default()
            self._wait(off_t)
            self._check_ceiling(spt, gcv)
            remaining -= this_switch

    def _wait(self, seconds):
        if seconds > 0:
            self._stop_event.wait(seconds)

    def _safe_read(self, spt):
        pressure = spt.read()
        return pressure if pressure is not None else float("nan")

    def _check_ceiling(self, spt, gcv):
        pressure = spt.read()
        if pressure is not None and pressure > ABSOLUTE_PRESSURE_CEILING_TORR:
            try:
                gcv.default()
            except Exception as e:
                self._log(f"GCV close FAILED during ceiling breach: {e}")
            raise _CeilingBreach(
                f"SPT read {pressure:g} Torr, above the "
                f"{ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr absolute ceiling -- "
                "GCV forced closed.")

    # -- signal handlers (main thread) -----------------------------------------
    def _on_status(self, text):
        self.status_label.setText(text)

    def _on_finished(self, error_message):
        self._thread = None
        self._stop_event = None
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        if error_message:
            self.status_label.setText(f"Stopped: {error_message}")
            self.status_label.setStyleSheet(f"color: {theme.error()};")
        else:
            self.status_label.setText("Idle.")
            self.status_label.setStyleSheet("")
        self._log("GCV manual duty stopped.")
        self.running_changed.emit(False)
