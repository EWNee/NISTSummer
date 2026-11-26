"""Drive one selected gas-flow valve, without a closed-loop fill
test or any procedure, in one of two modes:

  * Duty (PWM): hold a fractional duty cycle, chopped into on/off switching
    the same way core/fill_test_runner.py's _pulse realizes a duty scheme.
    Runs on its own thread with a non-blocking hardware-lock acquire, exactly
    like before -- jog it, watch the pressure, stop whenever.

  * Pulse (open + settle): an AUTOMATED SWEEP TEST, not a live jog. Give it a
    list of pulse durations, how many trials to run at each, which gas to
    flow, and it queues a Job (core/fill_test_runner.py's
    PulseCharacterizationRunner, wrapped by
    procedures/pulse_characterization_job.py) that fires every pulse in
    turn, logs the pressure rise for EACH ONE to a CSV
    (core/pulse_characterization_log.py), and reports a summary when the
    whole sweep finishes. This is the direct way to answer "does delivered
    gas actually scale with commanded pulse length, or does it floor out
    below some real minimum meaningful actuation?" -- the question a
    pulse-dose scheme's Kp (core/fill_control.py's PulsePIDController) is
    tuned against.

    Because a sweep opens SPTV/the supply valve/GIV and can leave the
    chamber holding gas, it goes through the SAME job queue as the Fill
    Testing tab and automation (ProcedureEngine), not a raw thread -- that's
    what lets it share hw.actuation_lock cleanly instead of just refusing to
    start when something else holds it. If the chamber is left above 200
    Torr when the sweep finishes, the job runs the real Appendix D
    (evacuate_chamber_with_mixing_pump) to bring it back down; see
    procedures/pulse_characterization_job.py's module docstring for why.

This is deliberately NOT part of Fill Testing: that tab opens SPTV, the
supply valve and GIV and runs a full dosing sequence before it ever lets you
touch the valve via a CONTROL SCHEME. Sometimes you want direct control --
checking relay response, jogging it a known amount, characterizing a pulse --
with nothing else actuated (Duty mode), or without a controller in the loop
at all (Pulse mode).

SAFETY. Duty mode shares hardware.registry.Hardware.actuation_lock with
automation and Fill Testing via a non-blocking acquire (refuse rather than
wait -- same pattern as FillTestRunner.run()), and enforces the same
absolute pressure ceiling FillTestRunner does, independently. Pulse mode
goes through ProcedureEngine instead, so it gets the same lock, the same
ceiling check, and the same abort path every other queued job gets, for
free, via PulseCharacterizationRunner.
"""

from __future__ import annotations

import math
import re
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from core import pulse_characterization_log
from core.fill_test_runner import (ABSOLUTE_PRESSURE_CEILING_TORR, FillTestError,
                                   PulseCharacterizationConfig, require_test_valve)
from core.gas_flow import valve_unavailable_reason
from procedures.pulse_characterization_job import (
    EVACUATE_ABOVE_TORR,
    PulseCharacterizationJobRunner,
    build_pulse_characterization_job,
)
from gui import gas_flow_selector, theme

_MODE_DUTY = "duty"
_MODE_PULSE = "pulse"


class _CeilingBreach(Exception):
    pass


