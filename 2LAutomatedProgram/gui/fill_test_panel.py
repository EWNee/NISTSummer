"""Fill Testing tab: configure and run one fill-to-pressure test, tuning which
control scheme drives GCV.

SCOPE, matching Appendix G ("Add Gas Reactants") exactly except for the dosing
step itself: this opens SPTV and the chosen supply valve, waits for the
manifold to fill, opens GIV, then hands the closed loop to the selected
FillController -- which only ever commands GCV. Everything else about the
sequence is fixed, not part of what's being tuned. It deliberately does NOT run
Appendix G's trailing evacuate_manifold(): running a full evacuation after every
tuning iteration would make rapid A/B comparison between controllers
impractical, and it's one click away on the Procedures tab whenever the
operator is actually done. See core/fill_test_runner.py for the exact sequence.

This panel is config + lifecycle only; the live chart is a separate widget
(gui/fill_test_chart.py) that MainWindow wires to this panel's signals, mirroring
how Control Center keeps Job Queue/Timing/Messages separate from the Sensor
Deck -- one widget per concern.

HARDWARE SAFETY. A fill test and queued automation both actuate the shared
Hardware object from their own thread; hardware.registry.Hardware.actuation_lock
is what stops them from doing it at the same time (see core/fill_test_runner.py
and procedures/engine.py). This panel also refuses to start (with a clear
message) if `engine.is_running` is already true, so the common case never even
reaches the lock.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core.fill_control import CONTROLLERS, build_controller
from core.fill_plant_sim import SimulatedFillPlant
from core.fill_test_runner import FillTestConfig, FillTestRunner
from gui import theme

_STOP_REASON_TEXT = {
    "settled": "Settled within tolerance.",
    "plateaued": "Valve closed and pressure has leveled off outside tolerance "
                 "(overshoot -- see peak below). GCV can't vent, so this is as "
                 "settled as it will get.",
    "timeout": "Timed out before settling -- see overshoot below.",
    "aborted": "Stopped by operator.",
    "error": "Could not run -- see message.",
}


class FillTestPanel(QWidget):
    sample_ready = Signal(object)          # FillSample, once per control period
    gcv_state_changed = Signal(float, bool)  # t, is_on -- every actual relay transition
    run_started = Signal(float, float)     # target_torr, tolerance_torr
    run_finished = Signal(object)          # FillTestResult
    running_changed = Signal(bool)         # for MainWindow to lock manual control etc.

    def __init__(self, hw, engine, *, simulate=False, log_fn=None, parent=None):
        super().__init__(parent)
        self._hw = hw
        self._engine = engine
        self._simulate = simulate
        self._log = log_fn or (lambda m: None)
        self._runner = None
        self._param_fields = {}

        root = QVBoxLayout(self)

        note = QLabel(
            "Closed-loop control here is on <b>GCV only</b>. The supply valve, "
            "GIV and SPTV are actuated the same way Appendix G does; this tab "
            "does not evacuate the manifold afterward -- use the Procedures tab "
            "when you're done testing.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.hint()};")
        root.addWidget(note)

        root.addWidget(self._build_target_box())
        root.addWidget(self._build_controller_box())
        root.addWidget(self._build_timing_box())
        if self._simulate:
            root.addWidget(self._build_plant_box())
        root.addWidget(self._build_run_box())
        root.addWidget(self._build_summary_box())
        root.addStretch(1)

        self.sample_ready.connect(self._on_sample)
        self.run_finished.connect(self._on_finished)

    # -- gas + target ---------------------------------------------------------
    def _build_target_box(self):
        box = QGroupBox("Gas && target")
        form = QFormLayout(box)

        row = QHBoxLayout()
        self.gas_combo = QComboBox()
        row.addWidget(self.gas_combo, stretch=1)
        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setFixedWidth(30)
        self.refresh_btn.setToolTip("Re-read supply valves from the Relay Map.")
        self.refresh_btn.clicked.connect(self.refresh_gas_valves)
        row.addWidget(self.refresh_btn)
        form.addRow("Supply valve:", row)
        self.refresh_gas_valves()

        self.target_field = QDoubleSpinBox()
        self.target_field.setRange(0.01, 5000.0)
        self.target_field.setDecimals(2)
        self.target_field.setValue(100.0)
        self.target_field.setSuffix(" Torr")
        form.addRow("Target pressure:", self.target_field)
        return box

    def refresh_gas_valves(self):
        current = self.gas_combo.currentData()
        self.gas_combo.blockSignals(True)
        self.gas_combo.clear()
        for v in self._hw.by_role("supply"):
            desc = self._hw[v].description if v in self._hw else v
            self.gas_combo.addItem(f"{v} ({desc})", v)
        idx = self.gas_combo.findData(current)
        if idx >= 0:
            self.gas_combo.setCurrentIndex(idx)
        self.gas_combo.blockSignals(False)

    # -- controller -------------------------------------------------------------
    def _build_controller_box(self):
        box = QGroupBox("Control scheme (GCV only)")
        outer = QVBoxLayout(box)

        row = QHBoxLayout()
        row.addWidget(QLabel("Scheme:"))
        self.controller_combo = QComboBox()
        for name, cls in CONTROLLERS.items():
            self.controller_combo.addItem(name.replace("_", " ").title(), name)
            self.controller_combo.setItemData(
                self.controller_combo.count() - 1, cls.description, 3)  # Qt.ToolTipRole=3
        self.controller_combo.currentIndexChanged.connect(self._rebuild_controller_form)
        row.addWidget(self.controller_combo, stretch=1)
        outer.addLayout(row)

        self.controller_desc = QLabel()
        self.controller_desc.setWordWrap(True)
        self.controller_desc.setStyleSheet(f"color: {theme.hint()};")
        outer.addWidget(self.controller_desc)

        self._controller_form_host = QWidget()
        self.controller_form = QFormLayout(self._controller_form_host)
        outer.addWidget(self._controller_form_host)

        self._rebuild_controller_form()
        return box

    def _rebuild_controller_form(self, *_):
        while self.controller_form.rowCount():
            self.controller_form.removeRow(0)
        self._param_fields = {}
        cls = CONTROLLERS[self.controller_combo.currentData()]
        self.controller_desc.setText(cls.description)
        for p in cls.PARAMS:
            spin = QDoubleSpinBox()
            spin.setRange(p.minimum, p.maximum)
            spin.setDecimals(p.decimals)
            spin.setSingleStep(p.step)
            spin.setValue(p.default)
            if p.suffix:
                spin.setSuffix(p.suffix)
            if p.tooltip:
                spin.setToolTip(p.tooltip)
            self.controller_form.addRow(f"{p.label}:", spin)
            self._param_fields[p.key] = spin

    def _collect_controller(self):
        name = self.controller_combo.currentData()
        values = {k: spin.value() for k, spin in self._param_fields.items()}
        return build_controller(name, **values)

    # -- timing -----------------------------------------------------------------
    def _build_timing_box(self):
        box = QGroupBox("Timing")
        form = QFormLayout(box)

        self.period_field = self._spin(0.05, 300.0, 2.0, 2, " s")
        self.period_field.setToolTip(
            "How often the controller recomputes duty. For a pure on/off "
            "scheme (Bang-Bang, Hysteresis) this is also the widest a single "
            "pulse can be, so a shorter period tightens their overshoot "
            "floor. Fractional-duty schemes (PID, Staged) instead get their "
            "duty chopped up within the period -- see PWM switching below.")
        form.addRow("Control period:", self.period_field)

        self.pwm_switch_field = self._spin(0.02, 300.0, 0.1, 2, " s")
        self.pwm_switch_field.setToolTip(
            "How often GCV actually toggles on/off within a control period "
            "(clamped to the period). A fractional duty (PID, Staged) is "
            "realized as many short pulses at this cadence instead of one "
            "long one, so the manifold's pneumatic response -- not GCV's own "
            "~20ms switching time -- is what limits how proportional the "
            "resulting flow looks. Bang-bang/Hysteresis are unaffected: they "
            "only ever command duty 0 or 1.")
        form.addRow("PWM switching period:", self.pwm_switch_field)

        self.tolerance_field = self._spin(0.01, 500.0, 0.5, 3, " Torr")
        form.addRow("Settle tolerance:", self.tolerance_field)

        self.settle_periods_field = QSpinBox()
        self.settle_periods_field.setRange(1, 100)
        self.settle_periods_field.setValue(3)
        form.addRow("Consecutive periods in-band to call it settled:",
                    self.settle_periods_field)

        self.fill_wait_field = self._spin(0.0, 120.0, 5.0, 1, " s")
        self.fill_wait_field.setToolTip("Same as add_gas_reactants.manifold_fill_wait_sec.")
        form.addRow("Manifold fill wait:", self.fill_wait_field)

        self.timeout_field = self._spin(1.0, 7200.0, 300.0, 0, " s")
        form.addRow("Timeout:", self.timeout_field)
        return box

    # -- simulated plant ----------------------------------------------------
    def _build_plant_box(self):
        box = QGroupBox("Simulated plant (this app is running --simulate)")
        outer = QVBoxLayout(box)

        note = QLabel(
            "In --simulate, SPT has no real dynamics -- it never moves in "
            "response to GCV. This model substitutes a synthetic pressure "
            "response so control schemes can actually be compared before the "
            "first real test. Real hardware ALWAYS reads the real SPT; this "
            "box has no effect and does not appear outside --simulate.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.hint()};")
        outer.addWidget(note)

        self.plant_check = QCheckBox("Use simulated plant")
        self.plant_check.setChecked(True)
        outer.addWidget(self.plant_check)

        form = QFormLayout()
        self.plant_gain_field = self._spin(0.01, 1000.0, 8.0, 2, " Torr/s")
        self.plant_gain_field.setToolTip("dP/dt at duty = 1 (fully open).")
        form.addRow("Fill gain:", self.plant_gain_field)

        self.plant_leak_field = self._spin(0.0, 100.0, 0.0, 3, " Torr/s")
        form.addRow("Leak rate:", self.plant_leak_field)

        self.plant_lag_field = self._spin(0.0, 60.0, 1.5, 2, " s")
        self.plant_lag_field.setToolTip(
            "First-order lag on valve/gas response. This is what makes a naive "
            "bang-bang scheme overshoot in the simulation, same as it would on "
            "real hardware.")
        form.addRow("Response lag (tau):", self.plant_lag_field)

        self.plant_dead_time_field = self._spin(0.0, 60.0, 0.0, 2, " s")
        self.plant_dead_time_field.setToolTip(
            "Pure delay on the READING only (true pressure moves in real "
            "time; what's reported lags it by this much) -- distinct from "
            "Response lag above. This is what Smith Predictor's Model sensor "
            "dead time param is meant to match and cancel out.")
        form.addRow("Sensor dead time:", self.plant_dead_time_field)

        self.plant_noise_field = self._spin(0.0, 50.0, 0.05, 3, " Torr")
        form.addRow("Sensor noise (std):", self.plant_noise_field)

        self.time_scale_field = self._spin(0.1, 50.0, 1.0, 1, "x")
        self.time_scale_field.setToolTip(
            "Wall-clock speed-up for iterating quickly. The control math itself "
            "is unaffected -- only how fast the test plays out on screen.")
        form.addRow("Playback speed:", self.time_scale_field)
        outer.addLayout(form)
        return box

    # -- run box ----------------------------------------------------------
    def _build_run_box(self):
        box = QGroupBox("Run")
        outer = QVBoxLayout(box)

        row = QHBoxLayout()
        self.start_btn = QPushButton("Start Fill Test")
        self.start_btn.clicked.connect(self._start)
        row.addWidget(self.start_btn)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop)
        row.addWidget(self.stop_btn)
        outer.addLayout(row)

        self.status_label = QLabel("Idle.")
        self.status_label.setWordWrap(True)
        outer.addWidget(self.status_label)

        self.live_label = QLabel("")
        self.live_label.setStyleSheet(f"color: {theme.hint()};")
        outer.addWidget(self.live_label)
        return box

    def _build_summary_box(self):
        box = QGroupBox("Last run")
        layout = QVBoxLayout(box)
        self.summary_label = QLabel("No run yet.")
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)
        return box

    def _spin(self, lo, hi, default, decimals, suffix=""):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setValue(default)
        if suffix:
            s.setSuffix(suffix)
        return s

    # -- lifecycle ------------------------------------------------------------
    def _collect_config(self) -> FillTestConfig:
        gas = self.gas_combo.currentData()
        if not gas:
            raise ValueError("No supply valve selected -- check the Relay Map "
                             "has a component with the 'supply' role.")
        return FillTestConfig(
            supply_valve=gas,
            target_pressure_torr=self.target_field.value(),
            period_sec=self.period_field.value(),
            pwm_switch_sec=self.pwm_switch_field.value(),
            tolerance_torr=self.tolerance_field.value(),
            settle_periods=self.settle_periods_field.value(),
            manifold_fill_wait_sec=self.fill_wait_field.value(),
            timeout_sec=self.timeout_field.value(),
        )

    def _collect_plant(self):
        if not (self._simulate and self.plant_check.isChecked()):
            return None
        return SimulatedFillPlant(
            fill_gain_torr_per_sec=self.plant_gain_field.value(),
            leak_torr_per_sec=self.plant_leak_field.value(),
            lag_tau_sec=self.plant_lag_field.value(),
            dead_time_sec=self.plant_dead_time_field.value(),
            noise_std_torr=self.plant_noise_field.value(),
        )

    def _start(self):
        if self._runner is not None:
            return
        if self._engine.is_running:
            QMessageBox.warning(
                self, "Automation running",
                "An automation job is currently running. Wait for it to finish "
                "(or abort it from Control Center) before starting a fill test.")
            return
        try:
            cfg = self._collect_config()
        except ValueError as e:
            QMessageBox.warning(self, "Invalid settings", str(e))
            return

        controller = self._collect_controller()
        plant = self._collect_plant()
        time_scale = self.time_scale_field.value() if plant is not None else 1.0

        self._runner = FillTestRunner(
            self._hw, cfg, controller, plant=plant, time_scale=time_scale,
            log_fn=self._log, narrate_fn=self._log,
            sample_fn=self.sample_ready.emit,
            gcv_state_fn=self.gcv_state_changed.emit)

        self._log(f"Starting fill test: {cfg.supply_valve} -> "
                  f"{cfg.target_pressure_torr:g} Torr via {controller.name}"
                  + (" [simulated plant]" if plant is not None else ""))
        self.run_started.emit(cfg.target_pressure_torr, cfg.tolerance_torr)
        self.summary_label.setText("Running...")
        self.status_label.setText("Running...")
        self.status_label.setStyleSheet("")
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.running_changed.emit(True)

        self._thread = threading.Thread(target=self._run_worker, daemon=True,
                                        name="fill-test")
        self._thread.start()

    @property
    def is_running(self) -> bool:
        return self._runner is not None

    def _run_worker(self):
        result = self._runner.run()
        self.run_finished.emit(result)

    def _stop(self):
        if self._runner is not None:
            self._runner.request_abort()
            self.status_label.setText("Stopping...")
            self.stop_btn.setEnabled(False)

    def on_engine_running_changed(self, running):
        """Wired by MainWindow to the engine bridge: a fill test and queued
        automation must never run at once (see the module docstring)."""
        if running:
            self.start_btn.setEnabled(False)
            self.start_btn.setToolTip("Automation is running -- wait for it to finish.")
        elif self._runner is None:
            self.start_btn.setEnabled(True)
            self.start_btn.setToolTip("")

    # -- signal handlers ------------------------------------------------------
    def _on_sample(self, sample):
        self.live_label.setText(
            f"t={sample.t:6.1f}s   pressure={sample.pressure if sample.pressure is not None else float('nan'):7.2f} Torr"
            f"   duty={sample.duty:4.2f}   target={sample.target:g} Torr")

    def _on_finished(self, result):
        self._runner = None
        self.start_btn.setEnabled(not self._engine.is_running)
        self.stop_btn.setEnabled(False)
        self.running_changed.emit(False)

        headline = _STOP_REASON_TEXT.get(result.stopped_reason, result.stopped_reason)
        self.status_label.setText(headline)
        self.status_label.setStyleSheet(
            f"color: {theme.success()};" if result.ok else
            (f"color: {theme.error()};" if result.stopped_reason == "error"
             else f"color: {theme.warning()};"))

        if result.stopped_reason == "error":
            self.summary_label.setText(f"Error: {result.error_message}")
            QMessageBox.warning(self, "Fill test could not run", result.error_message)
            return

        lines = [headline]
        if result.peak_pressure_torr is not None:
            lines.append(f"Peak: {result.peak_pressure_torr:.3g} Torr "
                        f"(overshoot {result.overshoot_torr:.3g} Torr, "
                        f"{result.overshoot_pct:.1f}%)")
        if result.time_to_target_sec is not None:
            lines.append(f"First reached target at t={result.time_to_target_sec:.1f}s")
        if result.settle_time_sec is not None:
            lines.append(f"Settled at t={result.settle_time_sec:.1f}s")
        if result.final_pressure_torr is not None:
            lines.append(f"Final pressure: {result.final_pressure_torr:.3g} Torr")
        lines.append(f"{len(result.samples)} sample(s) over "
                    f"{result.samples[-1].t if result.samples else 0:.1f}s")
        self.summary_label.setText("\n".join(lines))
        self._log("Fill test: " + "; ".join(lines))
