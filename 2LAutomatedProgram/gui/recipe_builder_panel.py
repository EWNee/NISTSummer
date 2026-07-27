"""Recipe Builder: configure an experiment and add it to the Job Queue.

This is the GUI realization of Appendix K ("Request User Inputs"). Configurable:
per-gas partial pressures (one field per "supply"-role valve), liquid target
pressure, capacitor
voltage+capacitance (spark energy shown as computed 1/2 C V^2), number of
trials, and every individual timing value from timings.yaml -- one labeled text
box per value, pre-filled with its current default, grouped by appendix (see
gui/timing_labels.py for how the labels/groupings are generated). Changing a
box overrides that value for this recipe only; leaving it alone uses the
default. No knowledge of timings.yaml's internal key names is needed to use
this -- see core.context.merge_timings for how the overrides get applied.

"Add to Queue" builds Filling Chamber -> Ignition/Post-Ignition (xN trials) via
build_experiment_job() and enqueues it on the engine. Startup Sequence, Change
Capacitor Bank, Clean System, and Hand Clean Chamber are each queued separately
from the Subprocess Library (gui/subprocess_library_panel.py), which reuses
these same fields (including timing overrides) for the master phases that need
them (see collect_params()).

The fields here are TEMPORARY (this recipe only). To PERMANENTLY change a
default -- so every future recipe starts from the new value, not just this one
-- use the "Edit Default Timings..." button above the collapsible section,
which pops out gui/timing_config_dialog.py and writes straight to
config/timings.yaml. "Open timings.yaml" is a raw-file-editing shortcut for
anyone who'd rather just edit the YAML directly.
"""

from __future__ import annotations

import os

from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from gui.timing_labels import humanize_key, section_title
from procedures.jobs import RecipeParams, build_experiment_job

_MAX_CAPACITOR_KV = 15.0
# Fallback only -- the real list comes from the "supply" role on each component
# (components.yaml + the Relay Map tab), so V7/V8 and any future valve appear
# here without editing this file.
_FALLBACK_SUPPLY_VALVES = ["V1", "V2", "V3", "V4", "V5", "V6", "V7", "V8"]


def _supply_valves(hw):
    if hw is None:
        return list(_FALLBACK_SUPPLY_VALVES)
    return hw.by_role("supply") or list(_FALLBACK_SUPPLY_VALVES)