class GasFlowManualControlPanel(QGroupBox):
    running_changed = Signal(bool)

    _status = Signal(str)
    _finished = Signal(str)   # error message, "" on a clean stop

    # Pulse mode's sample_fn is called from the ProcedureEngine's own worker
    # thread (see procedures/pulse_characterization_job.py), not this
    # panel's -- so, same as _status/_finished above, it must cross threads
    # through a Qt signal rather than call a widget-touching method directly.
    _pulse_point = Signal(object)

    def __init__(self, hw, engine, log_fn=None, parent=None):
        super().__init__("Gas Flow Manual Control", parent)
        self._hw = hw
        self._engine = engine
        self._log = log_fn or (lambda m: None)

        # -- duty (PWM) mode: owns its own thread ------------------------------
        self._thread = None
        self._stop_event = None
        self._start_allowed = True
        self._duty_percent = 0.0
        self._period_sec = 2.0
        self._switch_sec = 0.1

        # -- pulse mode: a queued Job, tracked the same way FillTestPanel
        # tracks its own job -- this panel owns no thread for it.
        self._pulse_job_runner = None
        self._pulse_job = None
        self._pulse_job_active = False

        self._mode = _MODE_DUTY

        self._status.connect(self._on_status)
        self._finished.connect(self._on_finished)
        self._pulse_point.connect(self._on_pulse_point)

        root = QVBoxLayout(self)

        valve_row = QHBoxLayout()
        valve_row.addWidget(QLabel("Gas flow valve:"))
        self.flow_combo = QComboBox()
        gas_flow_selector.refresh(self.flow_combo, self._hw)
        valve_row.addWidget(self.flow_combo, stretch=1)
        root.addLayout(valve_row)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Mode:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Manual duty control (PWM)", _MODE_DUTY)
        self.mode_combo.addItem("Manual pulse control (automated sweep test)", _MODE_PULSE)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode_combo, stretch=1)
        root.addLayout(mode_row)

        self._duty_page = self._build_duty_page()
        root.addWidget(self._duty_page)
        self._pulse_page = self._build_pulse_page()
        root.addWidget(self._pulse_page)
        self._pulse_page.setVisible(False)
        self.flow_combo.currentIndexChanged.connect(self._update_actions)
        self._update_actions()

    # -- duty (PWM) page --------------------------------------------------
    def _build_duty_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)

        note = QLabel(
            "Pulses the selected valve directly at the duty below -- no other valve is "
            "touched and no dosing sequence runs. Fields can be changed "
            "while running.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.hint()};")
        outer.addWidget(note)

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
            "How often the valve toggles on/off within a period, for a "
            "fractional duty (clamped to the period).")
        self.switch_field.valueChanged.connect(self._on_switch_changed)
        form.addRow("PWM switching:", self.switch_field)
        outer.addLayout(form)

        row = QHBoxLayout()
        self.duty_start_btn = QPushButton("Start")
        self.duty_start_btn.clicked.connect(self._start_duty)
        row.addWidget(self.duty_start_btn)
        self.duty_stop_btn = QPushButton("Stop")
        self.duty_stop_btn.setEnabled(False)
        self.duty_stop_btn.clicked.connect(self._stop_duty)
        row.addWidget(self.duty_stop_btn)
        outer.addLayout(row)

        self.duty_status_label = QLabel("Idle.")
        self.duty_status_label.setWordWrap(True)
        outer.addWidget(self.duty_status_label)
        return page

    # -- pulse page (automated sweep test) ---------------------------------
    def _build_pulse_page(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)

        note = QLabel(
            "No control scheme, no target -- queues a Job that fires each "
            "pulse duration below (for the given number of trials) through "
            "the selected valve, logs the pressure rise from every pulse to a CSV, and "
            f"reports a summary when done. Chamber pressure is checked "
            f"before the first pulse and after every pulse; whenever it's "
            f"above {EVACUATE_ABOVE_TORR:g} Torr the chamber is evacuated "
            f"automatically (Appendix D) before the next pulse fires, and "
            f"the sweep continues -- this can happen more than once per run.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.hint()};")
        outer.addWidget(note)

        form = QFormLayout()

        gas_row = QHBoxLayout()
        self.gas_combo = QComboBox()
        gas_row.addWidget(self.gas_combo, stretch=1)
        self.gas_refresh_btn = QPushButton("↻")
        self.gas_refresh_btn.setFixedWidth(30)
        self.gas_refresh_btn.setToolTip("Re-read supply valves from the Relay Map.")
        self.gas_refresh_btn.clicked.connect(self.refresh_gas_valves)
        gas_row.addWidget(self.gas_refresh_btn)
        form.addRow("Gas:", gas_row)
        self.refresh_gas_valves()

        self.pulse_durations_field = QLineEdit("0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.0")
        self.pulse_durations_field.setToolTip(
            "Comma- or space-separated valve open times to sweep, in seconds.")
        form.addRow("Pulse durations:", self.pulse_durations_field)

        self.pulse_trials_field = QSpinBox()
        self.pulse_trials_field.setRange(1, 50)
        self.pulse_trials_field.setValue(3)
        self.pulse_trials_field.setToolTip(
            "Trials per duration, interleaved through the whole list (not "
            "grouped), so repeatability/noise at each duration is visible "
            "instead of averaged away by ordering.")
        form.addRow("Trials per duration:", self.pulse_trials_field)

        self.pulse_settle_field = QDoubleSpinBox()
        self.pulse_settle_field.setRange(0.1, 120.0)
        self.pulse_settle_field.setDecimals(2)
        self.pulse_settle_field.setValue(3.0)
        self.pulse_settle_field.setSuffix(" s")
        self.pulse_settle_field.setToolTip(
            "Wait after each pulse before reading SPT -- must be long "
            "enough for the dose to actually arrive and register.")
        form.addRow("Settle wait:", self.pulse_settle_field)

        self.pulse_fill_wait_field = QDoubleSpinBox()
        self.pulse_fill_wait_field.setRange(0.0, 120.0)
        self.pulse_fill_wait_field.setDecimals(1)
        self.pulse_fill_wait_field.setValue(5.0)
        self.pulse_fill_wait_field.setSuffix(" s")
        self.pulse_fill_wait_field.setToolTip(
            "Same as add_gas_reactants.manifold_fill_wait_sec.")
        form.addRow("Manifold fill wait:", self.pulse_fill_wait_field)
        outer.addLayout(form)

        row = QHBoxLayout()
        self.pulse_start_btn = QPushButton("Add Pulse Test to Queue")
        self.pulse_start_btn.clicked.connect(self._start_pulse_test)
        row.addWidget(self.pulse_start_btn)
        self.pulse_abort_btn = QPushButton("Abort")
        self.pulse_abort_btn.setEnabled(False)
        self.pulse_abort_btn.clicked.connect(self._abort_pulse_test)
        row.addWidget(self.pulse_abort_btn)
        outer.addLayout(row)

        self.pulse_status_label = QLabel("Idle.")
        self.pulse_status_label.setWordWrap(True)
        outer.addWidget(self.pulse_status_label)

        self.pulse_summary_label = QLabel("No run yet.")
        self.pulse_summary_label.setWordWrap(True)
        self.pulse_summary_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        outer.addWidget(self.pulse_summary_label)
        return page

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

    @staticmethod
    def _parse_durations(text: str) -> list:
        vals = []
        for tok in re.split(r"[,\s]+", text.strip()):
            if not tok:
                continue
            try:
                v = float(tok)
            except ValueError:
                raise ValueError(f"'{tok}' is not a number.")
            if not math.isfinite(v) or v < 0:
                raise ValueError(f"Pulse duration {v:g} must be finite and nonnegative.")
            vals.append(v)
        return vals

    def _on_mode_changed(self, _index):
        self._mode = self.mode_combo.currentData()
        is_pulse = self._mode == _MODE_PULSE
        self._duty_page.setVisible(not is_pulse)
        self._pulse_page.setVisible(is_pulse)

    # -- live field edits (duty) --------------------------------------------
    def _on_duty_changed(self, value):
        self._duty_percent = value

    def _on_period_changed(self, value):
        self._period_sec = value

    def _on_switch_changed(self, value):
        self._switch_sec = value

    # -- external lock (automation / fill test running) ---------------------
    def set_start_enabled(self, enabled):
        """Live duty control is blocked during automation; pulse tests queue."""
        self._start_allowed = enabled
        self._update_actions()

    def refresh_flow_valves(self):
        gas_flow_selector.refresh(self.flow_combo, self._hw)
        self._update_actions()

    def _update_actions(self, *_):
        reason = valve_unavailable_reason(self._hw, self.flow_combo.currentData())
        self.duty_start_btn.setEnabled(
            self._start_allowed and self._thread is None and reason is None)
        self.pulse_start_btn.setEnabled(self._pulse_job is None and reason is None)
        self.duty_start_btn.setToolTip(reason or "Drive the selected valve directly.")
        self.pulse_start_btn.setToolTip(reason or "Queue a pulse test of the selected valve.")

    @property
    def is_running(self) -> bool:
        return self._thread is not None or self.pulse_test_running

    @property
    def pulse_test_running(self) -> bool:
        """Whether OUR queued pulse job is the one the engine is currently
        running -- distinct from is_running, which also covers Duty mode's
        thread. Lets MainWindow report an accurate hardware-lock reason
        instead of a generic 'automation running' when it's really this
        panel's own sweep test."""
        return self._pulse_job_active and self._engine.is_running

    # -- duty mode: start/stop -------------------------------------------------
    def _start_duty(self):
        if self._thread is not None or not self._start_allowed:
            return
        label = self.flow_combo.currentData()
        if not self._hw.actuation_lock.acquire(blocking=False):
            QMessageBox.warning(
                self, "Hardware in use",
                "Hardware is in use elsewhere (automation or another control "
                "is running). Wait for it to finish, or abort it, before "
                "pulsing the selected valve.")
            return
        try:
            valve = require_test_valve(self._hw, label)
        except FillTestError as e:
            self._hw.actuation_lock.release()
            QMessageBox.warning(self, "Cannot start manual duty", str(e))
            return
        self._duty_percent = self.duty_field.value()
        self._period_sec = self.period_field.value()
        self._switch_sec = self.switch_field.value()

        self._stop_event = threading.Event()
        self.duty_start_btn.setEnabled(False)
        self.duty_stop_btn.setEnabled(True)
        self.mode_combo.setEnabled(False)
        self.flow_combo.setEnabled(False)
        self.duty_status_label.setText(f"Running {label}...")
        self.duty_status_label.setStyleSheet("")
        self._log(f"{label} manual duty started at {self._duty_percent:g}%.")
        self._thread = threading.Thread(target=self._run_worker, args=(valve,),
                                        daemon=True, name=f"{label}-duty")
        self.running_changed.emit(True)
        self._thread.start()

    def _stop_duty(self):
        if self._stop_event is not None:
            self._stop_event.set()
            self.duty_status_label.setText("Stopping...")
            self.duty_stop_btn.setEnabled(False)

    # -- duty mode: worker thread -----------------------------------------------
    def _run_worker(self, valve):
        error_message = ""
        try:
            spt = self._hw["SPT"]
            self._check_ceiling(spt, valve)
            while not self._stop_event.is_set():
                self._pulse(valve, spt, self._duty_percent / 100.0,
                           self._period_sec, self._switch_sec)
                self._status.emit(
                    f"Running {valve.label}: duty={self._duty_percent:g}%   "
                    f"pressure={self._safe_read(spt):g} Torr")
        except _CeilingBreach as e:
            error_message = str(e)
            self._log(f"{valve.label} manual duty HARD FAULT: {e}")
        except Exception as e:
            error_message = str(e)
            self._log(f"{valve.label} manual duty stopped: {e}")
        finally:
            try:
                valve.default()
            except Exception as e:
                self._log(f"{valve.label} close FAILED after manual duty: {e}")
            self._hw.actuation_lock.release()
        self._finished.emit(error_message)

    def _pulse(self, valve, spt, duty, period, switch):
        if duty <= 0.0:
            valve.default()
            self._wait(period)
            self._check_ceiling(spt, valve)
            return
        switch = min(switch, period) if switch > 0 else period
        if duty >= 1.0:
            valve.elevate()
            remaining = period
            while remaining > 1e-9 and not self._stop_event.is_set():
                this_switch = min(switch, remaining)
                self._wait(this_switch)
                self._check_ceiling(spt, valve)
                remaining -= this_switch
            return
        remaining = period
        while remaining > 1e-9 and not self._stop_event.is_set():
            this_switch = min(switch, remaining)
            on_t = duty * this_switch
            off_t = this_switch - on_t
            valve.elevate()
            self._wait(on_t)
            valve.default()
            self._wait(off_t)
            self._check_ceiling(spt, valve)
            remaining -= this_switch

    def _wait(self, seconds):
        if seconds > 0:
            self._stop_event.wait(seconds)

    def _safe_read(self, spt):
        pressure = spt.read()
        return pressure if pressure is not None else float("nan")

    def _check_ceiling(self, spt, valve):
        pressure = spt.read()
        if pressure is not None and pressure > ABSOLUTE_PRESSURE_CEILING_TORR:
            try:
                valve.default()
            except Exception as e:
                self._log(f"{valve.label} close FAILED during ceiling breach: {e}")
            raise _CeilingBreach(
                f"SPT read {pressure:g} Torr, above the "
                f"{ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr absolute ceiling -- "
                f"commanded {valve.label} closed.")

    # -- duty mode: signal handlers (main thread) --------------------------
    def _on_status(self, text):
        self.duty_status_label.setText(text)

    def _on_finished(self, error_message):
        self._thread = None
        self._stop_event = None
        self.duty_stop_btn.setEnabled(False)
        self.mode_combo.setEnabled(True)
        self.flow_combo.setEnabled(True)
        self._update_actions()
        if error_message:
            self.duty_status_label.setText(f"Stopped: {error_message}")
            self.duty_status_label.setStyleSheet(f"color: {theme.error()};")
        else:
            self.duty_status_label.setText("Idle.")
            self.duty_status_label.setStyleSheet("")
        self._log("Gas flow manual duty stopped.")
        self.running_changed.emit(False)

    # -- pulse mode: queue / abort -------------------------------------------
    def _start_pulse_test(self):
        if self._pulse_job is not None:
            return
        flow_valve = self.flow_combo.currentData()
        if reason := valve_unavailable_reason(self._hw, flow_valve):
            QMessageBox.warning(self, "Invalid settings", reason)
            return
        gas = self.gas_combo.currentData()
        if not gas:
            QMessageBox.warning(self, "Invalid settings", "No supply valve selected -- "
                               "check the Relay Map has a component with the "
                               "'supply' role.")
            return
        try:
            durations = self._parse_durations(self.pulse_durations_field.text())
        except ValueError as e:
            QMessageBox.warning(self, "Invalid pulse durations", str(e))
            return
        if not durations:
            QMessageBox.warning(self, "Invalid pulse durations",
                               "Enter at least one pulse duration.")
            return

        cfg = PulseCharacterizationConfig(
            supply_valve=gas,
            flow_valve=flow_valve,
            open_secs=durations,
            settle_sec=self.pulse_settle_field.value(),
            repeats=self.pulse_trials_field.value(),
            manifold_fill_wait_sec=self.pulse_fill_wait_field.value(),
        )

        csv_path = pulse_characterization_log.csv_path()
        if self._engine.ctx.simulate:
            csv_path = csv_path.parent / "virtual" / csv_path.name
        self._pulse_job_runner = PulseCharacterizationJobRunner(
            cfg, log_fn=self._log, sample_fn=self._pulse_point.emit,
            csv_path=csv_path)
        job = build_pulse_characterization_job(cfg, self._pulse_job_runner)
        self._pulse_job = job
        self._pulse_job_active = False
        self._update_actions()

        n = len(durations) * max(1, cfg.repeats)
        self._log(f"Queued pulse test: {gas} via {flow_valve}, {n} pulse(s) "
                  f"({', '.join(f'{d:g}s' for d in durations)} x{cfg.repeats})")
        self._engine.enqueue_job(job)
        self.pulse_summary_label.setText("Queued...")
        self.pulse_status_label.setText(
            "Queued — see the Job Queue panel. It starts when the hardware "
            "is free; abort it from there or with Abort.")
        self.pulse_status_label.setStyleSheet("")
        self.running_changed.emit(True)

    def _abort_pulse_test(self):
        self._engine.abort_current_subprocess()
        self.pulse_status_label.setText("Abort requested...")
        self.pulse_abort_btn.setEnabled(False)

    def _on_pulse_point(self, point):
        delta_txt = f"{point.delta_torr:+.3f} Torr" if point.delta_torr is not None else "n/a"
        self.pulse_status_label.setText(
            f"t={point.t:6.1f}s   pulse={point.open_sec:.3f}s   delta-P={delta_txt}")

    # -- pulse mode: engine wiring (mirrors gui/fill_test_panel.py) -----------
    def on_engine_queue_changed(self):
        if self._pulse_job is not None and not self._pulse_job_active and not any(
                job is self._pulse_job for job in self._engine.queued_jobs()):
            self._pulse_job = self._pulse_job_runner = None
            self.pulse_status_label.setText("Pulse test removed from queue.")
            self.pulse_summary_label.setText("No result.")
            self._update_actions()

    def on_engine_step_started(self, job_name, step_name):
        if self._pulse_job is None or job_name != self._pulse_job.name:
            return
        self._pulse_job_active = True
        self.pulse_abort_btn.setEnabled(True)
        self.pulse_status_label.setText(f"Running — {step_name}")
        self.pulse_status_label.setStyleSheet("")

    def on_engine_running_changed(self, running):
        pours = bool(running and self._pulse_job_active)
        self.pulse_abort_btn.setEnabled(pours)
        if not running and self._pulse_job_runner is not None and self._pulse_job_active:
            job_runner, self._pulse_job_runner = self._pulse_job_runner, None
            self._pulse_job = None
            self._pulse_job_active = False
            self._update_actions()
            self.running_changed.emit(False)
            self._on_pulse_test_finished(job_runner)

    def _on_pulse_test_finished(self, job_runner):
        result = job_runner.result
        if result is None:
            self.pulse_status_label.setText(
                "Stopped before the sweep completed — see the log.")
            self.pulse_status_label.setStyleSheet(f"color: {theme.error()};")
            self.pulse_summary_label.setText("No result.")
            return

        headline = {
            "completed": "Completed.",
            "aborted": "Stopped by operator.",
            "error": "Could not run -- see message.",
            "ceiling_breach": "Absolute pressure ceiling breached -- see log.",
        }.get(result.stopped_reason, result.stopped_reason)
        self.pulse_status_label.setText(headline)
        self.pulse_status_label.setStyleSheet(
            f"color: {theme.success()};" if result.stopped_reason == "completed" else
            (f"color: {theme.error()};" if result.stopped_reason in ("error", "ceiling_breach")
             else f"color: {theme.warning()};"))

        pts = result.points
        lines = [f"{job_runner.config.flow_valve}: {headline}",
                 f"{len(pts)} pulse(s) measured."]
        valid = [p for p in pts if p.delta_torr is not None]
        by_dur = {}
        for p in valid:
            by_dur.setdefault(p.open_sec, []).append(p.delta_torr)
        for dur in sorted(by_dur):
            deltas = by_dur[dur]
            mean = sum(deltas) / len(deltas)
            spread = (f" (n={len(deltas)}, {min(deltas):.3f}–{max(deltas):.3f})"
                     if len(deltas) > 1 else "")
            lines.append(f"  {dur:.3f}s -> {mean:+.3f} Torr avg{spread}")
        if job_runner.csv_path is not None:
            lines.append(f"Logged to {job_runner.csv_path}")
        if job_runner.evacuation_count == 1:
            lines.append("Chamber was above the evacuation trigger once -- "
                         "evacuated via Appendix D.")
        elif job_runner.evacuation_count > 1:
            lines.append(f"Chamber was above the evacuation trigger "
                         f"{job_runner.evacuation_count} times -- evacuated "
                         f"via Appendix D each time.")
        if job_runner.evacuation_error:
            lines.append(f"Evacuation attempt FAILED: {job_runner.evacuation_error}")
        summary = "\n".join(lines)
        self.pulse_summary_label.setText(summary)
        self._log("Pulse characterization: " + "; ".join(lines[:2]))

        if result.stopped_reason == "error":
            QMessageBox.warning(self, "Pulse test could not run", result.error_message)
            return
        QMessageBox.information(self, "Pulse test finished", summary)
