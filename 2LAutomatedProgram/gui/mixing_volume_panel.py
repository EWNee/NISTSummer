"""Mixing Volume tab: measure how big the mixing line's dead volume is
relative to the chamber, and persist the result as the rig's overfill factor.

WHAT THIS TAB IS FOR. Gas dosed into the chamber expands into the mixing line
the moment Appendix E opens it, so the chamber reads LOWER after mixing than it
was filled to -- by a factor set by the plumbing. This tab measures that
factor: evacuate the line, fill to a target, mix, compare. The number it
produces is not a curiosity; it is what a future fill scheme will use to
deliberately OVERFILL so the pressure lands where the recipe wanted it AFTER
mixing. See core/mixing_volume.py for the physics and the accessor that seam
uses, and core/mixing_volume_runner.py for the sequence.

WHY THE CONTROLS ARE THE ONES THEY ARE. Repeat count exists because one
measurement tells you nothing about repeatability. Every cycle re-runs Appendix
D first, so the N cycles are N independent measurements of the same quantity:
the stored factor is their mean, and their SPREAD is what says whether to
believe it. There is deliberately no "evacuate only once" switch -- with a line
still holding the previous cycle's gas the drop shrinks every cycle, so that
setting would quietly measure something that is not a volume ratio at all. An
option that returns the wrong quantity is a trap, not a feature.

This panel is config + lifecycle + display only; every decision about what is a
valid measurement lives in the runner, so a headless caller gets the same
answers. Threading and hardware exclusion mirror gui/fill_test_panel.py exactly:
the run happens on its own thread, samples come back as Qt signals, the panel
refuses to start while automation is running, and the runner takes
Hardware.actuation_lock non-blocking underneath that.
"""

from __future__ import annotations


from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import mixing_volume, run_artifacts
from core.mixing_volume_runner import (
    MixingVolumeConfig,
    format_lab_note,
)
from procedures.mixing_volume_job import (
    MixingVolumeRecorder,
    build_mixing_volume_job,
)
from gui import theme

_STOP_REASON_TEXT = {
    "complete": "Measurement complete.",
    "aborted": "Stopped by operator -- cycles already completed were still logged.",
    "vacuum_not_reached": "The mixing line did not start empty enough; no ratio "
                          "was recorded (a partially full line reads as a "
                          "smaller dead volume than the real one).",
    "ceiling_breach": "HARD FAULT: SPT went above the absolute pressure ceiling.",
    "error": "Could not run -- see message.",
}

# "Target (Torr)" earns its place even on a single-pressure run: it is what
# makes a sweep's rows readable at a glance, and on a plain run it confirms
# each cycle actually filled to what was asked.
_COLUMNS = ("Cycle", "Target (Torr)", "Start vacuum (Torr)", "P_before (Torr)",
            "P_after (Torr)", "Drop (Torr)", "P_before/P_after",
            "V_line/V_chamber")


