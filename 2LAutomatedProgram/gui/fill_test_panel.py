"""Fill Testing tab: configure and run one fill-to-pressure test, tuning which
control scheme drives a selected gas-flow valve.

SCOPE, matching Appendix G ("Add Gas Reactants") exactly except for the dosing
step itself: this opens SPTV and the chosen supply valve, waits for the
manifold to fill, opens GIV, then hands the closed loop to the selected
FillController -- which commands only the selected branch. Everything else about the
sequence is fixed, not part of what's being tuned. It deliberately does NOT run
Appendix G's trailing evacuate_manifold(): running a full evacuation after every
tuning iteration would make rapid A/B comparison between controllers
impractical, and it's one click away on the Procedures tab whenever the
operator is actually done. See core/fill_test_runner.py for the exact sequence.

TUNING HERE VS. FILLING FOR REAL. A run on this tab is a scratchpad: it uses
the form's current values for that one run and persists nothing. The "Active
fill scheme" box is the deliberate, separate step that promotes what's
configured above into THE scheme every real fill uses -- core/fill_scheme_prefs
.py writes it to config/fill_scheme.yaml, and core.sensing.dose_to_pressure
(Appendix F/G, and anything else that doses) reads it from there on every dose.
Nothing about a test run touches that file, in either direction.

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


from PySide6.QtCore import Qt, Signal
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

from core import fill_scheme_prefs
from core.fill_control import CONTROLLERS, build_controller
from core.fill_plant_sim import SimulatedFillPlant
from core.gas_flow import DEFAULT_GAS_FLOW_VALVE, valve_unavailable_reason
from core import run_artifacts
from core.fill_test_runner import FillTestConfig
from procedures.fill_test_job import FillTestJobRunner, build_fill_test_job
from gui import gas_flow_selector, theme

_STOP_REASON_TEXT = {
    "settled": "Settled within tolerance.",
    "plateaued": "Valve closed and pressure has leveled off outside tolerance "
                 "(overshoot -- see peak below). The fill valve can't vent, so this is as "
                 "settled as it will get.",
    "timeout": "Timed out before settling -- see overshoot below.",
    "aborted": "Stopped by operator.",
    "error": "Could not run -- see message.",
}


class FillTestPanel(QWidget):
    sample_ready = Signal(object)          # FillSample, once per control period
    valve_state_changed = Signal(float, bool)  # t, is_on -- every actual relay transition
    pressure_sample_ready = Signal(float, object)  # t, pressure -- every SPT re-read
                                            # (real hardware only; see FillTestRunner's
                                            # pressure_sample_fn), so the chart's SPT
                                            # trace updates between control periods too
    run_started = Signal(float, float, str)  # target_torr, tolerance_torr, flow valve
    run_finished = Signal(object)          # FillTestResult
    running_changed = Signal(bool)         # for MainWindow to lock manual control etc.

    def __init__(self, hw, engine, *, simulate=False, log_fn=None, parent=None,
                 scheme_path=None):
        super().__init__(parent)
        self._hw = hw
        self._engine = engine
        self._simulate = simulate
        self._scheme_path = scheme_path
        self._log = log_fn or (lambda m: None)
        # The queued job's carrier while OUR job is pending/running, else
        # None. The panel owns no thread: ProcedureEngine runs the work.
        self._job_runner = None
        self._job = None
        # See the mixing-volume panel: running_changed fires for every job, so
        # only a step start under OUR job name means the work is ours.
        self._job_active = False
        self._config = None
        self._last_controller_name = ""
        self._last_controller_params = {}
        self._last_plant_params = None
        self._param_fields = {}

        root = QVBoxLayout(self)

        note = QLabel(
            "Closed-loop control uses <b>one gas-flow valve per test</b>. "
            "Select high (HFGV), medium (MFGV), or low (LFGV). For live use, "
            "assign LFGV's verified relay in Procedures → Relay Map. The supply valve, "
            "GIV and SPTV are actuated the same way Appendix G does; this tab "
            "does not evacuate the manifold afterward -- use the Procedures tab "
            "when you're done testing.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.hint()};")
        root.addWidget(note)

        root.addWidget(self._build_target_box())
        root.addWidget(self._build_controller_box())
        root.addWidget(self._build_timing_box())
        root.addWidget(self._build_active_scheme_box())
        if self._simulate:
            root.addWidget(self._build_plant_box())
        root.addWidget(self._build_run_box())
        root.addWidget(self._build_summary_box())
        root.addStretch(1)

        self.flow_combo.currentIndexChanged.connect(self._update_actions)
        self._update_actions()
        self.sample_ready.connect(self._on_sample)
        self.run_finished.connect(self._on_finished)
        # Set by MainWindow.attach_chart -- borrowed at save time only.
        self._chart = None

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

        self.flow_combo = QComboBox()
        gas_flow_selector.refresh(self.flow_combo, self._hw)
        form.addRow("Gas flow valve:", self.flow_combo)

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
        box = QGroupBox("Control scheme")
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
        self._sync_timing_fields(cls)

    def _sync_timing_fields(self, cls):
        """Pulse-dose schemes time their own cycles (open + settle, both their
        own params), so Control period is dead for them -- grey it out rather
        than leave an editable field that changes nothing. PWM switching stays
        live because the runner still uses it as the mid-pulse safety re-read
        cadence, but its label stops claiming it switches anything.

        Called from _rebuild_controller_form, which runs once during
        _build_controller_box -- BEFORE the timing box exists -- hence the
        hasattr guard."""
        if not hasattr(self, "period_field"):
            return
        is_pulse = getattr(cls, "output_mode", "duty") == "pulse"
        self.period_field.setEnabled(not is_pulse)
        self.period_label.setEnabled(not is_pulse)
        self.pwm_switch_label.setText(
            self._PWM_PULSE_LABEL if is_pulse else self._PWM_LABEL)
        if is_pulse:
            self.period_field.setToolTip(
                "Not used by a pulse-dose scheme: its cycle length is its own "
                "pulse time plus its own settle wait, both set above.")
            self.pwm_switch_field.setToolTip(
                "For a pulse-dose scheme the valve is held open in ONE contiguous "
                "pulse, not switched -- this only sets how often SPT is "
                "re-checked against the absolute pressure ceiling during that "
                "hold.")
        else:
            self.period_field.setToolTip(self._PERIOD_TOOLTIP)
            self.pwm_switch_field.setToolTip(self._PWM_TOOLTIP)

    def _collect_controller(self):
        name = self.controller_combo.currentData()
        values = {k: spin.value() for k, spin in self._param_fields.items()}
        return build_controller(name, **values)

    # -- timing -----------------------------------------------------------------
    # Held as constants because _sync_timing_fields swaps them out for
    # pulse-scheme wording and has to be able to put them back.
    _PERIOD_LABEL = "Control period:"
    _PWM_LABEL = "PWM switching period:"
    # In pulse mode the valve is held open in ONE contiguous pulse, so nothing
    # is being switched -- the interval only sets how often SPT is re-read
    # against the absolute ceiling during that hold. Same widget, different
    # job, so it gets a different name rather than a stale one.
    _PWM_PULSE_LABEL = "Ceiling re-check interval:"
    _PERIOD_TOOLTIP = (
        "How often the controller recomputes duty. For a pure on/off "
        "scheme (Bang-Bang, Hysteresis) this is also the widest a single "
        "pulse can be, so a shorter period tightens their overshoot "
        "floor. Fractional-duty schemes (PID, Staged) instead get their "
        "duty chopped up within the period -- see PWM switching below. "
        "Pulse-dose schemes ignore this entirely and time their own cycles.")
    _PWM_TOOLTIP = (
        "How often the valve toggles on/off within a control period "
        "(clamped to the period). A fractional duty (PID, Staged) is "
        "realized as many short pulses at this cadence instead of one "
        "long one, so the manifold's pneumatic response -- not the solenoid's "
        "switching time -- is what limits how proportional the "
        "resulting flow looks. Bang-bang/Hysteresis are unaffected: they "
        "only ever command duty 0 or 1.")

    def _build_timing_box(self):
        box = QGroupBox("Timing")
        form = QFormLayout(box)

        self.period_field = self._spin(0.05, 300.0, 2.0, 2, " s")
        self.period_field.setToolTip(self._PERIOD_TOOLTIP)
        self.period_label = QLabel(self._PERIOD_LABEL)
        form.addRow(self.period_label, self.period_field)

        self.pwm_switch_field = self._spin(0.02, 300.0, 0.1, 2, " s")
        self.pwm_switch_field.setToolTip(self._PWM_TOOLTIP)
        # Held as a QLabel rather than a bare string: in pulse mode this field
        # is not switching anything, and a row still labelled "PWM" would be
        # actively misleading. See _sync_timing_fields.
        self.pwm_switch_label = QLabel(self._PWM_LABEL)
        form.addRow(self.pwm_switch_label, self.pwm_switch_field)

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
            "response to the selected valve. This model substitutes a synthetic pressure "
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

    # -- active scheme (what REAL fills use) ---------------------------------
    def _build_active_scheme_box(self):
        """Promote the scheme currently configured above into THE scheme every
        real fill uses.

        This is the only bridge between this tab and the rest of the app. A test
        run here is still a scratchpad -- it reads nothing from the saved
        selection and writes nothing to it -- so tuning stays free-form until
        the operator deliberately presses the button. What gets captured is the
        scheme name, every one of its spinbox values, and the three
        runner-level timings it was tuned against; core/fill_scheme_prefs.py
        writes them to config/fill_scheme.yaml and core.sensing.dose_to_pressure
        reads them on every dose thereafter.

        The read-back label is not decoration: it is the operator's only way to
        know what an Appendix F/G fill is about to do, and it deliberately shows
        what is ON DISK (re-read after every save), not what the form above
        happens to contain -- those two differ the entire time someone is
        tuning, which is exactly when confusing them would be worst."""
        box = QGroupBox("Active fill scheme (virtual session only)" if self._simulate
                        else "Active fill scheme (used by ALL real fills)")
        outer = QVBoxLayout(box)

        note = QLabel(
            "Every appendix that doses to a pressure (F Add Liquid Reactants, "
            "G Add Gas Reactants) fills using the scheme saved here — not "
            "whatever is selected above. Appendix G uses the gas-flow valve "
            "selected in the Equivalence Sweep (MFGV by default); Appendix F "
            "still uses LCV. Select MFGV above to save a scheme. "
            "Stored in <code>config/fill_scheme.yaml</code>.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.hint()};")
        outer.addWidget(note)

        self.active_label = QLabel()
        self.active_label.setWordWrap(True)
        self.active_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        outer.addWidget(self.active_label)

        row = QHBoxLayout()
        self.save_active_btn = QPushButton("Use this scheme for all fills")
        self.save_active_btn.setToolTip(
            "Save the scheme selected above, with its current parameter values "
            "and timing, as the one every real fill uses. Survives restart.")
        self.save_active_btn.clicked.connect(self._save_active_scheme)
        row.addWidget(self.save_active_btn, stretch=1)

        self.clear_active_btn = QPushButton("Clear")
        self.clear_active_btn.setToolTip(
            "Delete config/fill_scheme.yaml. Real fills then fall back to the "
            "bang-bang baseline (and say so loudly in the log) until a scheme "
            "is saved again.")
        self.clear_active_btn.clicked.connect(self._clear_active_scheme)
        row.addWidget(self.clear_active_btn)
        outer.addLayout(row)

        self.refresh_active_scheme()
        return box

    def refresh_active_scheme(self):
        """Re-read config/fill_scheme.yaml and show what real fills will do.
        Any repair or fallback the loader had to perform is shown here too --
        the operator finds out on this tab, not halfway through a procedure."""
        active = fill_scheme_prefs.load(self._scheme_path)
        lines = [f"<b>{active.headline()}</b>"]
        if not active.is_fallback:
            lines.append(active.params_text())
            lines.append(active.timing_text())
        else:
            lines.append("Real fills use the bang-bang baseline until a scheme "
                         "is saved — expect overshoot.")
        for n in active.notes:
            lines.append(f"⚠ {n}")
        self.active_label.setText("<br>".join(lines))
        self.active_label.setStyleSheet(
            f"color: {theme.warning()};" if (active.is_fallback or active.notes)
            else f"color: {theme.success()};")

    def _save_active_scheme(self):
        if self.flow_combo.currentData() != DEFAULT_GAS_FLOW_VALVE:
            return
        name = self.controller_combo.currentData()
        values = {k: spin.value() for k, spin in self._param_fields.items()}
        try:
            path = fill_scheme_prefs.save(
                name, values,
                period_sec=self.period_field.value(),
                pwm_switch_sec=self.pwm_switch_field.value(),
                settle_periods=self.settle_periods_field.value(),
                path=self._scheme_path)
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, "Could not save active scheme", str(e))
            return
        self.refresh_active_scheme()
        active = fill_scheme_prefs.load(self._scheme_path)
        self._log(f"Active fill scheme saved: {active.describe()} -> {path}")
        QMessageBox.information(
            self, "Active fill scheme saved",
            ("Virtual session only; live defaults are unchanged.\n\n" if self._simulate
             else "Every real fill (Appendix F/G) will now use:\n\n")
            + f"{active.headline()}\n{active.params_text()}\n{active.timing_text()}\n\n"
            f"Saved to {path}.")

    def _clear_active_scheme(self):
        if QMessageBox.question(
                self, "Clear active fill scheme",
                "Delete config/fill_scheme.yaml?\n\nReal fills will fall back to "
                "the bang-bang baseline (which overshoots) until a scheme is "
                "saved again.") != QMessageBox.Yes:
            return
        fill_scheme_prefs.clear(self._scheme_path)
        self.refresh_active_scheme()
        self._log("Active fill scheme cleared -- real fills fall back to "
                  f"'{fill_scheme_prefs.FALLBACK_SCHEME}'.")

    # -- run box ----------------------------------------------------------
    def _build_run_box(self):
        box = QGroupBox("Run")
        outer = QVBoxLayout(box)

        row = QHBoxLayout()
        self.start_btn = QPushButton("Add Fill Test to Queue")
        self.start_btn.clicked.connect(self._start)
        row.addWidget(self.start_btn)
        self.stop_btn = QPushButton("Abort Running Test")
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
    def refresh_flow_valves(self):
        gas_flow_selector.refresh(self.flow_combo, self._hw)
        self._update_actions()

    def _update_actions(self, *_):
        flow_valve = self.flow_combo.currentData()
        reason = valve_unavailable_reason(self._hw, flow_valve)
        self.start_btn.setEnabled(self._job is None and reason is None)
        self.start_btn.setToolTip(reason or "Queue a test of the selected gas flow valve.")
        medium = flow_valve == DEFAULT_GAS_FLOW_VALVE
        self.save_active_btn.setEnabled(medium)
        self.save_active_btn.setToolTip(
            "Save the selected scheme, parameters and timing for procedure fills."
            if medium else "Select MFGV to save a scheme for procedure fills.")

    def _collect_config(self) -> FillTestConfig:
        gas = self.gas_combo.currentData()
        if not gas:
            raise ValueError("No supply valve selected -- check the Relay Map "
                             "has a component with the 'supply' role.")
        flow_valve = self.flow_combo.currentData()
        if reason := valve_unavailable_reason(self._hw, flow_valve):
            raise ValueError(reason)
        return FillTestConfig(
            supply_valve=gas,
            flow_valve=flow_valve,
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
        """Queue the fill test. It does NOT start here.

        This tab used to own a thread and take hw.actuation_lock itself, which
        is why it had to refuse whenever automation was running -- and why the
        engine had to refuse whenever this tab held the hardware. It is now a
        Job on the same queue as everything else: it runs when the hardware is
        free, and it can be lined up behind a recipe instead of retried by
        hand. See procedures/fill_test_job.py."""
        if self._job is not None:
            return
        try:
            cfg = self._collect_config()
        except ValueError as e:
            QMessageBox.warning(self, "Invalid settings", str(e))
            return
        self._config = cfg

        controller = self._collect_controller()
        plant = self._collect_plant()
        # Captured now, for the saved run record: the widgets can be edited
        # while the job sits in the queue, so reading them at save time would
        # record settings the run never used.
        self._last_controller_name = controller.name
        self._last_controller_params = dict(controller.values)
        self._last_plant_params = (
            None if plant is None else
            {"fill_gain_torr_per_sec": plant.fill_gain_torr_per_sec,
             "leak_torr_per_sec": plant.leak_torr_per_sec,
             "lag_tau_sec": plant.lag_tau_sec,
             "dead_time_sec": plant.dead_time_sec,
             "noise_std_torr": plant.noise_std_torr})

        self._job_runner = FillTestJobRunner(
            cfg, controller, plant=plant, log_fn=self._log,
            sample_fn=self.sample_ready.emit,
            valve_state_fn=self.valve_state_changed.emit,
            pressure_sample_fn=self.pressure_sample_ready.emit)
        job = build_fill_test_job(cfg, controller, self._job_runner)
        self._job = job
        self._job_active = False
        self._update_actions()

        self._log(f"Queued fill test: {cfg.supply_valve} -> "
                  f"{cfg.target_pressure_torr:g} Torr via {cfg.flow_valve} ({controller.name})"
                  + (" [simulated plant]" if plant is not None else ""))
        self._engine.enqueue_job(job)
        self.run_started.emit(cfg.target_pressure_torr, cfg.tolerance_torr, cfg.flow_valve)
        self.summary_label.setText("Queued...")
        self.status_label.setText(
            "Queued — see the Job Queue panel. It starts when the hardware "
            "is free; abort it from there or with Stop.")
        self.status_label.setStyleSheet("")

    @property
    def is_running(self) -> bool:
        """Whether OUR job is the one the engine is running. This panel no
        longer owns a thread."""
        return self._job_active and self._engine.is_running

    def _stop(self):
        """Abort through the engine, which owns the running step."""
        self._engine.abort_current_subprocess()
        self.status_label.setText("Abort requested...")
        self.stop_btn.setEnabled(False)

    def on_engine_queue_changed(self):
        if self._job is not None and not self._job_active and not any(
                job is self._job for job in self._engine.queued_jobs()):
            self._job = self._job_runner = None
            self.status_label.setText("Fill test removed from queue.")
            self.summary_label.setText("No result.")
            self._update_actions()

    def on_engine_step_started(self, job_name, step_name):
        """Live progress for the queued fill test, so this tab stays the place
        you watch the run from even though the engine drives it."""
        if self._job is None or job_name != self._job.name:
            return
        self._job_active = True
        self.stop_btn.setEnabled(True)
        self.status_label.setText(f"Running — {step_name}")
        self.status_label.setStyleSheet("")

    def on_engine_running_changed(self, running):
        """Publish this panel's results when its queued run finishes."""
        ours = bool(running and self._job_active)
        self.stop_btn.setEnabled(ours)
        self.running_changed.emit(ours)
        if not running and self._job_runner is not None and self._job_active:
            job_runner, self._job_runner = self._job_runner, None
            self._job = None
            self._job_active = False
            self._update_actions()
            if job_runner.result is not None:
                self.run_finished.emit(job_runner.result)
            else:
                # Aborted or failed before the dosing step produced one.
                self.status_label.setText(
                    "Stopped before dosing completed — see the log.")
                self.summary_label.setText("No result.")

    # -- signal handlers ------------------------------------------------------
    def _on_sample(self, sample):
        self.live_label.setText(
            f"t={sample.t:6.1f}s   pressure={sample.pressure if sample.pressure is not None else float('nan'):7.2f} Torr"
            f"   duty={sample.duty:4.2f}   target={sample.target:g} Torr")

    def attach_chart(self, chart):
        """MainWindow owns the chart widget; this panel borrows its figure when
        a run finishes so the trace can be saved next to the settings that
        produced it."""
        self._chart = chart

    def _save_artifacts(self, result):
        """Persist the trace AND the parameters behind it.

        A fill-test chart cannot be read six weeks later without knowing the
        scheme, its gains, the control period and whether it ran against real
        gas or the simulated plant -- so all of that is written beside the
        PNG. Never raises: the run really happened, and a failed disk write
        must not be reported as a failed test."""
        cfg = self._config
        if cfg is None:
            return
        params = {
            "test": "fill_test",
            "simulate": self._simulate,
            "supply_valve": cfg.supply_valve,
            "flow_valve": cfg.flow_valve,
            "target_pressure_torr": cfg.target_pressure_torr,
            "scheme": self._last_controller_name,
            "scheme_params": dict(self._last_controller_params or {}),
            "timing": {
                "period_sec": cfg.period_sec,
                "pwm_switch_sec": cfg.pwm_switch_sec,
                "tolerance_torr": cfg.tolerance_torr,
                "settle_periods": cfg.settle_periods,
                "manifold_fill_wait_sec": cfg.manifold_fill_wait_sec,
                "timeout_sec": cfg.timeout_sec,
            },
            "simulated_plant": self._last_plant_params,
            "result": {
                "stopped_reason": result.stopped_reason,
                "reached_target": result.reached_target,
                "final_pressure_torr": result.final_pressure_torr,
                "peak_pressure_torr": result.peak_pressure_torr,
                "overshoot_torr": result.overshoot_torr,
                "overshoot_pct": result.overshoot_pct,
                "time_to_target_sec": result.time_to_target_sec,
                "settle_time_sec": result.settle_time_sec,
                "samples": len(result.samples),
                "error_message": result.error_message,
            },
        }
        figure = getattr(self._chart, "figure", None)
        out = run_artifacts.save_fill_test_run(
            params, figure=figure, label=f"{cfg.flow_valve}-{self._last_controller_name}")
        if out.get("error"):
            self._log(f"Could not save fill-test artifacts: {out['error']}")
        elif out.get("png"):
            self._log(f"Saved trace + parameters: {out['png'].name} / "
                      f"{out['json'].name} in {out['png'].parent}")
        elif out.get("json"):
            self._log(f"Saved parameters: {out['json']}")

    def _on_finished(self, result):
        self.stop_btn.setEnabled(False)
        self.running_changed.emit(False)
        if self._chart is not None:
            # Flush pending points first: the chart batches at 10Hz, so an
            # unflushed figure would be saved missing its last samples.
            self._chart.flush_now()
        self._save_artifacts(result)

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

        lines = [f"{self._config.flow_valve}: {headline}"]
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