class RecipeBuilderPanel(QGroupBox):
    def __init__(self, engine, hardware, timings, timings_path, log_fn=None, parent=None):
        super().__init__("Recipe Builder", parent)
        self._engine = engine
        self._hw = hardware
        self._timings = timings
        self._timings_path = timings_path
        self._log = log_fn or (lambda m: None)

        root = QVBoxLayout(self)

        # -- gas partial pressures --
        gas_box = QGroupBox("Gas partial pressures (Torr) — leave 0 to skip")
        gas_form = QFormLayout(gas_box)
        self._gas_fields = {}
        for v in _supply_valves(self._hw):
            desc = self._hw[v].description if v in self._hw else v
            spin = QDoubleSpinBox()
            spin.setRange(0.0, 10000.0)
            spin.setDecimals(2)
            gas_form.addRow(f"{v} ({desc}):", spin)
            self._gas_fields[v] = spin
        root.addWidget(gas_box)

        # -- liquid + trials --
        misc_box = QGroupBox("Reaction parameters")
        misc_form = QFormLayout(misc_box)
        self.liquid_field = QDoubleSpinBox()
        self.liquid_field.setRange(0.0, 10000.0)
        self.liquid_field.setDecimals(2)
        misc_form.addRow("Liquid target pressure (Torr):", self.liquid_field)

        self.trials_field = QSpinBox()
        self.trials_field.setRange(1, 999)
        misc_form.addRow("Number of trials:", self.trials_field)
        root.addWidget(misc_box)

        # -- ignition energy --
        ign_box = QGroupBox("Ignition energy")
        ign_form = QFormLayout(ign_box)
        self.voltage_field = QDoubleSpinBox()
        self.voltage_field.setRange(0.0, _MAX_CAPACITOR_KV)
        self.voltage_field.setDecimals(2)
        self.voltage_field.setSuffix(" kV")
        self.voltage_field.valueChanged.connect(self._update_energy)
        ign_form.addRow("Capacitor voltage (≤ 15 kV):", self.voltage_field)

        self.capacitance_field = QDoubleSpinBox()
        self.capacitance_field.setRange(0.0, 10000.0)
        self.capacitance_field.setDecimals(3)
        self.capacitance_field.setSuffix(" µF")
        self.capacitance_field.valueChanged.connect(self._update_energy)
        ign_form.addRow("Capacitance:", self.capacitance_field)

        self.energy_label = QLabel("Stored energy: — J")
        self.energy_label.setStyleSheet("font-weight: bold;")
        ign_form.addRow("", self.energy_label)
        root.addWidget(ign_box)

        # -- how to permanently change a timing (always visible, not buried in
        # the collapsible section below) --
        perm_box = QGroupBox("Want to permanently change a default timing?")
        perm_layout = QHBoxLayout(perm_box)
        perm_hint = QLabel("This does NOT touch the file; it only edits this one recipe.")
        perm_hint.setStyleSheet("color: gray;")
        perm_hint.setWordWrap(True)
        perm_layout.addWidget(perm_hint, stretch=1)
        self.edit_defaults_btn = QPushButton("Edit Default Timings...")
        self.edit_defaults_btn.setToolTip(
            "Opens a form to change the PERMANENT defaults in config/timings.yaml, "
            "with the same labels as below. Takes effect immediately, for this and "
            "every future run.")
        self.edit_defaults_btn.clicked.connect(self._open_timing_config_dialog)
        perm_layout.addWidget(self.edit_defaults_btn)
        self.open_file_btn = QPushButton("Open timings.yaml")
        self.open_file_btn.setToolTip("Opens the raw file in your default editor.")
        self.open_file_btn.clicked.connect(self._open_timings_file)
        perm_layout.addWidget(self.open_file_btn)
        root.addWidget(perm_box)

        # -- timing configuration (one labeled box per timings.yaml value) --
        self.timing_box = QGroupBox("Timing Configuration (optional overrides)")
        self.timing_box.setCheckable(True)
        self.timing_box.setChecked(False)   # collapsed by default -- ~45 fields
        timing_outer = QVBoxLayout(self.timing_box)

        timing_hint = QLabel(
            "Every field below is pre-filled from config/timings.yaml. Change "
            "one to override it for THIS RECIPE ONLY; leave the rest alone to "
            "use the defaults. For a PERMANENT change, use the button above instead.")
        timing_hint.setStyleSheet("color: gray;")
        timing_hint.setWordWrap(True)
        timing_outer.addWidget(timing_hint)

        self._timing_content = QWidget()
        timing_content_layout = QVBoxLayout(self._timing_content)
        timing_content_layout.setContentsMargins(0, 4, 0, 0)
        timing_outer.addWidget(self._timing_content)
        self._timing_content.setVisible(False)
        self.timing_box.toggled.connect(self._timing_content.setVisible)

        self._timing_fields = {}   # (section, key) -> (QLineEdit, default_value)
        for section, values in sorted(timings.items()):
            if not isinstance(values, dict) or not values:
                continue
            section_box = QGroupBox(section_title(section))
            section_form = QFormLayout(section_box)
            for key, default in values.items():
                field = QLineEdit(str(default))
                field.setFixedWidth(100)
                section_form.addRow(f"{humanize_key(key)}:", field)
                self._timing_fields[(section, key)] = (field, default)
            timing_content_layout.addWidget(section_box)

        root.addWidget(self.timing_box)

        name_row = QHBoxLayout()
        self.name_field = QLineEdit()
        self.name_field.setPlaceholderText("Recipe name (optional)")
        name_row.addWidget(self.name_field)
        self.add_btn = QPushButton("Add to Queue")
        self.add_btn.clicked.connect(self._add_to_queue)
        name_row.addWidget(self.add_btn)
        root.addLayout(name_row)

    def _update_energy(self):
        v_kv = self.voltage_field.value()
        c_uf = self.capacitance_field.value()
        if v_kv > 0 and c_uf > 0:
            energy = 0.5 * (c_uf * 1e-6) * (v_kv * 1e3) ** 2
            self.energy_label.setText(f"Stored energy: {energy:.4g} J")
        else:
            self.energy_label.setText("Stored energy: — J")

    def collect_params(self) -> RecipeParams:
        """Public: also used by SubprocessLibraryPanel to build standalone
        master-phase jobs (Startup Sequence, Filling Chamber, Ignition/Post-
        Ignition) from these same fields."""
        gas_targets = []
        for v, spin in self._gas_fields.items():
            if spin.value() > 0:
                gas_targets.append({"gas_valve": v, "target_pressure_torr": spin.value()})

        timing_overrides = {}
        for (section, key), (field, default) in self._timing_fields.items():
            text = field.text().strip()
            try:
                value = type(default)(text)   # preserve int vs. float (e.g. attempt counts)
            except (ValueError, TypeError):
                self._log(f"Invalid value {text!r} for {section}.{key} "
                          f"-- using default {default}.")
                value = default
            timing_overrides[f"{section}.{key}"] = value

        return RecipeParams(
            gas_targets=gas_targets,
            liquid_target_pressure_torr=(self.liquid_field.value()
                                         if self.liquid_field.value() > 0 else None),
            capacitor_voltage_kv=(self.voltage_field.value()
                                  if self.voltage_field.value() > 0 else None),
            capacitor_capacitance_uf=(self.capacitance_field.value()
                                      if self.capacitance_field.value() > 0 else None),
            num_trials=self.trials_field.value(),
            timing_overrides=timing_overrides,
        )

    def _add_to_queue(self):
        params = self.collect_params()
        name = self.name_field.text().strip() or None
        job = build_experiment_job(params, name=name)
        self._engine.enqueue_job(job)
        self._log(f"Queued job '{job.name}' ({len(job.steps)} steps).")

    # -- permanent timing config ---------------------------------------------
    def _open_timing_config_dialog(self):
        from gui.timing_config_dialog import TimingConfigDialog
        dlg = TimingConfigDialog(self._timings, self._timings_path,
                                 log_fn=self._log, parent=self)
        if dlg.exec():
            self.refresh_timing_defaults()

    def _open_timings_file(self):
        try:
            os.startfile(str(self._timings_path))   # noqa: S606 -- Windows-only tool
        except OSError as e:
            self._log(f"Could not open {self._timings_path}: {e}")

    def refresh_timing_defaults(self):
        """Re-sync every per-recipe timing field to the (possibly just-changed)
        shared timings dict, so a permanent change made via Edit Default
        Timings doesn't get silently reverted by stale override text still
        showing the old default the next time you Add to Queue."""
        for (section, key), (field, _old_default) in list(self._timing_fields.items()):
            new_default = self._timings.get(section, {}).get(key, _old_default)
            field.setText(str(new_default))
            self._timing_fields[(section, key)] = (field, new_default)
