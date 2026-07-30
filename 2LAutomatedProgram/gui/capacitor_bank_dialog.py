"""Edit the capacitor bank the setpoint solver picks from.

Coarse ignition-energy control is swapping the capacitor; fine control is the
charge voltage (<= 15 kV). Every recommended voltage in the sweep preview and
the Ignition Energy query is computed from these values, so until they match the
real bank, every setpoint the program suggests is arithmetic on fiction.

A dialog rather than a permanent panel: the bank changes once, when someone
measures the real capacitors, and then essentially never.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.ignition import Capacitor, StaleTableError, energy_mj
from gui import theme

_COLUMNS = [("id", "ID"), ("capacitance_uf", "Capacitance (µF)"), ("note", "Note")]


class CapacitorBankDialog(QDialog):
    def __init__(self, table, log_fn=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Capacitor bank")
        self.resize(620, 420)
        self._table = table
        self._log = log_fn or (lambda m: None)

        root = QVBoxLayout(self)

        warn = QLabel(
            "Coarse energy control is swapping the capacitor; fine control is charge "
            "voltage (≤ 15 kV). <b>If these aren't your real bank, every recommended "
            "voltage is wrong.</b>")
        warn.setWordWrap(True)
        warn.setStyleSheet(f"color: {theme.warning()};")
        root.addWidget(warn)

        self.grid = QTableWidget(0, len(_COLUMNS))
        self.grid.setHorizontalHeaderLabels([h for _k, h in _COLUMNS])
        self.grid.verticalHeader().setVisible(False)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.grid.horizontalHeader().setSectionResizeMode(
            len(_COLUMNS) - 1, QHeaderView.Stretch)
        self.grid.itemChanged.connect(self._update_range)
        root.addWidget(self.grid)

        btns = QHBoxLayout()
        add = QPushButton("Add Capacitor")
        add.clicked.connect(self._add)
        btns.addWidget(add)
        rm = QPushButton("Delete Selected")
        rm.clicked.connect(self._delete)
        btns.addWidget(rm)
        btns.addStretch(1)
        root.addLayout(btns)

        self.range_label = QLabel()
        self.range_label.setWordWrap(True)
        self.range_label.setStyleSheet(f"color: {theme.hint()};")
        root.addWidget(self.range_label)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._load()

    def _load(self):
        _records, caps = self._table.snapshot()
        self._revision = self._table.revision
        self.grid.blockSignals(True)
        self.grid.setRowCount(len(caps))
        for r, cap in enumerate(caps):
            for c, (key, _h) in enumerate(_COLUMNS):
                self.grid.setItem(r, c, QTableWidgetItem(str(getattr(cap, key, ""))))
        self.grid.blockSignals(False)
        self.grid.resizeColumnsToContents()
        self._update_range()

    def _add(self):
        r = self.grid.rowCount()
        self.grid.insertRow(r)
        for c, (key, _h) in enumerate(_COLUMNS):
            self.grid.setItem(r, c, QTableWidgetItem(
                "1.0" if key == "capacitance_uf" else ""))

    def _delete(self):
        for r in sorted({i.row() for i in self.grid.selectedIndexes()}, reverse=True):
            self.grid.removeRow(r)
        self._update_range()

    def _collect(self):
        caps, seen = [], set()
        for r in range(self.grid.rowCount()):
            cells = {}
            for c, (key, _h) in enumerate(_COLUMNS):
                item = self.grid.item(r, c)
                cells[key] = item.text().strip() if item is not None else ""
            cap_id = cells["id"] or f"C{r + 1}"
            if cap_id in seen:
                raise ValueError(f"Duplicate capacitor id {cap_id!r}.")
            seen.add(cap_id)
            try:
                uf = float(cells["capacitance_uf"])
            except ValueError:
                raise ValueError(f"Capacitor {cap_id}: capacitance must be a number "
                                 f"(got {cells['capacitance_uf']!r}).")
            if uf <= 0:
                raise ValueError(f"Capacitor {cap_id}: capacitance must be > 0.")
            caps.append(Capacitor(id=cap_id, capacitance_uf=uf, note=cells["note"]))
        return caps

    def _update_range(self, *_):
        """Show the energy span the bank can actually deliver -- the number that
        tells you whether a target is reachable at all."""
        try:
            caps = self._collect()
        except ValueError:
            self.range_label.setText("")
            return
        if not caps:
            self.range_label.setText("No capacitors — no setpoint can be recommended.")
            return
        v_max = self._table.voltage_max_kv
        smallest = min(c.capacitance_uf for c in caps)
        largest = max(c.capacitance_uf for c in caps)
        self.range_label.setText(
            f"At {v_max:g} kV this bank spans "
            f"{energy_mj(smallest, v_max):.4g} mJ (on {smallest:g} µF) to "
            f"{energy_mj(largest, v_max):.4g} mJ (on {largest:g} µF). "
            f"Targets above the upper figure are flagged infeasible.")

    def _save(self):
        try:
            caps = self._collect()
        except ValueError as e:
            QMessageBox.warning(self, "Cannot save", str(e))
            return
        try:
            self._table.replace_all(capacitors=caps, expect_revision=self._revision)
        except StaleTableError as e:
            QMessageBox.warning(self, "Table changed",
                                f"{e}\n\nNothing was saved; reopen the dialog.")
            return
        except OSError as e:
            QMessageBox.warning(self, "Could not save", str(e))
            return
        self._log(f"Saved capacitor bank: {len(caps)} capacitor(s).")
        self.accept()
