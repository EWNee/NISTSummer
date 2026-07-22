"""Recipe Builder: configure an experiment and add it to the Job Queue.

This is the GUI realization of Appendix K ("Request User Inputs"). Configurable:
per-gas partial pressures (V1-V6), liquid target pressure, capacitor
voltage+capacitance (spark energy shown as computed 1/2 C V^2), number of
trials, and per-recipe timing overrides (applied on top of timings.yaml's
defaults for just this job -- see core.context.merge_timings).

"Add to Queue" builds Filling Chamber -> Ignition/Post-Ignition (xN trials) via
build_experiment_job() and enqueues it on the engine. Startup Sequence, Change
Capacitor Bank, Clean System, and Hand Clean Chamber are each queued separately
from the Subprocess Library (gui/subprocess_library_panel.py), which reuses
these same fields (including timing overrides) for the master phases that need
them (see collect_params()).
"""

from __future__ import annotations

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
)

from gui.kv_parse import parse_kv
from procedures.jobs import RecipeParams, build_experiment_job

_MAX_CAPACITOR_KV = 15.0
_SUPPLY_VALVES = ["V1", "V2", "V3", "V4", "V5", "V6"]


class RecipeBuilderPanel(QGroupBox):
    def __init__(self, engine, hardware, log_fn=None, parent=None):
        super().__init__("Recipe Builder", parent)
        self._engine = engine
        self._hw = hardware
        self._log = log_fn or (lambda m: None)

        root = QVBoxLayout(self)

        # -- gas partial pressures --
        gas_box = QGroupBox("Gas partial pressures (Torr) — leave 0 to skip")
        gas_form = QFormLayout(gas_box)
        self._gas_fields = {}
        for v in _SUPPLY_VALVES:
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

        # -- timing overrides --
        timing_box = QGroupBox("Timing overrides (optional)")
        timing_layout = QVBoxLayout(timing_box)
        timing_hint = QLabel("Applied on top of timings.yaml for this recipe only, e.g. "
                             "air_flush_chamber.flush_duration_sec=120, "
                             "run_mixing_line.mix_duration_sec=90")
        timing_hint.setStyleSheet("color: gray;")
        timing_hint.setWordWrap(True)
        timing_layout.addWidget(timing_hint)
        self.timing_overrides_field = QLineEdit()
        self.timing_overrides_field.setPlaceholderText("section.key=value, section.key=value, ...")
        timing_layout.addWidget(self.timing_overrides_field)
        root.addWidget(timing_box)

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
        try:
            timing_overrides = parse_kv(self.timing_overrides_field.text())
        except ValueError as e:
            self._log(f"Ignoring timing overrides ({e}).")
            timing_overrides = {}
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
