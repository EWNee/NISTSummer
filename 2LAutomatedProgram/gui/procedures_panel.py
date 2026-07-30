"""Procedures tab: start a session, end a session, and everything in between.

Replaces the retired Recipe Configurator's Subprocess Library. The old panel
listed all seventeen appendices as one flat, collapsed-by-default list, which
buried the two things actually done most often -- bringing the rig up and
shutting it down -- among fourteen things done rarely.

Three groups, in the order a session runs:

  - Start of session: the whole Startup Sequence as one button, plus the
    individual checks/bleeds it is made of.
  - End of session:   the whole End Sequence as one button, plus cleanup.
  - Other:            the remaining appendices and the two mid-experiment master
                      phases, collapsed -- available, not in the way.

The Relay Map lives here too, collapsed at the bottom: it is rig setup, same
category as the rest of this tab, but rare enough that it should not be a tab of
its own competing with the run workflow.

STARTUP AND GAS LINES. Startup Sequence bleeds one reactant line (Appendix L)
per gas in use. With the Recipe Builder gone there is no separate place to type
that list, so it comes from whatever the Equivalence Sweep is currently
configured with -- configure the sweep, then queue Startup, and it bleeds
exactly the lines that run will use. The button says which valves it resolved to
so this is never a silent guess.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui import theme
from gui.kv_parse import parse_kv
from procedures.appendix_map import APPENDIX_MAP
from procedures.jobs import Job, RecipeParams, appendix_step

# Which appendices belong to bringing the rig up vs. shutting it down. Anything
# not listed lands in "Other". Letters, not module names, so this reads the same
# way as the procedure document.
_STARTUP_LETTERS = ["O", "N", "L", "M", "A", "B"]
_END_LETTERS = ["P", "Q", "C", "R"]


class ProceduresPanel(QWidget):
    def __init__(self, engine, sweep_builder=None, timing_panel=None,
                 relay_map_panel=None, log_fn=None, parent=None):
        super().__init__(parent)
        self._engine = engine
        self._sweep = sweep_builder
        self._timing_panel = timing_panel
        self._log = log_fn or (lambda m: None)

        root = QVBoxLayout(self)
        root.addWidget(self._build_startup_box())
        root.addWidget(self._build_end_box())
        root.addWidget(self._build_other_box())

        if relay_map_panel is not None:
            relay_box = QGroupBox("Relay / Role Map (rig wiring)")
            relay_box.setCheckable(True)
            relay_box.setChecked(False)
            relay_layout = QVBoxLayout(relay_box)
            relay_layout.addWidget(relay_map_panel)
            relay_map_panel.setVisible(False)
            relay_box.toggled.connect(relay_map_panel.setVisible)
            root.addWidget(relay_box)

        root.addStretch(1)

    # -- shared -------------------------------------------------------------
    def _timing_overrides(self):
        """Honour whatever overrides the Sweep tab currently has set."""
        if self._timing_panel is None:
            return {}
        return self._timing_panel.collect_overrides()

    def _enqueue(self, name, steps):
        job = Job(name=name, steps=steps, timing_overrides=self._timing_overrides())
        self._engine.enqueue_job(job)
        self._log(f"Queued job '{job.name}' ({len(job.steps)} step(s)).")

    def _startup_params(self) -> RecipeParams:
        """Gas targets for the line-bleed steps, sourced from the sweep."""
        valves = []
        if self._sweep is not None:
            try:
                valves = self._sweep.configured_valves()
            except Exception as e:
                self._log(f"Could not read valves from the sweep ({e}); "
                          f"queueing Startup with no line bleeds.")
        # Pressure is irrelevant to Appendix L -- it only bleeds the line -- but
        # gas_targets is the shape startup_sequence.build_steps expects.
        return RecipeParams(
            gas_targets=[{"gas_valve": v, "target_pressure_torr": 0.0} for v in valves],
            timing_overrides=self._timing_overrides(),
        )

    def _valve_summary(self):
        if self._sweep is None:
            return "no sweep configured"
        try:
            valves = self._sweep.configured_valves()
        except Exception:
            return "sweep not readable"
        return ", ".join(valves) if valves else "none — configure the sweep first"

    # -- start of session ----------------------------------------------------
    def _build_startup_box(self):
        box = QGroupBox("Start of session")
        layout = QVBoxLayout(box)

        row = QHBoxLayout()
        btn = QPushButton("Queue Full Startup Sequence")
        btn.setToolTip("Signal conditioners, default-state check, solenoid and pump "
                       "checks, reactant-line bleeds, liquid purge, air flush, vacuum "
                       "test, and the ignition-system prep prompts.")
        btn.clicked.connect(self._add_startup_sequence)
        row.addWidget(btn)
        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setFixedWidth(30)
        self.refresh_btn.setToolTip("Re-read the valve list from the Equivalence Sweep tab.")
        self.refresh_btn.clicked.connect(self.refresh)
        row.addWidget(self.refresh_btn)
        layout.addLayout(row)

        self.valve_label = QLabel()
        self.valve_label.setStyleSheet(f"color: {theme.hint()};")
        self.valve_label.setWordWrap(True)
        layout.addWidget(self.valve_label)

        layout.addWidget(self._build_appendix_grid(_STARTUP_LETTERS))
        self.refresh()
        return box

    def _add_startup_sequence(self):
        from procedures.master_phases import startup_sequence
        params = self._startup_params()
        if not params.gas_targets:
            self._log("Startup Sequence queued with NO reactant-line bleeds -- "
                      "the Equivalence Sweep has no valves configured yet.")
        self._enqueue("Startup Sequence", startup_sequence.build_steps(params))

    # -- end of session ------------------------------------------------------
    def _build_end_box(self):
        box = QGroupBox("End of session")
        layout = QVBoxLayout(box)

        row = QHBoxLayout()
        btn = QPushButton("Queue Full End Sequence")
        btn.setToolTip("Default-state check, then Clean System (Appendix P).")
        btn.clicked.connect(lambda: self._add_end_sequence(hand_clean=False))
        row.addWidget(btn)
        btn_hand = QPushButton("End Sequence + Hand Clean")
        btn_hand.setToolTip("Also queues Appendix Q -- opening the chamber to clean "
                            "it by hand. Only when you actually intend to.")
        btn_hand.clicked.connect(lambda: self._add_end_sequence(hand_clean=True))
        row.addWidget(btn_hand)
        layout.addLayout(row)

        layout.addWidget(self._build_appendix_grid(_END_LETTERS))
        return box

    def _add_end_sequence(self, *, hand_clean):
        from procedures.master_phases import end_sequence
        name = "End Sequence + Hand Clean" if hand_clean else "End Sequence"
        self._enqueue(name, end_sequence.build_steps(hand_clean=hand_clean))

    # -- other ---------------------------------------------------------------
    def _build_other_box(self):
        box = QGroupBox("Other subprocesses")
        box.setCheckable(True)
        box.setChecked(False)
        outer = QVBoxLayout(box)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 4, 0, 0)
        outer.addWidget(content)
        content.setVisible(False)
        box.toggled.connect(content.setVisible)

        note = QLabel("Mid-experiment phases. A normal run gets these from the "
                      "Equivalence Sweep — queue them here only to exercise a "
                      "stage on its own.")
        note.setStyleSheet(f"color: {theme.hint()};")
        note.setWordWrap(True)
        layout.addWidget(note)

        phase_box = QGroupBox("Master phases")
        phase_grid = QGridLayout(phase_box)
        for row, (label, handler) in enumerate([
            ("Filling Chamber", self._add_filling_chamber),
            ("Ignition / Post-Ignition", self._add_ignition),
        ]):
            phase_grid.addWidget(QLabel(label), row, 0)
            btn = QPushButton("Add")
            btn.clicked.connect(handler)
            phase_grid.addWidget(btn, row, 1)
        layout.addWidget(phase_box)

        rest = [l for l in APPENDIX_MAP
                if l not in _STARTUP_LETTERS and l not in _END_LETTERS]
        layout.addWidget(self._build_appendix_grid(rest, title="Remaining appendices"))
        return box

    def _sweep_recipe(self):
        """The first grid point of the current sweep, as a RecipeParams.

        Filling Chamber and Ignition need a real recipe (gas targets, ignition
        energy). The sweep is the only thing that produces one now, so these
        borrow its first point rather than resurrecting a second entry form."""
        if self._sweep is None:
            return None
        try:
            return self._sweep.first_recipe()
        except Exception as e:
            self._log(f"Could not build a recipe from the sweep ({e}).")
            return None

    def _add_filling_chamber(self):
        from procedures.master_phases import filling_chamber
        params = self._sweep_recipe()
        if params is None:
            self._log("Filling Chamber needs a previewed sweep -- open the "
                      "Equivalence Sweep tab and press Preview Grid first.")
            return
        self._enqueue("Filling Chamber", filling_chamber.build_steps(params))

    def _add_ignition(self):
        from procedures.master_phases import ignition_post_ignition
        params = self._sweep_recipe()
        if params is None:
            self._log("Ignition / Post-Ignition needs a previewed sweep -- open the "
                      "Equivalence Sweep tab and press Preview Grid first.")
            return
        steps = []
        for trial in range(max(1, params.num_trials)):
            steps += ignition_post_ignition.build_steps(params, trial=trial)
        self._enqueue("Ignition / Post-Ignition", steps)

    # -- appendix rows -------------------------------------------------------
    def _build_appendix_grid(self, letters, title=None):
        box = QGroupBox(title) if title else QWidget()
        grid = QGridLayout(box)
        grid.setContentsMargins(0, 4, 0, 0)
        if not hasattr(self, "_param_fields"):
            self._param_fields = {}

        for row, letter in enumerate(letters):
            entry = APPENDIX_MAP.get(letter)
            if entry is None:
                continue
            grid.addWidget(QLabel(f"{letter}. {entry.name}"), row, 0)

            param_field = None
            if entry.requires_params:
                param_field = QLineEdit()
                param_field.setPlaceholderText(entry.param_hint)
                grid.addWidget(param_field, row, 1)
                self._param_fields[letter] = param_field

            btn = QPushButton("Add")
            btn.clicked.connect(lambda _=False, l=letter: self._add_appendix(l))
            grid.addWidget(btn, row, 2 if param_field is not None else 1,
                           1, 1 if param_field is not None else 2)
        return box

    def _add_appendix(self, letter):
        entry = APPENDIX_MAP[letter]
        field = self._param_fields.get(letter)
        try:
            params = parse_kv(field.text()) if field is not None else {}
        except ValueError as e:
            self._log(f"Could not add {letter} ({entry.name}): {e}")
            return
        if entry.requires_params and not params:
            self._log(f"Appendix {letter} ({entry.name}) needs parameters: "
                      f"{entry.param_hint}")
            return
        self._enqueue(f"Appendix {letter}: {entry.name}", [appendix_step(letter, **params)])

    # -- refresh -------------------------------------------------------------
    def refresh(self):
        """Re-read the sweep's valve list (called on tab switch and on demand)."""
        self.valve_label.setText(f"Reactant lines to bleed, from the sweep: "
                                 f"{self._valve_summary()}")
