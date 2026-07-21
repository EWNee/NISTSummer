"""Subprocess Library: a collapsible menu of every subprocess, addable individually.

Two sections:
  - Master Phases: Startup Sequence, Filling Chamber, Ignition/Post-Ignition,
    End Sequence. These reuse whatever gas/liquid/ignition/trial values are
    currently set in the Recipe Builder (via RecipeBuilderPanel.collect_params()),
    so "Add Startup Sequence" honors the same fields as "Add to Queue" does.
  - Appendix Subprocesses (A-R): every appendix, individually queueable as a
    one-step job. A few (F, G, J, L) need extra parameters (e.g. which gas
    valve, target pressure) -- those rows get a small "key=value,..." field
    (placeholder text shows the expected keys from AppendixEntry.param_hint).

Startup Sequence, Change Capacitor Bank (I), and Hand Clean Chamber (Q) live
here rather than as Recipe Builder toggles -- queue them explicitly, in
whatever order a given run actually needs, instead of bundling them into every
experiment.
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

from procedures.appendix_map import APPENDIX_MAP
from procedures.jobs import Job, appendix_step


def _coerce(v):
    for cast in (int, float):
        try:
            return cast(v)
        except ValueError:
            pass
    return v


def _parse_params(text):
    text = text.strip()
    if not text:
        return {}
    result = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"Invalid param {part!r}, expected key=value")
        k, v = part.split("=", 1)
        result[k.strip()] = _coerce(v.strip())
    return result


class SubprocessLibraryPanel(QGroupBox):
    def __init__(self, engine, recipe_builder, log_fn=None, parent=None):
        super().__init__("Subprocess Library", parent)
        self._engine = engine
        self._recipe_builder = recipe_builder
        self._log = log_fn or (lambda m: None)

        self.setCheckable(True)
        self.setChecked(False)   # collapsed by default
        outer = QVBoxLayout(self)

        self._content = QWidget()
        content_layout = QVBoxLayout(self._content)
        content_layout.setContentsMargins(0, 4, 0, 0)
        outer.addWidget(self._content)
        self._content.setVisible(False)
        self.toggled.connect(self._content.setVisible)

        content_layout.addWidget(self._build_master_phases_box())
        content_layout.addWidget(self._build_appendix_box())

    # -- master phases --------------------------------------------------------
    def _build_master_phases_box(self):
        box = QGroupBox("Master Phases")
        grid = QGridLayout(box)
        entries = [
            ("Startup Sequence", self._add_startup_sequence),
            ("Filling Chamber", self._add_filling_chamber),
            ("Ignition / Post-Ignition", self._add_ignition_post_ignition),
            ("End Sequence", self._add_end_sequence),
        ]
        for row, (label, handler) in enumerate(entries):
            grid.addWidget(QLabel(label), row, 0)
            btn = QPushButton("Add")
            btn.clicked.connect(handler)
            grid.addWidget(btn, row, 1)
        return box

    def _enqueue(self, name, steps):
        job = Job(name=name, steps=steps)
        self._engine.enqueue_job(job)
        self._log(f"Queued job '{job.name}' ({len(job.steps)} step(s)).")

    def _add_startup_sequence(self):
        from procedures.master_phases import startup_sequence
        params = self._recipe_builder.collect_params()
        self._enqueue("Startup Sequence", startup_sequence.build_steps(params))

    def _add_filling_chamber(self):
        from procedures.master_phases import filling_chamber
        params = self._recipe_builder.collect_params()
        self._enqueue("Filling Chamber", filling_chamber.build_steps(params))

    def _add_ignition_post_ignition(self):
        from procedures.master_phases import ignition_post_ignition
        params = self._recipe_builder.collect_params()
        steps = []
        for trial in range(max(1, params.num_trials)):
            steps += ignition_post_ignition.build_steps(params, trial=trial)
        self._enqueue("Ignition / Post-Ignition", steps)

    def _add_end_sequence(self):
        from procedures.master_phases import end_sequence
        params = self._recipe_builder.collect_params()
        self._enqueue("End Sequence", end_sequence.build_steps(params))

    # -- appendix subprocesses -------------------------------------------------
    def _build_appendix_box(self):
        box = QGroupBox("Appendix Subprocesses (A-R)")
        grid = QGridLayout(box)
        self._param_fields = {}

        for row, (letter, entry) in enumerate(APPENDIX_MAP.items()):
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
            params = _parse_params(field.text()) if field is not None else {}
        except ValueError as e:
            self._log(f"Could not add {letter} ({entry.name}): {e}")
            return
        if entry.requires_params and not params:
            self._log(f"Appendix {letter} ({entry.name}) needs parameters: "
                      f"{entry.param_hint}")
            return
        step = appendix_step(letter, **params)
        self._enqueue(f"Appendix {letter}", [step])
