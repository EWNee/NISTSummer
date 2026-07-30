"""Timing overrides: one labeled field per value in config/timings.yaml.

Extracted from the retired Recipe Builder so a single instance can be shared --
the Equivalence Sweep owns it (it's part of configuring a run), and the
Procedures tab reads the same instance so a Startup/End job honors whatever is
set here too. Sharing one instance is the point: two independent copies would
silently disagree about what "the current overrides" are.

Two levels, deliberately kept distinct:

  - The fields here are TEMPORARY -- they apply to the jobs you queue next and
    never touch the file.
  - "Edit Default Timings..." writes config/timings.yaml PERMANENTLY (via
    gui/timing_config_dialog.py, which patches only changed lines so comments
    and formatting survive), and takes effect immediately.

After a permanent edit the temporary fields resync, so stale override text
can't silently undo the change you just made.

Labels and group headers are generated from procedures/appendix_map.py and the
key names (gui/timing_labels.py), so new or renamed timing keys get labeled
fields for free.
"""

from __future__ import annotations

import os

from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui import theme
from gui.timing_labels import humanize_key, section_title


class TimingOverridesPanel(QGroupBox):
    """Collapsible per-run timing overrides + permanent-default editing."""

    def __init__(self, timings, timings_path, log_fn=None, parent=None):
        super().__init__("Timing Configuration (optional overrides)", parent)
        self._timings = timings
        self._timings_path = timings_path
        self._log = log_fn or (lambda m: None)

        self.setCheckable(True)
        self.setChecked(False)   # collapsed by default -- ~50 fields
        outer = QVBoxLayout(self)

        hint = QLabel(
            "Fields below are pre-filled from config/timings.yaml. Changing one "
            "overrides it for the jobs you queue next; the file is untouched. "
            "For a PERMANENT change use the button below.")
        hint.setStyleSheet(f"color: {theme.hint()};")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        self._content = QWidget()
        content_layout = QVBoxLayout(self._content)
        content_layout.setContentsMargins(0, 4, 0, 0)
        outer.addWidget(self._content)
        self._content.setVisible(False)
        self.toggled.connect(self._content.setVisible)

        # -- permanent-default controls (inside the collapsible body) --
        perm_row = QHBoxLayout()
        perm_hint = QLabel("Change the saved defaults for every future run:")
        perm_hint.setStyleSheet(f"color: {theme.hint()};")
        perm_hint.setWordWrap(True)
        perm_row.addWidget(perm_hint, stretch=1)
        self.edit_defaults_btn = QPushButton("Edit Default Timings...")
        self.edit_defaults_btn.setToolTip(
            "Opens a form with these same labels that writes config/timings.yaml. "
            "Takes effect immediately, for this and every future run.")
        self.edit_defaults_btn.clicked.connect(self._open_timing_config_dialog)
        perm_row.addWidget(self.edit_defaults_btn)
        self.open_file_btn = QPushButton("Open timings.yaml")
        self.open_file_btn.setToolTip("Opens the raw file in your default editor.")
        self.open_file_btn.clicked.connect(self._open_timings_file)
        perm_row.addWidget(self.open_file_btn)
        content_layout.addLayout(perm_row)

        # -- one field per timings.yaml value, grouped by section --
        self._fields = {}   # (section, key) -> (QLineEdit, default_value)
        for section, values in sorted(timings.items()):
            if not isinstance(values, dict) or not values:
                continue
            section_box = QGroupBox(section_title(section))
            section_form = QFormLayout(section_box)
            for key, default in values.items():
                field = QLineEdit(str(default))
                field.setFixedWidth(100)
                section_form.addRow(f"{humanize_key(key)}:", field)
                self._fields[(section, key)] = (field, default)
            content_layout.addWidget(section_box)

    # -- collection ----------------------------------------------------------
    def collect_overrides(self) -> dict:
        """Flat {"section.key": value} for Job.timing_overrides.

        A field that won't parse as the default's type falls back to the
        default and says so, rather than failing the queue action -- a typo in
        one of fifty boxes shouldn't block starting a run."""
        overrides = {}
        for (section, key), (field, default) in self._fields.items():
            text = field.text().strip()
            try:
                value = type(default)(text)   # preserve int vs. float
            except (ValueError, TypeError):
                self._log(f"Invalid value {text!r} for {section}.{key} "
                          f"-- using default {default}.")
                value = default
            overrides[f"{section}.{key}"] = value
        return overrides

    # -- permanent defaults --------------------------------------------------
    def _open_timing_config_dialog(self):
        from gui.timing_config_dialog import TimingConfigDialog
        dlg = TimingConfigDialog(self._timings, self._timings_path,
                                 log_fn=self._log, parent=self)
        if dlg.exec():
            self.refresh_defaults()

    def _open_timings_file(self):
        try:
            os.startfile(str(self._timings_path))   # noqa: S606 -- Windows-only tool
        except OSError as e:
            self._log(f"Could not open {self._timings_path}: {e}")

    def refresh_defaults(self):
        """Re-sync every field to the (possibly just-changed) shared timings dict."""
        for (section, key), (field, old_default) in list(self._fields.items()):
            new_default = self._timings.get(section, {}).get(key, old_default)
            field.setText(str(new_default))
            self._fields[(section, key)] = (field, new_default)
