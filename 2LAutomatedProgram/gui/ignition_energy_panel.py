"""Ignition Energy tab: the condition -> ignition-energy map.

This is the lab's accumulating answer to "what energy should I use here?", so it
gets a tab rather than a modal: you want to see what the map already covers
while planning a sweep, not remember what a dialog said.

Four parts:

  - Records      -- every (fuel, phi, P, xO2, xH2O) -> energy point, with its
                    provenance. 'original' rows are seeds; 'empirical' rows are
                    measured and carry a timestamp. Editable.
  - Query        -- ask the table what it would return for a condition, exactly
                    as a sweep would: interpolated, rounded up, with the
                    capacitor + voltage setpoint that delivers it. Answers the
                    question the map exists to answer, without queueing anything.
  - Record MIE   -- log a measured minimum-ignition energy BY HAND. The
                    automated MIE test doesn't exist yet; this means the table
                    can start accumulating real data now instead of sitting on
                    placeholders until it does.
  - Capacitors   -- the bank the setpoint solver picks from. Seeded with
                    PLACEHOLDER values that must be replaced with the real bank,
                    or every recommended voltage is fiction.

LIVE UPDATES. The table is shared with the engine, so a measurement recorded by
a procedure step (the future MIE test) appears here without a reload. Those
listener callbacks arrive on the ENGINE THREAD, so they're marshalled onto the
GUI thread through a signal -- touching widgets from the worker thread would
crash Qt.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal, Slot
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
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.ignition import (
    Capacitor,
    IgnitionRecord,
    StaleTableError,
    canonical_fuel_key,
)

# (key, header, numeric?) -- conditions are flattened into columns.
_REC_COLUMNS = [
    ("fuel", "Fuel", False),
    ("phi", "φ", True),
    ("total_pressure_torr", "P total (Torr)", True),
    ("x_o2_ox", "XO2ox", True),
    ("x_h2o_ox", "XH2Oox", True),
    ("energy_mj", "Energy (mJ)", True),
    ("source", "Source", False),
    ("timestamp", "Measured at", False),
    ("note", "Note", False),
]
_COND_KEYS = ("fuel", "phi", "total_pressure_torr", "x_o2_ox", "x_h2o_ox")

_CAP_COLUMNS = [("id", "ID"), ("capacitance_uf", "Capacitance (µF)"), ("note", "Note")]


class IgnitionEnergyPanel(QWidget):
    # Fired by table listeners (possibly on the engine thread) -> GUI thread.
    table_changed = Signal()

    def __init__(self, ignition_table, gamma_table=None, sweep_builder=None,
                 log_fn=None, parent=None):
        super().__init__(parent)
        self._table = ignition_table
        self._gamma = gamma_table
        self._sweep = sweep_builder
        self._log = log_fn or (lambda m: None)
        self._dirty = False

        root = QVBoxLayout(self)

        header = QLabel(
            "The condition → ignition-energy map. Sweeps read target energies from "
            "here (interpolated between records, always rounded up so a point is "
            "never under-energized). <b>original</b> rows are seeded placeholders; "
            "<b>empirical</b> rows are measured.")
        header.setWordWrap(True)
        header.setTextFormat(Qt.RichText)
        root.addWidget(header)

        self.coverage_label = QLabel()
        self.coverage_label.setWordWrap(True)
        root.addWidget(self.coverage_label)

        row = QHBoxLayout()
        row.addWidget(self._build_query_box(), stretch=1)
        row.addWidget(self._build_record_box(), stretch=1)
        root.addLayout(row)

        root.addWidget(self._build_records_box(), stretch=1)
        root.addWidget(self._build_capacitors_box())

        self.table_changed.connect(self._on_table_changed)
        self._listener = self._table.add_listener(self.table_changed.emit)

        self.reload()

    # -- records -------------------------------------------------------------
    def _build_records_box(self):
        box = QGroupBox("Records")
        layout = QVBoxLayout(box)

        self.records_table = QTableWidget(0, len(_REC_COLUMNS))
        self.records_table.setHorizontalHeaderLabels([h for _k, h, _n in _REC_COLUMNS])
        self.records_table.verticalHeader().setVisible(False)
        self.records_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.records_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.records_table.setSortingEnabled(True)
        self.records_table.horizontalHeader().setSectionResizeMode(
            len(_REC_COLUMNS) - 1, QHeaderView.Stretch)
        self.records_table.itemChanged.connect(self._on_edited)
        layout.addWidget(self.records_table)

        btns = QHBoxLayout()
        self.save_btn = QPushButton("Save Changes")
        self.save_btn.clicked.connect(self._save)
        btns.addWidget(self.save_btn)
        del_btn = QPushButton("Delete Selected")
        del_btn.clicked.connect(self._delete_selected)
        btns.addWidget(del_btn)
        reload_btn = QPushButton("Reload from File")
        reload_btn.setToolTip("Discard unsaved edits and re-read config/ignition_energy.json.")
        reload_btn.clicked.connect(self._reload_from_disk)
        btns.addWidget(reload_btn)
        btns.addStretch(1)
        self.dirty_label = QLabel("")
        self.dirty_label.setStyleSheet("color: #b9770e;")
        btns.addWidget(self.dirty_label)
        layout.addLayout(btns)
        return box

    def _on_edited(self, _item):
        if not self._loading:
            self._dirty = True
            self.dirty_label.setText("unsaved edits")

    # -- query ---------------------------------------------------------------
    def _build_query_box(self):
        box = QGroupBox("What energy should I use?")
        form = QFormLayout(box)

        self.q_fuel = QComboBox()
        self.q_fuel.setEditable(True)   # blends use canonical keys like "A:0.6+B:0.4"
        form.addRow("Fuel:", self.q_fuel)

        self.q_phi = self._spin(0.01, 20.0, 1.0, 3)
        form.addRow("Equivalence ratio φ:", self.q_phi)
        self.q_p = self._spin(1.0, 10000.0, 760.0, 1)
        form.addRow("Total pressure (Torr):", self.q_p)
        self.q_o2 = self._spin(0.0, 1.0, 0.21, 4)
        form.addRow("Oxidizer O2 fraction:", self.q_o2)
        self.q_h2o = self._spin(0.0, 0.99, 0.0, 4)
        form.addRow("Water fraction:", self.q_h2o)

        btn_row = QHBoxLayout()
        q_btn = QPushButton("Look Up")
        q_btn.clicked.connect(self._do_query)
        btn_row.addWidget(q_btn)
        if self._sweep is not None:
            fill_btn = QPushButton("From Sweep")
            fill_btn.setToolTip("Fill these fields from the Equivalence Sweep's "
                                "current fuel/oxidizer settings.")
            fill_btn.clicked.connect(self._fill_from_sweep)
            btn_row.addWidget(fill_btn)
        form.addRow(btn_row)

        self.q_result = QLabel("—")
        self.q_result.setWordWrap(True)
        self.q_result.setTextFormat(Qt.RichText)
        form.addRow(self.q_result)
        return box

    def _do_query(self):
        fuel = self.q_fuel.currentText().strip()
        if not fuel:
            self.q_result.setText("<span style='color:#c0392b;'>Pick a fuel.</span>")
            return
        conditions = {
            "fuel": fuel, "phi": self.q_phi.value(),
            "total_pressure_torr": self.q_p.value(),
            "x_o2_ox": self.q_o2.value(), "x_h2o_ox": self.q_h2o.value(),
        }
        result = self._table.lookup(conditions)
        setpoint = self._table.recommend_setpoint(result.energy_mj)

        colour = "#1a5276" if result.has_data else "#b9770e"
        lines = [f"<b>{result.energy_mj:.4g} mJ</b> &nbsp; "
                 f"<span style='color:{colour};'>[{result.provenance}]</span>"]
        if not result.has_data:
            lines.append("No records match this fuel/oxidizer — this is the table's "
                         "<i>default</i>, not an answer. Record a measurement below.")
        if setpoint is not None:
            lines.append(f"Setpoint: <b>{setpoint.capacitor.capacitance_uf} µF "
                         f"@ {setpoint.voltage_kv:.2f} kV</b> "
                         f"(delivers {setpoint.delivered_energy_mj:.4g} mJ)")
            if not setpoint.feasible:
                lines.append(f"<span style='color:#c0392b;'>{setpoint.note}</span>")
        if result.contributing:
            lines.append(f"<span style='color:gray;'>from {len(result.contributing)} "
                         f"record(s)</span>")
        self.q_result.setText("<br>".join(lines))

    def _fill_from_sweep(self):
        try:
            fuels = self._sweep._active_fuels()
            if fuels:
                fractions = {}
                for f in fuels:
                    fractions[f.fuel_name] = fractions.get(f.fuel_name, 0.0) + f.mole_fraction
                self.q_fuel.setCurrentText(canonical_fuel_key(fractions))
            self.q_o2.setValue(self._sweep.o2_field.value())
            self.q_h2o.setValue(self._sweep.water_field.value())
            self.q_phi.setValue(self._sweep.phi_min.value())
            self.q_p.setValue(self._sweep.p_min.value())
        except Exception as e:
            self._log(f"Could not read the sweep's settings: {e}")

    # -- record a measurement ------------------------------------------------
    def _build_record_box(self):
        box = QGroupBox("Record a measured MIE")
        form = QFormLayout(box)

        note = QLabel("Logs an <b>empirical</b>, timestamped record. Use this for "
                      "bench measurements until the automated minimum-ignition "
                      "test exists — it will write here through the same call.")
        note.setWordWrap(True)
        note.setTextFormat(Qt.RichText)
        note.setStyleSheet("color: gray;")
        form.addRow(note)

        self.m_energy = self._spin(0.0, 1e6, 0.30, 4)
        form.addRow("Measured energy (mJ):", self.m_energy)
        self.m_note = QLineEdit()
        self.m_note.setPlaceholderText("how it was measured, e.g. '5-shot bracket, DPT go/no-go'")
        form.addRow("Note:", self.m_note)

        btn = QPushButton("Record Measurement")
        btn.setToolTip("Uses the CONDITIONS from the query box on the left, and "
                       "saves immediately.")
        btn.clicked.connect(self._record_measurement)
        form.addRow(btn)

        hint = QLabel("Conditions come from the query fields on the left.")
        hint.setStyleSheet("color: gray;")
        hint.setWordWrap(True)
        form.addRow(hint)
        return box

    def _record_measurement(self):
        fuel = self.q_fuel.currentText().strip()
        if not fuel:
            QMessageBox.warning(self, "No fuel",
                                "Set the conditions in the query box first — a record "
                                "needs a fuel.")
            return
        energy = self.m_energy.value()
        if energy <= 0:
            QMessageBox.warning(self, "No energy",
                                "Measured energy must be greater than zero.")
            return
        if self._dirty:
            QMessageBox.warning(
                self, "Unsaved edits",
                "The records grid has unsaved edits. Save or reload them first — "
                "recording now would write the measurement and then let a later "
                "Save overwrite it with the stale grid.")
            return

        conditions = {
            "fuel": fuel, "phi": self.q_phi.value(),
            "total_pressure_torr": self.q_p.value(),
            "x_o2_ox": self.q_o2.value(), "x_h2o_ox": self.q_h2o.value(),
        }
        try:
            self._table.record_measurement(conditions, energy, note=self.m_note.text().strip())
        except Exception as e:
            QMessageBox.warning(self, "Could not record", str(e))
            return
        self._log(f"Recorded MIE: {fuel} φ={conditions['phi']:g} "
                  f"P={conditions['total_pressure_torr']:g} Torr -> {energy:g} mJ")
        self.m_note.clear()
        self._do_query()   # show what the table now says for this condition

    # -- capacitors ----------------------------------------------------------
    def _build_capacitors_box(self):
        box = QGroupBox("Capacitor bank (what the setpoint solver picks from)")
        layout = QVBoxLayout(box)
        warn = QLabel("Coarse energy control is swapping the capacitor; fine control "
                      "is charge voltage (≤ 15 kV). If these values aren't your real "
                      "bank, every recommended voltage is wrong.")
        warn.setWordWrap(True)
        warn.setStyleSheet("color: #b9770e;")
        layout.addWidget(warn)

        self.cap_table = QTableWidget(0, len(_CAP_COLUMNS))
        self.cap_table.setHorizontalHeaderLabels([h for _k, h in _CAP_COLUMNS])
        self.cap_table.verticalHeader().setVisible(False)
        self.cap_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.cap_table.horizontalHeader().setSectionResizeMode(
            len(_CAP_COLUMNS) - 1, QHeaderView.Stretch)
        self.cap_table.setMaximumHeight(160)
        self.cap_table.itemChanged.connect(self._on_edited)
        layout.addWidget(self.cap_table)

        btns = QHBoxLayout()
        add = QPushButton("Add Capacitor")
        add.clicked.connect(self._add_capacitor)
        btns.addWidget(add)
        rm = QPushButton("Delete Selected Capacitor")
        rm.clicked.connect(self._delete_capacitor)
        btns.addWidget(rm)
        btns.addStretch(1)
        layout.addLayout(btns)
        return box

    def _add_capacitor(self):
        row = self.cap_table.rowCount()
        self.cap_table.insertRow(row)
        for col, (key, _h) in enumerate(_CAP_COLUMNS):
            self.cap_table.setItem(row, col, QTableWidgetItem(
                "1.0" if key == "capacitance_uf" else ""))
        self._on_edited(None)

    def _delete_capacitor(self):
        rows = sorted({i.row() for i in self.cap_table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.cap_table.removeRow(r)
        if rows:
            self._on_edited(None)

    # -- load / save ---------------------------------------------------------
    _loading = False
    _loaded_revision = 0

    def reload(self):
        """Repopulate both grids from the shared table."""
        self._loading = True
        try:
            # Remember which revision this grid reflects, so _save() can refuse
            # to overwrite a measurement recorded after this point.
            self._loaded_revision = self._table.revision
            records, capacitors = self._table.snapshot()

            self.records_table.setSortingEnabled(False)
            self.records_table.setRowCount(len(records))
            for r, rec in enumerate(records):
                values = dict(rec.conditions)
                values["energy_mj"] = rec.energy_mj
                values["source"] = rec.source
                values["timestamp"] = rec.timestamp or ""
                values["note"] = rec.note or ""
                for c, (key, _h, _num) in enumerate(_REC_COLUMNS):
                    v = values.get(key, "")
                    item = QTableWidgetItem("" if v is None else str(v))
                    if key in ("source", "timestamp"):
                        # Provenance is derived, never typed -- an editable
                        # "source" column would let a seed be relabelled as
                        # measured, destroying the only record of what is real.
                        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                        if rec.source == "empirical":
                            item.setForeground(Qt.darkGreen)
                    self.records_table.setItem(r, c, item)
            self.records_table.setSortingEnabled(True)
            self.records_table.resizeColumnsToContents()

            self.cap_table.setRowCount(len(capacitors))
            for r, cap in enumerate(capacitors):
                for c, (key, _h) in enumerate(_CAP_COLUMNS):
                    self.cap_table.setItem(r, c, QTableWidgetItem(str(getattr(cap, key, ""))))
            self.cap_table.resizeColumnsToContents()

            self._refresh_fuel_choices(records)
            self._refresh_coverage()
        finally:
            self._loading = False
            self._dirty = False
            self.dirty_label.setText("")

    def _refresh_fuel_choices(self, records):
        current = self.q_fuel.currentText()
        names = set(self._table.fuels())
        if self._gamma is not None:
            try:
                names.update(self._gamma.names())
            except Exception:
                pass
        self.q_fuel.blockSignals(True)
        self.q_fuel.clear()
        self.q_fuel.addItems(sorted(n for n in names if n))
        if current:
            self.q_fuel.setCurrentText(current)
        self.q_fuel.blockSignals(False)

    def _refresh_coverage(self):
        cov = self._table.coverage()
        if not cov:
            self.coverage_label.setText("No records yet — the table will return its "
                                        "default for every condition.")
            self.coverage_label.setStyleSheet("color: #c0392b;")
            return
        parts = [f"{fuel}: {n} record(s), {emp} measured"
                 for fuel, (n, emp) in sorted(cov.items())]
        total_emp = sum(e for _n, e in cov.values())
        total = sum(n for n, _e in cov.values())
        self.coverage_label.setText(
            f"Coverage — {' | '.join(parts)}   "
            f"({total_emp}/{total} rows are measured rather than seeded)")
        self.coverage_label.setStyleSheet(
            "color: gray;" if total_emp else "color: #b9770e;")

    def _collect_records(self):
        records = []
        for r in range(self.records_table.rowCount()):
            values = {}
            for c, (key, header, numeric) in enumerate(_REC_COLUMNS):
                item = self.records_table.item(r, c)
                text = item.text().strip() if item is not None else ""
                if numeric:
                    try:
                        values[key] = float(text)
                    except ValueError:
                        raise ValueError(f"Row {r + 1}: {header} must be a number "
                                         f"(got {text!r}).")
                else:
                    values[key] = text
            if not values.get("fuel"):
                raise ValueError(f"Row {r + 1}: fuel is required.")
            conditions = {k: values[k] for k in _COND_KEYS}
            records.append(IgnitionRecord(
                conditions=conditions, energy_mj=values["energy_mj"],
                source=values.get("source") or "original",
                timestamp=values.get("timestamp") or None,
                note=values.get("note", "")))
        return records

    def _collect_capacitors(self):
        caps = []
        seen = set()
        for r in range(self.cap_table.rowCount()):
            cells = {}
            for c, (key, header) in enumerate(_CAP_COLUMNS):
                item = self.cap_table.item(r, c)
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

    def _save(self):
        try:
            records = self._collect_records()
            capacitors = self._collect_capacitors()
        except ValueError as e:
            QMessageBox.warning(self, "Cannot save", str(e))
            return
        try:
            self._table.replace_all(records=records, capacitors=capacitors,
                                    expect_revision=self._loaded_revision)
        except StaleTableError as e:
            # A measurement landed while this grid was being edited. Never
            # silently drop it -- make the operator choose.
            keep = QMessageBox.question(
                self, "Table changed while you were editing",
                f"{e}\n\nDiscard your edits and reload the current table?\n\n"
                f"Yes  — reload (your unsaved edits are lost)\n"
                f"No   — keep editing (nothing is saved yet)",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if keep == QMessageBox.Yes:
                self.reload()
            return
        except OSError as e:
            QMessageBox.warning(self, "Could not save", str(e))
            return
        self._log(f"Saved ignition-energy table: {len(records)} record(s), "
                  f"{len(capacitors)} capacitor(s).")
        self.reload()

    def _delete_selected(self):
        rows = sorted({i.row() for i in self.records_table.selectedIndexes()}, reverse=True)
        if not rows:
            return
        measured = 0
        for r in rows:
            src = self.records_table.item(r, _source_col())
            if src is not None and src.text() == "empirical":
                measured += 1
        msg = f"Delete {len(rows)} record(s)?"
        if measured:
            msg += (f"\n\n{measured} of them are MEASURED (empirical) data. "
                    f"Deleting measured points loses real bench results.")
        if QMessageBox.question(self, "Delete records?", msg,
                                QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        for r in rows:
            self.records_table.removeRow(r)
        self._on_edited(None)

    def _reload_from_disk(self):
        if self._dirty and QMessageBox.question(
                self, "Discard edits?",
                "Discard unsaved edits and re-read the file?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            fresh = type(self._table).load(self._table.path)
        except Exception as e:
            QMessageBox.warning(self, "Could not reload", str(e))
            return
        # Keep the SAME shared instance (the engine and sweep hold references) --
        # swap its contents rather than the object.
        self._table.replace_all(records=fresh.records, capacitors=fresh.capacitors,
                                save=False, expect_revision=None)   # explicit force
        self._table.meta = fresh.meta
        self.reload()

    # -- live updates --------------------------------------------------------
    @Slot()
    def _on_table_changed(self):
        """A record landed (GUI save, or a measurement from a procedure step)."""
        if self._dirty:
            # Don't clobber half-typed edits; tell the user instead.
            self.dirty_label.setText("unsaved edits — table changed on disk, "
                                     "reload to see it")
            return
        self.reload()

    def _spin(self, lo, hi, default, decimals):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setValue(default)
        return s


def _source_col():
    for i, (key, _h, _n) in enumerate(_REC_COLUMNS):
        if key == "source":
            return i
    return 0