class MixingVolumePanel(QWidget):
    cycle_ready = Signal(object)        # MixingCycle, as each cycle finishes
    run_started = Signal()
    run_finished = Signal(object)       # MixingVolumeResult
    running_changed = Signal(bool)      # for MainWindow to lock manual control etc.
    note_ready = Signal(str)            # a lab_notes.md summary block

    def __init__(self, hw, engine, *, simulate=False, log_fn=None, parent=None):
        super().__init__(parent)
        self._hw = hw
        self._engine = engine
        self._simulate = simulate
        self._log = log_fn or (lambda m: None)
        # The queued job's recorder while OUR job is pending/running, else None.
        # The panel owns no thread: ProcedureEngine runs the work.
        self._recorder = None
        self._job_name = None
        # Set once OUR job actually starts a step. on_engine_running_changed
        # fires for EVERY job the engine runs, so without this a recipe
        # finishing while our measurement is still queued would publish an
        # empty result and clear the panel.
        self._job_active = False
        self._chart = None

        root = QVBoxLayout(self)

        note = QLabel(
            "Measures the <b>mixing line's volume relative to the chamber</b>. "
            "Each cycle: fill the chamber to the target, run the mixing line, "
            "and compare the pressure before and after — the gas expands into "
            "the line, so P<sub>before</sub>/P<sub>after</sub> gives "
            "V<sub>line</sub>/V<sub>chamber</sub> (Boyle's law). The chamber "
            "and line are evacuated (Appendix D) at the start of <b>every</b> "
            "cycle so the line always starts empty; without that the ratio "
            "comes out plausibly but wrongly small.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.hint()};")
        root.addWidget(note)

        if self._simulate:
            sim_note = QLabel(
                "Running in <b>--simulate</b>: every sensor wait short-circuits "
                "to one static injected value, so P<sub>before</sub> and "
                "P<sub>after</sub> come out equal and the ratio is an artefact "
                "of the simulation. The sequence and this table still work, but "
                "nothing is written to the CSV history or the stored factor.")
            sim_note.setWordWrap(True)
            sim_note.setStyleSheet(f"color: {theme.warning()};")
            root.addWidget(sim_note)

        root.addWidget(self._build_config_box())
        root.addWidget(self._build_run_box())
        root.addWidget(self._build_results_box(), stretch=1)
        root.addWidget(self._build_factor_box())

        self.cycle_ready.connect(self._on_cycle)
        self.run_finished.connect(self._on_finished)
        self.refresh_stored_factor()

    # -- config ---------------------------------------------------------------
    def _build_config_box(self):
        box = QGroupBox("Measurement")
        form = QFormLayout(box)

        row = QHBoxLayout()
        self.gas_combo = QComboBox()
        row.addWidget(self.gas_combo, stretch=1)
        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setFixedWidth(30)
        self.refresh_btn.setToolTip("Re-read supply valves from the Relay Map.")
        self.refresh_btn.clicked.connect(self.refresh_gas_valves)
        row.addWidget(self.refresh_btn)
        form.addRow("Fill with:", row)
        self.refresh_gas_valves()

        self.target_field = QLineEdit("100")
        self.target_field.setToolTip(
            "Chamber pressure to fill to before each mix — one value, or a "
            "comma-separated list to SWEEP (e.g. 100, 150, 200).\n\n"
            "The measured ratio should not depend on this at all: it is a "
            "ratio of volumes. So a sweep is not more measurements of the "
            "number, it is a test OF the number — if the ratio drifts with "
            "pressure, the Boyle's-law model is missing something real "
            "(adsorption, gauge non-linearity, a pressure-dependent leak) and "
            "the per-pressure means will show it.\n\n"
            "The repeat count below applies at EACH pressure, run grouped in "
            "the order given.")
        self.target_field.textChanged.connect(self._refresh_target_preview)
        form.addRow("Fill target(s):", self.target_field)

        self.target_preview = QLabel()
        self.target_preview.setWordWrap(True)
        self.target_preview.setStyleSheet(f"color: {theme.hint()};")
        form.addRow("", self.target_preview)

        self.mix_field = self._spin(1.0, 3600.0, 120.0, 0, " s")
        self.mix_field.setToolTip(
            "How long the mixing pump runs each cycle (overrides "
            "run_mixing_line.mix_duration_sec for this test only). Appendix E "
            "then waits for the pressure to stop drifting before the reading "
            "is taken, so this is mixing time, not settling time.")
        form.addRow("Mixing duration:", self.mix_field)

        self.cycles_field = QSpinBox()
        self.cycles_field.setRange(1, 50)
        self.cycles_field.setValue(3)
        self.cycles_field.setToolTip(
            "Fill-then-mix cycles to run AT EACH fill target. Each one starts "
            "with its own Appendix D pumpdown, so they are independent repeats "
            "of the same measurement: the stored factor is their mean and their "
            "spread is your repeatability figure. Costs one full pumpdown per "
            "cycle, so a 3-pressure sweep at 3 cycles is 9 pumpdowns.")
        self.cycles_field.valueChanged.connect(self._refresh_target_preview)
        form.addRow("Repeat count (per target):", self.cycles_field)

        default_vac = self._timings().get("global", {}).get("vacuum_threshold_torr", 4.6)
        self.vacuum_field = self._spin(0.001, 100.0, float(default_vac), 3, " Torr")
        self.vacuum_field.setToolTip(
            "The run is failed outright if the pumpdown does not get the line "
            "below this. Gas left in the line makes the measured drop smaller "
            "than the true dead volume — a wrong answer that looks perfectly "
            "reasonable, which is why this is a hard gate rather than a "
            "warning. Defaults to global.vacuum_threshold_torr from "
            "timings.yaml.")
        form.addRow("Required starting vacuum:", self.vacuum_field)
        self._refresh_target_preview()
        return box

    def _timings(self):
        return getattr(self._engine, "timings", None) or {}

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

    # -- fill targets ----------------------------------------------------------
    # Bounds mirror what the old spinbox enforced; the runner re-checks every
    # target against the absolute ceiling anyway (that limit is not the GUI's
    # to relax), so this is about giving a typo an immediate answer rather than
    # one made after the hardware lock is taken.
    _TARGET_MIN_TORR = 0.01
    _TARGET_MAX_TORR = 400.0

    def _parse_targets(self):
        """The typed targets as a list of floats.

        Raises ValueError with a message meant for the operator -- this is the
        one free-text field on the panel, so it is the one place a typo can
        reach the runner as something other than a number."""
        text = self.target_field.text().strip()
        if not text:
            raise ValueError("Enter a fill target, or several separated by "
                             "commas (e.g. 100, 150, 200).")
        targets = []
        for chunk in text.replace(";", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                value = float(chunk)
            except ValueError:
                raise ValueError(f"{chunk!r} is not a number. Enter one target "
                                 "or a comma-separated list, e.g. 100, 150, 200.")
            if not (self._TARGET_MIN_TORR <= value <= self._TARGET_MAX_TORR):
                raise ValueError(
                    f"{value:g} Torr is outside the allowed "
                    f"{self._TARGET_MIN_TORR:g}–{self._TARGET_MAX_TORR:g} Torr "
                    "range for a fill target.")
            targets.append(value)
        if not targets:
            raise ValueError("No fill targets entered.")
        return targets

    def _refresh_target_preview(self, *_):
        """Say exactly what will run, before it runs. A sweep's cost is the
        thing most worth seeing up front: one pumpdown per cycle per pressure
        adds up fast, and the number of cycles is not obvious from a list."""
        try:
            targets = self._parse_targets()
        except ValueError as e:
            self.target_preview.setText(f"⚠ {e}")
            self.target_preview.setStyleSheet(f"color: {theme.warning()};")
            return
        cycles = self.cycles_field.value()
        self.target_preview.setStyleSheet(f"color: {theme.hint()};")
        if len(targets) == 1:
            self.target_preview.setText(
                f"{cycles} cycle(s) at {targets[0]:g} Torr — {cycles} pumpdown(s).")
            return
        total = cycles * len(targets)
        self.target_preview.setText(
            "Sweep: " + " → ".join(f"{t:g}" for t in targets) +
            f" Torr, {cycles} cycle(s) each = {total} cycles, {total} pumpdown(s). "
            "The ratio should come out the same at every pressure.")

    def _spin(self, lo, hi, default, decimals, suffix=""):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setValue(default)
        if suffix:
            s.setSuffix(suffix)
        return s

    # -- run ------------------------------------------------------------------
    def _build_run_box(self):
        box = QGroupBox("Run")
        outer = QVBoxLayout(box)

        row = QHBoxLayout()
        self.start_btn = QPushButton("Add Mixing Volume Test to Queue")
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
        return box

    def _build_results_box(self):
        box = QGroupBox("This session")
        outer = QVBoxLayout(box)

        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        outer.addWidget(self.table)

        self.summary_label = QLabel("No run yet.")
        self.summary_label.setWordWrap(True)
        outer.addWidget(self.summary_label)

        self.csv_label = QLabel(f"Every cycle is appended to {mixing_volume.csv_path()} "
                                "(kept across sessions, so runs accumulate).")
        self.csv_label.setWordWrap(True)
        self.csv_label.setStyleSheet(f"color: {theme.hint()};")
        outer.addWidget(self.csv_label)
        return box

    def _build_factor_box(self):
        box = QGroupBox("Stored factor")
        outer = QVBoxLayout(box)

        self.factor_label = QLabel()
        self.factor_label.setWordWrap(True)
        outer.addWidget(self.factor_label)

        hint = QLabel(
            "Persisted to " + str(mixing_volume.store_path()) + ". A fill "
            "scheme reads it with <code>core.mixing_volume.overfill_target_torr"
            "(wanted_torr)</code> — nothing calls that yet, deliberately: "
            "measuring the rig and changing what every recipe actually puts in "
            "the chamber are separate decisions.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {theme.hint()};")
        outer.addWidget(hint)
        return box

    def refresh_stored_factor(self):
        factor = mixing_volume.load_factor()
        if factor is None:
            self.factor_label.setText(
                "No measurement stored yet — a fill scheme asking for the "
                "overfill factor gets 1.0 (i.e. today's behaviour, no overfill).")
            self.factor_label.setStyleSheet(f"color: {theme.hint()};")
            return
        self.factor_label.setText(
            f"V_line/V_chamber = <b>{factor.volume_ratio:.4f}</b>  →  overfill "
            f"factor <b>{factor.pressure_ratio:.4f}×</b> "
            f"(e.g. fill to {factor.overfill_target_torr(100.0):.1f} Torr to land "
            f"on 100 Torr after mixing).<br>"
            f"Measured {factor.measured_at or 'at an unknown time'} from "
            f"{factor.cycles_used} valid cycle(s) "
            # target_torr is None when the run SWEPT several pressures -- there
            # was no single target to name, and the note carries the list.
            + (f"at {factor.target_torr:g} Torr " if factor.target_torr else "")
            + f"using {factor.fill_scheme or 'an unnamed scheme'} "
            f"({factor.spread_text()})."
            + (f"<br><i>{factor.note}</i>" if factor.note else ""))
        self.factor_label.setStyleSheet("")

    # -- lifecycle -------------------------------------------------------------
    def _collect_config(self) -> MixingVolumeConfig:
        gas = self.gas_combo.currentData()
        if not gas:
            raise ValueError("No supply valve selected -- check the Relay Map "
                             "has a component with the 'supply' role.")
        targets = self._parse_targets()
        return MixingVolumeConfig(
            supply_valve=gas,
            # A single target stays a plain single-pressure run; the sweep list
            # is only populated when there really is more than one, so nothing
            # downstream has to special-case a one-element sweep.
            target_pressure_torr=targets[0],
            target_pressures_torr=targets if len(targets) > 1 else None,
            mix_duration_sec=self.mix_field.value(),
            cycles=self.cycles_field.value(),
            start_vacuum_threshold_torr=self.vacuum_field.value(),
        )

    def _start(self):
        """Queue the measurement. It does NOT start here.

        This tab used to run the measurement on its own thread, which meant it
        had to refuse outright whenever automation held the hardware. It is now
        a Job like any other: it goes on the ProcedureEngine's queue and runs
        when the hardware is free, so it can be lined up behind a running
        experiment instead of being retried by hand. That also removes the
        second thread that actuated relays -- there is one now."""
        try:
            cfg = self._collect_config()
        except ValueError as e:
            QMessageBox.warning(self, "Invalid settings", str(e))
            return

        self._config = cfg
        # The recorder is what carries the measurement across the job's steps
        # and back to this panel; the job itself is just the sequence.
        self._recorder = MixingVolumeRecorder(
            cfg, cycle_fn=self.cycle_ready.emit, log_fn=self._log,
            simulate=self._simulate)
        job = build_mixing_volume_job(cfg, self._recorder)
        self._job_name = job.name
        self._job_active = False

        self.table.setRowCount(0)
        if self._chart is not None:
            self._chart.start_run()
        target_text = (", ".join(f"{t:g}" for t in cfg.targets) + " Torr (swept)"
                       if cfg.is_sweep else f"{cfg.target_pressure_torr:g} Torr")
        self._log(f"Queued mixing-volume test: {cfg.total_cycles} cycle(s), "
                  f"{cfg.supply_valve} -> {target_text}, "
                  f"mixing {cfg.mix_duration_sec:g}s each "
                  f"({len(job.steps)} sub-processes).")
        self._engine.enqueue_job(job)
        self.run_started.emit()
        self.status_label.setText(
            "Queued — see the Job Queue panel. It starts when the hardware is "
            "free; abort or reorder it from there.")
        self.status_label.setStyleSheet("")
        self.summary_label.setText("Queued...")

    @property
    def is_running(self) -> bool:
        """Whether THIS panel's job is the one the engine is running. The panel
        no longer owns a thread, so this is a question about the engine."""
        return bool(self._job_name) and self._engine.is_running

    def _stop(self):
        """Abort through the engine -- it owns the running step. Mirrors the
        Job Queue panel's Abort button rather than adding a second way to stop
        the same work."""
        self._engine.abort_current_subprocess()
        self.status_label.setText("Abort requested...")
        self.stop_btn.setEnabled(False)

    def attach_chart(self, chart):
        """MainWindow owns the chart; the panel borrows its figure to save the
        run, and forwards cycles to it as they finish."""
        self._chart = chart

    def _save_artifacts(self, result):
        """Persist the per-cycle chart AND the settings behind it. Same reason
        as the fill test: the numbers are meaningless later without the fill
        target(s), mix duration, vacuum gate and scheme that produced them."""
        cfg = self._config
        if cfg is None:
            return
        factor = result.factor
        params = {
            "test": "mixing_volume",
            "supply_valve": cfg.supply_valve,
            "targets_torr": list(cfg.targets),
            "swept": cfg.is_sweep,
            "cycles_per_target": cfg.cycles,
            "total_cycles": cfg.total_cycles,
            "mix_duration_sec": cfg.mix_duration_sec,
            "start_vacuum_threshold_torr": cfg.start_vacuum_threshold_torr,
            "fill_scheme": result.fill_scheme,
            "fill_scheme_source": result.fill_scheme_source,
            "simulate": self._simulate,
            "result": {
                "stopped_reason": result.stopped_reason,
                "start_vacuum_torr": result.start_vacuum_torr,
                "volume_ratio_mean": result.volume_ratio,
                "cycles_used": len(result.usable_cycles),
                "cycles_total": len(result.cycles),
                "per_target_mean": {
                    f"{t:g}": sum(g) / len(g)
                    for t, g in result.ratios_by_target().items()},
                "csv_path": result.csv_path,
                "error_message": result.error_message,
            },
            "cycles": [
                {"index": c.index, "target_torr": c.target_torr,
                 "cycle_at_target": c.cycle_at_target,
                 "start_vacuum_torr": c.start_vacuum_torr,
                 "p_before_torr": c.p_before_torr,
                 "p_after_torr": c.p_after_torr,
                 "volume_ratio": c.volume_ratio}
                for c in result.cycles],
            "stored_factor": (None if factor is None else
                              {"volume_ratio": factor.volume_ratio,
                               "pressure_ratio": factor.pressure_ratio,
                               "spread": factor.spread_text()}),
        }
        figure = getattr(self._chart, "figure", None)
        out = run_artifacts.save_mixing_volume_run(
            params, figure=figure, label=cfg.supply_valve)
        if out.get("error"):
            self._log(f"Could not save mixing-volume artifacts: {out['error']}")
        elif out.get("png"):
            self._log(f"Saved chart + parameters: {out['png'].name} / "
                      f"{out['json'].name} in {out['png'].parent}")
        elif out.get("json"):
            self._log(f"Saved parameters: {out['json']}")

    def on_engine_step_started(self, job_name, step_name):
        """Live progress for a queued measurement. This is what keeps the tab a
        readout while the ENGINE does the work: each sub-process the job
        reaches is echoed here, so the operator can watch it from this tab
        instead of switching to the Job Queue."""
        if job_name != self._job_name:
            return
        self._job_active = True
        self.status_label.setText(f"Running — {step_name}")
        self.status_label.setStyleSheet("")

    def on_engine_running_changed(self, running):
        """Wired by MainWindow to the engine bridge. Queuing is always allowed
        now -- that is the point of a queue -- so this only tracks whether OUR
        job is the one running, for the Stop button and for publishing the
        result when it ends."""
        ours = bool(running and self._job_active)
        self.stop_btn.setEnabled(ours)
        self.running_changed.emit(ours)
        if not running and self._recorder is not None and self._job_active:
            recorder, self._recorder = self._recorder, None
            self._job_name = None
            self._job_active = False
            self.run_finished.emit(recorder.result)

    # -- signal handlers -------------------------------------------------------
    def _on_cycle(self, cycle):
        if self._chart is not None:
            self._chart.add_cycle(cycle)
        row = self.table.rowCount()
        self.table.insertRow(row)
        ratio = cycle.volume_ratio
        values = (
            str(cycle.index),
            _fmt(cycle.target_torr),
            _fmt(cycle.start_vacuum_torr),
            _fmt(cycle.p_before_torr),
            _fmt(cycle.p_after_torr),
            _fmt(cycle.delta_torr),
            _fmt(cycle.pressure_ratio, 4),
            _fmt(ratio, 4),
        )
        for col, text in enumerate(values):
            self.table.setItem(row, col, QTableWidgetItem(text))
        self.table.scrollToBottom()
        self.status_label.setText(
            f"Cycle {cycle.index} done: {_fmt(cycle.p_before_torr)} → "
            f"{_fmt(cycle.p_after_torr)} Torr"
            + (f", V_line/V_chamber = {ratio:.4f}" if ratio is not None else ""))

    def _on_finished(self, result):
        # Start stays enabled: queuing another measurement while one runs is
        # allowed now, which is the whole point of going through the queue.
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        if self._chart is not None:
            self._chart.flush_now()
        self._save_artifacts(result)
        self.running_changed.emit(False)

        headline = _STOP_REASON_TEXT.get(result.stopped_reason, result.stopped_reason)
        self.status_label.setText(headline)
        self.status_label.setStyleSheet(
            f"color: {theme.success()};" if result.ok else
            (f"color: {theme.error()};"
             if result.stopped_reason in ("error", "ceiling_breach")
             else f"color: {theme.warning()};"))

        lines = [headline]
        if result.start_vacuum_torr is not None:
            lines.append(f"Starting vacuum: {result.start_vacuum_torr:g} Torr")
        lines.append(f"Filled using: {result.fill_scheme or 'unknown'}")
        ratio = result.volume_ratio
        if ratio is not None:
            spread = (result.factor.spread_text() if result.factor is not None
                      else f"{len(result.usable_cycles)} valid cycle(s)")
            lines.append(f"V_line/V_chamber = {ratio:.4f} (overfill factor "
                         f"{ratio + 1.0:.4f}x) — mean of {spread}; "
                         f"{len(result.usable_cycles)} of {len(result.cycles)} "
                         f"cycle(s) usable")
        elif result.cycles:
            lines.append("No cycle in this run was a valid dead-volume "
                         "measurement; the stored factor is unchanged.")
        if result.error_message:
            lines.append(result.error_message)
        if result.csv_path:
            lines.append(f"Logged to {result.csv_path}")
        self.summary_label.setText("\n".join(lines))
        self._log("Mixing volume test: " + "; ".join(lines))
        self.refresh_stored_factor()

        if result.cycles:
            self.note_ready.emit(format_lab_note(result, self._config))
        if result.stopped_reason in ("error", "ceiling_breach"):
            QMessageBox.warning(self, "Mixing volume test stopped",
                                result.error_message or headline)


def _fmt(value, decimals=3):
    if value is None:
        return "--"
    return f"{value:.{decimals}f}"
