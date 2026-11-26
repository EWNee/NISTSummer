"""IgnitionVoltagePanel: set the ignition circuit's HV charge-voltage target.

Calls IgnitionSystem.set_charge_voltage() (hardware/hvps_ignition_stub.py),
which writes the mapped LV setpoint to the cDAQ analog output. Runs on a
background thread since the nidaqmx write can block briefly -- same reasoning
as ManualControlPanel's relay actuation.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import Signal, Slot
from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from gui import theme


class IgnitionVoltagePanel(QGroupBox):
    _result = Signal(bool, str, float)   # (ok, error, kv_commanded)

    def __init__(self, ignition, log_fn=None, parent=None):
        super().__init__("Ignition Charge Voltage", parent)
        self._ignition = ignition
        self._log = log_fn or (lambda m: None)
        self._locked = False
        self._thread = None

        self._result.connect(self._on_result)

        root = QVBoxLayout(self)

        row = QHBoxLayout()
        row.addWidget(QLabel("Target:"))
        self.spin = QDoubleSpinBox()
        hv_max = ignition.config.hv_max_kv if ignition is not None else 15.0
        self.spin.setRange(0.0, hv_max)
        self.spin.setDecimals(2)
        self.spin.setSingleStep(0.1)
        self.spin.setSuffix(" kV")
        self.spin.valueChanged.connect(self._update_preview)
        row.addWidget(self.spin)
        self.set_btn = QPushButton("Set Charge Voltage")
        self.set_btn.clicked.connect(self._on_set_clicked)
        row.addWidget(self.set_btn)
        root.addLayout(row)

        self.preview_label = QLabel()
        self.preview_label.setStyleSheet(f"color: {theme.hint()}; font-style: italic;")
        root.addWidget(self.preview_label)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        if ignition is None:
            self.set_btn.setEnabled(False)
            self.preview_label.setText("No ignition system wired up.")
        else:
            self._update_preview(self.spin.value())

    def _update_preview(self, kv):
        if self._ignition is None:
            return
        v = kv * self._ignition.config.volts_per_kv
        self.preview_label.setText(
            f"-> {v:.3f} V on {self._ignition.config.voltage_channel}")

    def _on_set_clicked(self):
        if self._ignition is None or self._locked or self.is_running:
            return
        kv = self.spin.value()
        self.set_btn.setEnabled(False)
        self.status_label.setText("Setting...")
        self._thread = threading.Thread(target=self._set_voltage, args=(kv,), daemon=True)
        self._thread.start()

    def _set_voltage(self, kv):
        ok, error = True, ""
        try:
            self._ignition.set_charge_voltage(kv)
        except Exception as e:
            ok, error = False, str(e)
        self._result.emit(ok, error, kv)

    @Slot(bool, str, float)
    def _on_result(self, ok, error, kv):
        self.set_btn.setEnabled(not self._locked)
        if ok:
            self.status_label.setText(f"Charge voltage set: {kv:.3g} kV.")
            self._log(f"Ignition charge voltage set: {kv:.3g} kV.")
        else:
            self.status_label.setText(f"FAILED: {error}")
            self._log(f"Ignition charge voltage set FAILED: {error}")

    @property
    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    # -- lock / unlock ---------------------------------------------------------
    def lock(self, reason="automation running"):
        self._locked = True
        self.set_btn.setEnabled(False)
        self.setTitle(f"Ignition Charge Voltage  (LOCKED - {reason})")

    def unlock(self):
        self._locked = False
        self.set_btn.setEnabled(self._ignition is not None)
        self.setTitle("Ignition Charge Voltage")
