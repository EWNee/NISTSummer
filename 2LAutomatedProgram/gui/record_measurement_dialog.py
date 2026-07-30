"""Record a measured ignition energy — the MANUAL input path.

A dedicated dialog rather than fields borrowed from the query box: "what energy
should I use?" and "here is what I measured" are different tasks, and sharing
one set of inputs between them made it easy to record against conditions you'd
only meant to look up.

WHAT GETS STORED is the raw measured ignition energy — the energy that actually
lit the mixture. The lab's ×2 safety factor is applied at lookup, not here, so
the stored number stays the measurement and changing the factor never means
re-testing. The dialog shows the resulting target so the factor is visible.

The optional shot log is the individual firings of the bracketing run. It's
optional for hand entry (you may only have the final number), and the future
automated MIE test will populate it fully through the same
`record_measurement(..., shots=[...])` call.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.ignition import Shot
from gui import theme


class RecordMeasurementDialog(QDialog):
    def __init__(self, table, fuel_names=None, prefill=None, log_fn=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Record a measured ignition energy")
        self.resize(560, 620)
        self._table = table
        self._log = log_fn or (lambda m: None)
        self.recorded = None

        root = QVBoxLayout(self)

        intro = QLabel(
            "Enter the energy that <b>actually ignited</b> the mixture. Safety "
            f"factors (×{table.factor_reference:g} reference, and ×"
            f"{table.factor_transform:g} more for a derived fuel or blend) are "
            "applied when the value is looked up — don't pre-multiply here.")
        intro.setWordWrap(True)
        root.addWidget(intro)

        # -- conditions --
        cond_box = QGroupBox("Condition")
        cond_form = QFormLayout(cond_box)
        self.fuel = QComboBox()
        self.fuel.setEditable(True)     # blends use canonical keys
        if fuel_names:
            self.fuel.addItems(sorted(fuel_names))
        self.fuel.currentTextChanged.connect(self._update_target)
        cond_form.addRow("Fuel:", self.fuel)
        self.phi = self._spin(0.01, 20.0, 1.0, 3)
        cond_form.addRow("Equivalence ratio φ:", self.phi)
        self.pressure = self._spin(1.0, 10000.0, 760.0, 1)
        cond_form.addRow("Total pressure (Torr):", self.pressure)
        self.x_o2 = self._spin(0.0, 1.0, 0.21, 4)
        cond_form.addRow("Oxidizer O2 fraction:", self.x_o2)
        self.x_h2o = self._spin(0.0, 0.99, 0.0, 4)
        cond_form.addRow("Water fraction:", self.x_h2o)
        root.addWidget(cond_box)

        # -- measurement --
        meas_box = QGroupBox("Measurement")
        meas_form = QFormLayout(meas_box)
        self.energy = self._spin(0.0, 1e6, 0.30, 4)
        self.energy.valueChanged.connect(self._update_target)
        meas_form.addRow("Measured ignition energy (mJ):", self.energy)
        self.target_label = QLabel()
        self.target_label.setStyleSheet("font-weight: bold;")
        meas_form.addRow("→ target that will be applied:", self.target_label)
        self.note = QLineEdit()
        self.note.setPlaceholderText("how it was measured, e.g. 'bracket up, DPT go/no-go'")
        meas_form.addRow("Note:", self.note)
        root.addWidget(meas_box)

        # -- optional shots --
        shot_box = QGroupBox("Shot log (optional)")
        shot_layout = QVBoxLayout(shot_box)
        hint = QLabel("Individual firings of the bracketing run. Optional for hand "
                      "entry; the automated MIE test fills this in. Kept so the MIE "
                      "can be re-derived if the rule changes.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {theme.hint()};")
        shot_layout.addWidget(hint)

        self.shots = QTableWidget(0, 3)
        self.shots.setHorizontalHeaderLabels(["Energy (mJ)", "Ignited", "Note"])
        self.shots.verticalHeader().setVisible(False)
        self.shots.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.shots.setMaximumHeight(160)
        shot_layout.addWidget(self.shots)

        shot_btns = QHBoxLayout()
        add = QPushButton("Add Shot")
        add.clicked.connect(self._add_shot)
        shot_btns.addWidget(add)
        rm = QPushButton("Remove Selected")
        rm.clicked.connect(self._remove_shot)
        shot_btns.addWidget(rm)
        use = QPushButton("Use lowest ignited as the measurement")
        use.setToolTip("Sets the measured energy above to the lowest shot that ignited.")
        use.clicked.connect(self._use_lowest_ignited)
        shot_btns.addWidget(use)
        shot_btns.addStretch(1)
        shot_layout.addLayout(shot_btns)
        root.addWidget(shot_box)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("Record")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        if prefill:
            self._apply_prefill(prefill)
        self._update_target()

    # -- helpers -------------------------------------------------------------
    def _spin(self, lo, hi, default, decimals):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setValue(default)
        return s

    def _apply_prefill(self, p):
        if p.get("fuel"):
            self.fuel.setCurrentText(p["fuel"])
        for key, widget in (("phi", self.phi), ("total_pressure_torr", self.pressure),
                            ("x_o2_ox", self.x_o2), ("x_h2o_ox", self.x_h2o)):
            if p.get(key) is not None:
                widget.setValue(float(p[key]))

    def _update_target(self):
        # Depends on the fuel: a reference fuel doesn't carry the transform factor.
        fuel = self.fuel.currentText().strip()
        f_ref, f_tr = self._table.factors_for(fuel) if fuel else (
            self._table.factor_reference, self._table.factor_transform)
        total = f_ref * f_tr
        detail = f"× {f_ref:g}" + (f" × {f_tr:g}" if f_tr != 1.0 else "")
        role = ""
        if fuel:
            role = " (reference fuel)" if self._table.is_reference(fuel) else " (derived)"
        self.target_label.setText(
            f"{self.energy.value() * total:.4g} mJ   "
            f"({self.energy.value():.4g} {detail}){role}")

    def _add_shot(self):
        r = self.shots.rowCount()
        self.shots.insertRow(r)
        self.shots.setItem(r, 0, QTableWidgetItem(f"{self.energy.value():.4g}"))
        cb = QCheckBox()
        cb.setChecked(True)
        self.shots.setCellWidget(r, 1, cb)
        self.shots.setItem(r, 2, QTableWidgetItem(""))

    def _remove_shot(self):
        for r in sorted({i.row() for i in self.shots.selectedIndexes()}, reverse=True):
            self.shots.removeRow(r)

    def _collect_shots(self):
        out = []
        for r in range(self.shots.rowCount()):
            item = self.shots.item(r, 0)
            text = item.text().strip() if item else ""
            try:
                e = float(text)
            except ValueError:
                raise ValueError(f"Shot {r + 1}: energy must be a number (got {text!r}).")
            cb = self.shots.cellWidget(r, 1)
            note_item = self.shots.item(r, 2)
            out.append(Shot(energy_mj=e, ignited=bool(cb and cb.isChecked()),
                            note=note_item.text().strip() if note_item else ""))
        return out

    def _use_lowest_ignited(self):
        try:
            shots = self._collect_shots()
        except ValueError as e:
            QMessageBox.warning(self, "Bad shot", str(e))
            return
        ignited = [s.energy_mj for s in shots if s.ignited]
        if not ignited:
            QMessageBox.information(self, "No ignitions",
                                    "No shot in the log is marked as ignited.")
            return
        self.energy.setValue(min(ignited))

    # -- commit --------------------------------------------------------------
    def _accept(self):
        fuel = self.fuel.currentText().strip()
        if not fuel:
            QMessageBox.warning(self, "No fuel", "A record needs a fuel.")
            return
        if self.energy.value() <= 0:
            QMessageBox.warning(self, "No energy",
                                "Measured ignition energy must be greater than zero.")
            return
        try:
            shots = self._collect_shots()
        except ValueError as e:
            QMessageBox.warning(self, "Bad shot log", str(e))
            return

        # A measurement that contradicts its own shot log is worth catching at
        # entry rather than discovering in the data a month later.
        ignited = [s.energy_mj for s in shots if s.ignited]
        if ignited and self.energy.value() < min(ignited) - 1e-9:
            if QMessageBox.question(
                    self, "Below every ignited shot",
                    f"The measured energy ({self.energy.value():g} mJ) is lower than the "
                    f"lowest shot that ignited ({min(ignited):g} mJ).\n\nRecord anyway?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return

        conditions = {
            "fuel": fuel, "phi": self.phi.value(),
            "total_pressure_torr": self.pressure.value(),
            "x_o2_ox": self.x_o2.value(), "x_h2o_ox": self.x_h2o.value(),
        }
        try:
            self.recorded = self._table.record_measurement(
                conditions, self.energy.value(),
                note=self.note.text().strip(), shots=shots)
        except Exception as e:
            QMessageBox.warning(self, "Could not record", str(e))
            return
        self._log(f"Recorded ignition energy: {fuel} φ={conditions['phi']:g} "
                  f"P={conditions['total_pressure_torr']:g} Torr -> "
                  f"{self.energy.value():g} mJ measured "
                  f"({len(shots)} shot(s) logged)")
        self.accept()
