"""Edit Default Timings dialog: the one place to PERMANENTLY change a timing.

Reuses the same per-value labeling as Recipe Builder's per-recipe overrides
(gui/timing_labels.py) so it needs no knowledge of timings.yaml's key names,
but Save here writes to config/timings.yaml on disk (via
core.timings_file.update_timings_file, which preserves every comment) AND
mutates the SAME shared timings dict that the engine, Job Queue, and Recipe
Builder all hold a reference to -- so the change takes effect for the rest of
this running session immediately, no restart needed.

Not thread-locked against the engine worker thread reading ctx.timings mid-run:
these are plain numbers and dict item assignment is GIL-atomic, so a read
during a save gets the old or new value, never a torn one. Good enough for a
config dict of numbers; not something to reach for a lock over.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.timings_file import update_timings_file
from gui import theme
from gui.timing_labels import humanize_key, section_title


class TimingConfigDialog(QDialog):
    def __init__(self, timings: dict, timings_path: Path, log_fn=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Default Timings (permanent)")
        self.resize(600, 750)
        self._timings = timings   # SAME dict object shared by engine/job_queue/overrides panel
        self._timings_path = timings_path
        self._log = log_fn or (lambda m: None)
        self._fields: dict[tuple, QLineEdit] = {}

        root = QVBoxLayout(self)

        warning = QLabel(
            f"These are the PERMANENT defaults, saved to {timings_path.name}. "
            "This changes the baseline for every future run, not just the current "
            "recipe. (Per-recipe overrides in Recipe Builder still apply on top of "
            "whatever you save here.)")
        warning.setWordWrap(True)
        warning.setStyleSheet(f"color: {theme.warning()}; font-weight: bold;")
        root.addWidget(warning)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        for section, values in sorted(timings.items()):
            if not isinstance(values, dict) or not values:
                continue
            box = QGroupBox(section_title(section))
            form = QFormLayout(box)
            for key, value in values.items():
                field = QLineEdit(str(value))
                field.setFixedWidth(120)
                form.addRow(f"{humanize_key(key)}:", field)
                self._fields[(section, key)] = field
            content_layout.addWidget(box)
        scroll.setWidget(content)
        root.addWidget(scroll)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _save(self):
        changes = {}
        errors = []
        for (section, key), field in self._fields.items():
            text = field.text().strip()
            current = self._timings[section][key]
            try:
                value = type(current)(text)
            except (ValueError, TypeError):
                errors.append(f"{section}.{key}: {text!r} is not a valid "
                              f"{type(current).__name__}")
                continue
            if value != current:
                changes[(section, key)] = value

        if errors:
            QMessageBox.warning(
                self, "Some values were invalid",
                "These entries were left unchanged:\n\n" + "\n".join(errors))

        if not changes:
            self._log("No timing changes to save.")
            self.accept()
            return

        try:
            update_timings_file(self._timings_path, changes)
        except OSError as e:
            QMessageBox.critical(self, "Save failed",
                                 f"Could not write {self._timings_path}: {e}")
            return

        # Mutate the shared in-memory dict too, so the change is live for the
        # rest of this session without restarting the app.
        for (section, key), value in changes.items():
            self._timings[section][key] = value

        self._log(f"Saved {len(changes)} permanent timing change(s) to "
                  f"{self._timings_path.name}: "
                  + ", ".join(f"{s}.{k}={v}" for (s, k), v in changes.items()))
        self.accept()
