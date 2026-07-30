"""Edit Gamma Table dialog: edit/add/delete fuels directly in the GUI.

An editable grid over config/fuels_gamma.csv. Save validates (names required &
unique, numeric fields numeric, gamma required) and writes the CSV via
core.combustion.write_gamma_csv; the Sweep Builder then reloads it so new/edited
fuels appear in the dropdowns immediately -- no restart, no hand-editing the CSV.

gamma is the only field the sweep math uses (stoichiometric O2 demand per mole);
numH / numF / MW are informational, kept for reference and future use.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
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

from core.combustion import GammaTable, write_gamma_csv
from gui import theme

# (csv key, column header). gamma flagged as the one value the math uses.
_COLUMNS = [
    ("name", "Name"),
    ("chemical_name", "Chemical"),
    ("numH", "numH"),
    ("numF", "numF"),
    ("gamma", "gamma (O2 demand)"),
    ("MW", "MW"),
]
_NUMERIC_KEYS = {"numH", "numF", "gamma", "MW"}


class GammaTableDialog(QDialog):
    def __init__(self, gamma_table: GammaTable, gamma_path: Path, log_fn=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Gamma Table")
        self.resize(680, 640)
        self._path = gamma_path
        self._log = log_fn or (lambda m: None)

        root = QVBoxLayout(self)

        info = QLabel(
            f"Editing {gamma_path.name}. gamma is the stoichiometric O2 demand per "
            "mole of fuel — the only column the sweep math uses. Names must be "
            "unique. Saved changes reload into the Sweep Builder immediately.")
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {theme.hint()};")
        root.addWidget(info)

        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels([h for _, h in _COLUMNS])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        root.addWidget(self.table, stretch=1)

        for entry in gamma_table.entries():
            self._append_row({
                "name": entry.name,
                "chemical_name": entry.chemical_name,
                "numH": _fmt_num(entry.numH),
                "numF": _fmt_num(entry.numF),
                "gamma": _fmt_num(entry.gamma),
                "MW": _fmt_num(entry.mw),
            })

        edit_row = QHBoxLayout()
        add_btn = QPushButton("Add Fuel")
        add_btn.clicked.connect(lambda: self._append_row(select=True))
        edit_row.addWidget(add_btn)
        del_btn = QPushButton("Delete Selected")
        del_btn.clicked.connect(self._delete_selected)
        edit_row.addWidget(del_btn)
        edit_row.addStretch(1)
        root.addLayout(edit_row)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    # -- row helpers ---------------------------------------------------------
    def _append_row(self, values=None, *, select=False):
        values = values or {}
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c, (key, _) in enumerate(_COLUMNS):
            self.table.setItem(r, c, QTableWidgetItem(str(values.get(key, ""))))
        if select:
            self.table.setCurrentCell(r, 0)
            self.table.editItem(self.table.item(r, 0))

    def _delete_selected(self):
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)

    def _row_values(self, r):
        out = {}
        for c, (key, _) in enumerate(_COLUMNS):
            item = self.table.item(r, c)
            out[key] = (item.text().strip() if item else "")
        return out

    # -- save ----------------------------------------------------------------
    def _save(self):
        rows, errors, seen = [], [], set()
        for r in range(self.table.rowCount()):
            vals = self._row_values(r)
            if not any(vals.values()):
                continue   # skip fully-blank rows
            name = vals["name"]
            if not name:
                errors.append(f"Row {r + 1}: name is required.")
                continue
            if name in seen:
                errors.append(f"Row {r + 1}: duplicate name {name!r}.")
                continue
            seen.add(name)
            for key in _NUMERIC_KEYS:
                text = vals[key]
                if key == "gamma" and text == "":
                    errors.append(f"{name}: gamma is required.")
                    continue
                if text != "":
                    try:
                        float(text)
                    except ValueError:
                        errors.append(f"{name}: {key} = {text!r} is not a number.")
            rows.append(vals)

        if errors:
            QMessageBox.warning(self, "Fix these before saving", "\n".join(errors))
            return
        if not rows:
            QMessageBox.warning(self, "Nothing to save",
                                "The table has no fuels. Add at least one row.")
            return

        try:
            write_gamma_csv(self._path, rows)
        except OSError as e:
            QMessageBox.critical(self, "Save failed", f"Could not write {self._path}: {e}")
            return

        self._log(f"Saved gamma table ({len(rows)} fuels) to {self._path.name}.")
        self.accept()


def _fmt_num(v):
    """Drop trailing .0 so ints show cleanly (2.0 -> '2') but 3.5 stays."""
    if v == int(v):
        return str(int(v))
    return str(v)
