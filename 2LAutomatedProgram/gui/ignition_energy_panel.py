"""Ignition Energy tab: the condition -> ignition-energy map.

Laid out for the size this table is heading for (~1000 conditions), which is a
different problem from the handful it started with. Three zones, top to bottom:

  1. QUERY -- "what energy should I use?". The read path, used every time you
     plan a sweep, so it sits at the top, expanded by default.
  2. COVERAGE MAP -- a phi-vs-pressure scatter of one (fuel, oxidizer) surface.
     At a thousand records the useful question is "where are the holes?", which
     is spatial; a list can say a point exists but only a map shows that a
     region doesn't. Clicking a point selects it below.
  3. RECORDS -- a FILTERED view, never the whole table. Read-only by default.

All three boxes are checkable QGroupBoxes -- unchecking one collapses it to just
its title bar, which is how you get more than three or four visible rows out of
the records grid without shrinking the plot: collapse Query and/or Coverage and
the splitter gives their reclaimed space to whichever box stays open.

WHY THE GRID IS READ-ONLY. Records are measurements: you append them, you delete
ones you don't trust, you annotate them. Inline cell editing over a thousand
rows meant a stray keystroke could silently change a value you'd never scroll
past again, and rebuilding a 1000-row editable grid on every change made the UI
stall whenever a measurement was recorded. Notes are editable through an
explicit action; everything else is immutable once recorded. "View Raw Data"
opens the underlying file for anything this UI deliberately won't do.

TWO INPUT PATHS, kept separate:
  - "Record Measurement..."  -- manual entry (record_measurement_dialog.py)
  - "Run MIE Test..."        -- the future automated subprocess, which writes
                                through the same call. Not implemented yet; the
                                button says so rather than pretending.

THE SAFETY FACTOR. Records store the RAW measured ignition energy. The lab's x2
is applied at lookup, so the query shows "measured -> target". Nothing in this
panel writes a pre-multiplied number.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.ignition import StaleTableError, canonical_fuel_key, parse_fuel_key
from gui import theme
from gui.mie_surface_view import MieSurfaceView
from gui.record_measurement_dialog import RecordMeasurementDialog

_REC_COLUMNS = [
    ("phi", "φ"),
    ("total_pressure_torr", "P total (Torr)"),
    ("measured", "Measured (mJ)"),
    ("target", "Target (mJ)"),
    ("source", "Source"),
    ("shots", "Shots"),
    ("timestamp", "Recorded"),
    ("note", "Note"),
]

_SOURCE_FILTER = ["all sources", "measured only", "seeded only"]


class IgnitionEnergyPanel(QWidget):
    table_changed = Signal()

    def __init__(self, ignition_table, gamma_table=None, sweep_builder=None,
                 engine=None, log_fn=None, parent=None):
        super().__init__(parent)
        self._table = ignition_table
        self._gamma = gamma_table
        self._sweep = sweep_builder
        self._engine = engine
        self._log = log_fn or (lambda m: None)
        self._shown = []           # records currently listed, in row order
        self._split = None         # set below; query box's toggle reads it lazily

        root = QVBoxLayout(self)
        root.addWidget(self._build_query_box())

        # Plot over records in a SPLITTER rather than a plain stretch layout.
        # Their combined minimum heights nearly fill a 950px window, so stretch
        # factors had only a sliver of slack to distribute and the figure stayed
        # stuck near its floor. A splitter starts the plot large and lets you
        # drag the divider to whatever suits the monitor.
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        self._split = split    # collapsible boxes nudge it to redistribute space
        split.addWidget(self._build_map_box())
        split.addWidget(self._build_records_box())
        # Heavily biased toward the plot -- the records list needs three or four
        # visible rows to be useful, not a third of the tab. Drag for more.
        split.setStretchFactor(0, 10)    # the plot keeps the space on resize
        split.setStretchFactor(1, 1)
        split.setSizes([1000, 170])
        root.addWidget(split, stretch=1)

        self.table_changed.connect(self._on_table_changed)
        self._table.add_listener(self.table_changed.emit)

        self.reload()

    def _make_collapsible(self, box, content):
        """Wire a checkable QGroupBox to actually collapse, not just hide its
        content. Hiding `content` alone leaves the box's height unchanged --
        QSplitter panes hold whatever size they were last given and don't
        re-measure just because a child's size hint shrank. Clamping the box's
        maximumHeight to its collapsed size hint, then nudging the splitter to
        re-apply its sizes, is what actually frees the space for the other panes.
        """
        def on_toggled(checked):
            content.setVisible(checked)
            box.setMaximumHeight(16777215 if checked else box.sizeHint().height())
            if self._split is not None:
                self._split.setSizes(self._split.sizes())
        box.toggled.connect(on_toggled)

    # ------------------------------------------------------------------ query
    def _build_query_box(self):
        box = QGroupBox("What energy should I use?")
        box.setCheckable(True)
        box.setChecked(True)
        outer = QVBoxLayout(box)

        content = QWidget()
        self._make_collapsible(box, content)
        outer.addWidget(content)
        outer = QVBoxLayout(content)

        row = QHBoxLayout()
        self.q_fuel = QComboBox()
        self.q_fuel.setEditable(True)
        self.q_fuel.setMinimumWidth(170)
        self.q_fuel.currentTextChanged.connect(self._on_query_changed)
        row.addWidget(QLabel("Fuel:"))
        row.addWidget(self.q_fuel)

        self.q_phi = self._spin(0.01, 20.0, 1.0, 3)
        row.addWidget(QLabel("φ:"))
        row.addWidget(self.q_phi)
        self.q_p = self._spin(1.0, 10000.0, 760.0, 1)
        row.addWidget(QLabel("P (Torr):"))
        row.addWidget(self.q_p)
        self.q_o2 = self._spin(0.0, 1.0, 0.21, 4)
        row.addWidget(QLabel("XO2:"))
        row.addWidget(self.q_o2)
        self.q_h2o = self._spin(0.0, 0.99, 0.0, 4)
        row.addWidget(QLabel("XH2O:"))
        row.addWidget(self.q_h2o)

        for w in (self.q_phi, self.q_p, self.q_o2, self.q_h2o):
            w.valueChanged.connect(self._on_query_changed)

        if self._sweep is not None:
            fill = QPushButton("From Sweep")
            fill.setToolTip("Fill from the Equivalence Sweep's current settings.")
            fill.clicked.connect(self._fill_from_sweep)
            row.addWidget(fill)
        row.addStretch(1)
        outer.addLayout(row)

        self.q_result = QLabel("—")
        self.q_result.setWordWrap(True)
        self.q_result.setTextFormat(Qt.RichText)
        outer.addWidget(self.q_result)
        return box

    def _on_query_changed(self, *_):
        self._do_query()

    def _query_conditions(self):
        return {
            "fuel": self.q_fuel.currentText().strip(),
            "phi": self.q_phi.value(),
            "total_pressure_torr": self.q_p.value(),
            "x_o2_ox": self.q_o2.value(),
            "x_h2o_ox": self.q_h2o.value(),
        }

    def _do_query(self):
        conditions = self._query_conditions()
        if not conditions["fuel"]:
            self.q_result.setText(f"<span style='color:{theme.error()};'>Pick a fuel.</span>")
            return
        result = self._table.lookup(conditions)
        setpoint = self._table.recommend_setpoint(result.energy_mj)

        if not result.has_data:
            self.q_result.setText(
                f"<b style='font-size:15px;color:{theme.error()};'>{result.energy_mj:.4g} mJ "
                f"— TABLE DEFAULT</b> <span style='color:{theme.error()};'>nothing "
                f"characterises this fuel; a placeholder, not a measurement.</span>")
            return

        # Show the whole chain: estimate, each factor, and the resolution path.
        # A derived value carries a x40-ish multiplier and it should never be
        # possible to read the target without seeing why it's that large.
        factors = f"× {result.factor_reference:g} (reference)"
        if result.factor_transform != 1.0:
            factors += f" × {result.factor_transform:g} (transform)"
        head = (f"<b style='font-size:15px;'>{result.energy_mj:.4g} mJ</b> target "
                f"&nbsp;<span style='color:{theme.hint()};'>= {result.measured_energy_mj:.4g} mJ "
                f"estimated {factors}</span>")

        colour = {"reference": theme.accent(), "derived": theme.warning(),
                  "blend": theme.warning()}.get(result.path, theme.error())
        lines = [head, f"<span style='color:{colour};'>{result.provenance}</span>"]
        if result.extrapolated:
            lines.append(f"<span style='color:{theme.error()};'>Outside the measured range on at "
                         "least one axis — the estimate is an extrapolation.</span>")
        if setpoint is not None:
            lines.append(f"Setpoint: <b>{setpoint.capacitor.capacitance_uf} µF "
                         f"@ {setpoint.voltage_kv:.2f} kV</b> "
                         f"(delivers {setpoint.delivered_energy_mj:.4g} mJ)"
                         + (f" &nbsp;<span style='color:{theme.error()};'>{setpoint.note}</span>"
                            if not setpoint.feasible else ""))
        if result.contributing:
            lines.append(f"<span style='color:{theme.hint()};'>from {len(result.contributing)} "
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

    # -------------------------------------------------------------------- map
    def _build_map_box(self):
        box = QGroupBox("Coverage")
        # Expanding, so the stretch factor in the parent layout actually gives
        # this box the spare height instead of leaving it at its size hint.
        box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        box.setCheckable(True)
        box.setChecked(True)
        outer = QVBoxLayout(box)

        content = QWidget()
        self._make_collapsible(box, content)
        outer.addWidget(content)
        outer = QVBoxLayout(content)
        # Every pixel of chrome here comes straight off the figure.
        outer.setContentsMargins(6, 4, 6, 4)
        outer.setSpacing(4)

        row = QHBoxLayout()
        # One fuel at a time; the view facets over XO2/XH2O internally, so
        # there is no slice dropdown any more -- every slice is on screen.
        row.addWidget(QLabel("Gas:"))
        self.group_combo = QComboBox()
        self.group_combo.setMinimumWidth(280)
        self.group_combo.currentIndexChanged.connect(self._on_group_changed)
        row.addWidget(self.group_combo)
        self.plan_btn = QPushButton("Test Plan…")
        self.plan_btn.setToolTip("Which conditions this fuel still needs, for either "
                                 "a full reference sweep or a 1-/16-anchor "
                                 "characterisation.")
        self.plan_btn.clicked.connect(self._show_test_plan)
        row.addWidget(self.plan_btn)
        row.addStretch(1)

        self.record_btn = QPushButton("Record Measurement…")
        self.record_btn.setToolTip("Manually log a measured ignition energy.")
        self.record_btn.clicked.connect(self._open_record_dialog)
        row.addWidget(self.record_btn)

        self.mie_btn = QPushButton("Run MIE Test…")
        self.mie_btn.setToolTip("Automated minimum-ignition bracketing. Not implemented "
                                "yet — it will write results here through the same path "
                                "as manual entry.")
        self.mie_btn.clicked.connect(self._run_mie_test)
        row.addWidget(self.mie_btn)
        outer.addLayout(row)

        self.map = MieSurfaceView(self._table, log_fn=self._log)
        self.map.record_clicked.connect(self._on_map_point)
        outer.addWidget(self.map, stretch=1)

        self.coverage_label = QLabel()
        self.coverage_label.setWordWrap(True)
        self.coverage_label.setStyleSheet(f"color: {theme.hint()};")
        outer.addWidget(self.coverage_label)
        return box

    def _on_group_changed(self, _idx):
        self._refresh_map()
        self._refresh_records()

    def _current_fuel(self):
        return self.group_combo.currentData()

    def _refresh_map(self):
        self.map.set_fuel(self._current_fuel())

    def _on_map_point(self, record):
        """Select the clicked record in the list below and scroll to it."""
        for row, r in enumerate(self._shown):
            if r is record:
                self.records_table.selectRow(row)
                self.records_table.scrollToItem(self.records_table.item(row, 0))
                return

    # ---------------------------------------------------------------- records
    def _build_records_box(self):
        box = QGroupBox("Records")
        box.setCheckable(True)
        box.setChecked(True)
        outer = QVBoxLayout(box)

        content = QWidget()
        self._make_collapsible(box, content)
        outer.addWidget(content)
        outer = QVBoxLayout(content)

        filt = QHBoxLayout()
        filt.addWidget(QLabel("Show:"))
        self.scope_combo = QComboBox()
        self.scope_combo.addItems(["current surface", "all records"])
        self.scope_combo.currentIndexChanged.connect(self._refresh_records)
        filt.addWidget(self.scope_combo)
        self.source_combo = QComboBox()
        self.source_combo.addItems(_SOURCE_FILTER)
        self.source_combo.currentIndexChanged.connect(self._refresh_records)
        filt.addWidget(self.source_combo)
        self.count_label = QLabel("")
        self.count_label.setStyleSheet(f"color: {theme.hint()};")
        filt.addWidget(self.count_label)
        filt.addStretch(1)

        self.note_btn = QPushButton("Edit Note…")
        self.note_btn.clicked.connect(self._edit_note)
        filt.addWidget(self.note_btn)
        self.shots_btn = QPushButton("View Shots…")
        self.shots_btn.clicked.connect(self._view_shots)
        filt.addWidget(self.shots_btn)
        self.delete_btn = QPushButton("Delete Selected")
        self.delete_btn.clicked.connect(self._delete_selected)
        filt.addWidget(self.delete_btn)
        outer.addLayout(filt)

        self.records_table = QTableWidget(0, len(_REC_COLUMNS))
        self.records_table.setHorizontalHeaderLabels([h for _k, h in _REC_COLUMNS])
        self.records_table.verticalHeader().setVisible(False)
        self.records_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.records_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        # Read-only: records are measurements, not a spreadsheet. See the module
        # docstring. Notes change through "Edit Note...".
        self.records_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.records_table.setSortingEnabled(True)
        self.records_table.horizontalHeader().setSectionResizeMode(
            len(_REC_COLUMNS) - 1, QHeaderView.Stretch)
        # Low floor: the splitter decides how tall this actually gets, and a
        # large minimum here would eat into the plot's share on small screens.
        self.records_table.setMinimumHeight(70)
        outer.addWidget(self.records_table)

        raw = QHBoxLayout()
        note = QLabel("Stored as JSON (nests the shot logs). Export flattens it for "
                      "analysis elsewhere.")
        note.setStyleSheet(f"color: {theme.hint()};")
        note.setWordWrap(True)
        raw.addWidget(note, stretch=1)
        for label, slot, tip in [
            ("Capacitor Bank…", self._edit_capacitors,
             "The bank the setpoint solver picks from. Every recommended voltage "
             "depends on these values."),
            ("View Raw Data", self._open_raw, "Open ignition_energy.json in your editor."),
            ("Export CSV…", self._export_csv, "One row per condition, with measured and target energy."),
            ("Export Shots CSV…", self._export_shots_csv, "One row per individual firing."),
        ]:
            b = QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            raw.addWidget(b)
        outer.addLayout(raw)
        return box

    def _visible_records(self):
        fuel = self._current_fuel()
        if self.scope_combo.currentIndex() == 0 and fuel:
            records = [r for r in self._table.records
                       if r.conditions.get("fuel") == fuel]
        else:
            records, _caps = self._table.snapshot()
        mode = self.source_combo.currentIndex()
        if mode == 1:
            records = [r for r in records if r.source == "empirical"]
        elif mode == 2:
            records = [r for r in records if r.source != "empirical"]
        return records

    def _refresh_records(self, *_):
        records = self._visible_records()
        self._shown = records

        self.records_table.setSortingEnabled(False)
        self.records_table.setRowCount(len(records))
        for row, rec in enumerate(records):
            c = rec.conditions
            values = {
                "phi": f"{float(c.get('phi', 0)):g}",
                "total_pressure_torr": f"{float(c.get('total_pressure_torr', 0)):g}",
                "measured": f"{rec.energy_mj:.4g}",
                # per-fuel: derived fuels also carry the transform factor
                "target": f"{rec.energy_mj * self._table.total_factor_for(c.get('fuel', '')):.4g}",
                "source": rec.source,
                "shots": str(rec.n_shots) if rec.shots else "—",
                "timestamp": (rec.timestamp or "").replace("T", " "),
                "note": rec.note or "",
            }
            for col, (key, _h) in enumerate(_REC_COLUMNS):
                item = QTableWidgetItem(values[key])
                if key == "source" and rec.source == "empirical":
                    item.setForeground(QColor(theme.success()))
                self.records_table.setItem(row, col, item)
        self.records_table.setSortingEnabled(True)
        self.records_table.resizeColumnsToContents()

        total = len(self._table.records)
        self.count_label.setText(f"{len(records)} shown of {total} total")

    def _selected_records(self):
        rows = sorted({i.row() for i in self.records_table.selectedIndexes()})
        return [(r, self._shown[r]) for r in rows if r < len(self._shown)]

    # -------------------------------------------------------------- mutations
    def _open_record_dialog(self):
        names = set(self._table.fuels())
        if self._gamma is not None:
            try:
                names.update(self._gamma.names())
            except Exception:
                pass
        dlg = RecordMeasurementDialog(
            self._table, fuel_names=names, prefill=self._query_conditions(),
            log_fn=self._log, parent=self)
        dlg.exec()

    def _show_test_plan(self):
        """What's left to test for the selected fuel, under each strategy."""
        fuel = self._current_fuel() or self.q_fuel.currentText().strip()
        if not fuel:
            QMessageBox.information(self, "No fuel", "Pick a fuel first.")
            return

        is_ref = self._table.is_reference(fuel)
        lines = [f"{fuel} — {'REFERENCE fuel' if is_ref else 'derived fuel'}"]
        if not is_ref:
            lines.append(f"scales off: {self._table.reference_for(fuel) or '(none)'}")
        lines.append("")

        if is_ref:
            plan = self._table.reference_plan()
            missing = self._table.missing_conditions(fuel, plan)
            lines.append(f"Full factorial sweep: {len(plan)} conditions, "
                         f"{len(plan) - len(missing)} done, {len(missing)} remaining.")
        else:
            for n in (1, 16):
                plan = self._table.anchor_plan(n)
                missing = self._table.missing_conditions(fuel, plan)
                label = ("1 anchor (standard conditions, pure rescale)" if n == 1
                         else "16 anchors (box corners, varying transform)")
                lines.append(f"{label}: {len(plan) - len(missing)}/{len(plan)} done.")
            plan = self._table.anchor_plan(16)
            missing = self._table.missing_conditions(fuel, plan)

        if missing:
            lines.append("")
            lines.append(f"Still needed ({len(missing)}):")
            for c in missing[:20]:
                lines.append(f"  φ={c['phi']:g}  P={c['total_pressure_torr']:g} Torr  "
                             f"XO2={c['x_o2_ox']:g}  XH2O={c['x_h2o_ox']:g}")
            if len(missing) > 20:
                lines.append(f"  … and {len(missing) - 20} more")
        else:
            lines.append("")
            lines.append("Nothing outstanding.")
        QMessageBox.information(self, "Test plan", "\n".join(lines))

    def _run_mie_test(self):
        QMessageBox.information(
            self, "MIE test not implemented",
            "The automated minimum-ignition test isn't built yet.\n\n"
            "When it is, it will run a bracketing sequence on the rig and write "
            "its result here automatically — same records, same shot log, through "
            "the same call manual entry uses. Until then, run the test by hand and "
            "log it with “Record Measurement…”.")

    def _edit_note(self):
        sel = self._selected_records()
        if len(sel) != 1:
            QMessageBox.information(self, "Select one record",
                                    "Pick exactly one record to annotate.")
            return
        _row, rec = sel[0]
        text, ok = QInputDialog.getText(self, "Edit note", "Note:", text=rec.note or "")
        if not ok:
            return
        records, caps = self._table.snapshot()
        rev = self._table.revision
        for r in records:
            if r is rec:
                r.note = text
                break
        try:
            self._table.replace_all(records=records, capacitors=caps,
                                    expect_revision=rev)
        except StaleTableError as e:
            QMessageBox.warning(self, "Table changed", f"{e}\n\nNothing was saved.")
            return
        self._log("Updated a record note.")

    def _view_shots(self):
        sel = self._selected_records()
        if len(sel) != 1:
            QMessageBox.information(self, "Select one record",
                                    "Pick exactly one record to see its shot log.")
            return
        _row, rec = sel[0]
        if not rec.shots:
            QMessageBox.information(
                self, "No shot log",
                "This record has no individual shots stored.\n\n"
                "Records written before the shot log existed, and hand-entered "
                "ones without it, carry only the final measured energy.")
            return
        lines = [f"{'energy (mJ)':>12}   ignited   note", "-" * 46]
        for s in rec.shots:
            lines.append(f"{s.energy_mj:>12.4g}   "
                         f"{'YES' if s.ignited else 'no ':^7}   {s.note or ''}")
        ignited = rec.ignited_shots
        lines.append("")
        lines.append(f"{len(rec.shots)} shot(s), {len(ignited)} ignited")
        if ignited:
            lines.append(f"lowest ignited: {min(s.energy_mj for s in ignited):.4g} mJ")
        lines.append(f"recorded measurement: {rec.energy_mj:.4g} mJ")
        QMessageBox.information(self, "Shot log", "\n".join(lines))

    def _delete_selected(self):
        sel = self._selected_records()
        if not sel:
            return
        measured = sum(1 for _r, rec in sel if rec.source == "empirical")
        msg = f"Delete {len(sel)} record(s)?"
        if measured:
            msg += (f"\n\n{measured} of them are MEASURED data. Deleting measured "
                    f"points loses real bench results — this cannot be undone.")
        if QMessageBox.question(self, "Delete records?", msg,
                                QMessageBox.Yes | QMessageBox.No,
                                QMessageBox.No) != QMessageBox.Yes:
            return
        doomed = {id(rec) for _r, rec in sel}
        records, caps = self._table.snapshot()
        rev = self._table.revision
        keep = [r for r in records if id(r) not in doomed]
        try:
            self._table.replace_all(records=keep, capacitors=caps, expect_revision=rev)
        except StaleTableError as e:
            QMessageBox.warning(self, "Table changed", f"{e}\n\nNothing was deleted.")
            return
        self._log(f"Deleted {len(records) - len(keep)} ignition-energy record(s).")

    # ----------------------------------------------------------------- export
    def _edit_capacitors(self):
        from gui.capacitor_bank_dialog import CapacitorBankDialog
        dlg = CapacitorBankDialog(self._table, log_fn=self._log, parent=self)
        if dlg.exec():
            self._do_query()      # setpoints depend on the bank

    def _open_raw(self):
        import os
        try:
            os.startfile(str(self._table.path))   # noqa: S606 -- Windows-only tool
        except OSError as e:
            QMessageBox.warning(self, "Could not open", str(e))

    def _export_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export records CSV",
                                              "ignition_energy.csv", "CSV (*.csv)")
        if path:
            self._table.export_csv(path)
            self._log(f"Exported ignition-energy records to {path}")

    def _export_shots_csv(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export shots CSV",
                                              "ignition_shots.csv", "CSV (*.csv)")
        if path:
            self._table.export_shots_csv(path)
            self._log(f"Exported shot log to {path}")

    # ----------------------------------------------------------------- reload
    def reload(self):
        # Every fuel with records, plus the references even if untested yet --
        # a reference with no data is exactly what you want to notice.
        fuels = sorted(set(self._table.fuels()) |
                       set(self._table.references.values()))
        fuels = [f for f in fuels if f]
        current = self._current_fuel()
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        for fuel in fuels:
            role = ("REFERENCE" if self._table.is_reference(fuel)
                    else f"→{self._table.reference_for(fuel) or '?'}")
            n = sum(1 for r in self._table.records
                    if r.conditions.get("fuel") == fuel)
            self.group_combo.addItem(f"{fuel} [{role}] — {n} record(s)", fuel)
        if current in fuels:
            self.group_combo.setCurrentIndex(fuels.index(current))
        self.group_combo.blockSignals(False)

        names = set(self._table.fuels())
        if self._gamma is not None:
            try:
                names.update(self._gamma.names())
            except Exception:
                pass
        keep = self.q_fuel.currentText()
        self.q_fuel.blockSignals(True)
        self.q_fuel.clear()
        self.q_fuel.addItems(sorted(n for n in names if n))
        if keep:
            self.q_fuel.setCurrentText(keep)
        self.q_fuel.blockSignals(False)

        self._refresh_map()
        self._refresh_records()
        self._refresh_coverage()
        self._do_query()

    def _refresh_coverage(self):
        cov = self._table.coverage()
        refs = self._table.reference_fuels()
        factors = (f"Factors at lookup: ×{self._table.factor_reference:g} reference"
                   f" (+ ×{self._table.factor_transform:g} for derived fuels and blends)")
        ref_desc = ", ".join(f"{k}: {v}" for k, v in sorted(refs.items())) or "none set"

        if not cov:
            self.coverage_label.setText(
                f"No records yet — every condition returns the table default.  "
                f"References — {ref_desc}.")
            self.coverage_label.setStyleSheet(f"color: {theme.error()};")
            return
        total = sum(n for n, _e in cov.values())
        emp = sum(e for _n, e in cov.values())
        warnings = self._table.factor_warnings()
        text = (f"{total} record(s) across {len(cov)} fuel(s); {emp} measured, "
                f"{total - emp} seeded.  References — {ref_desc}.  {factors}")
        if warnings:
            text += "  ⚠ " + "; ".join(warnings)
        self.coverage_label.setText(text)
        self.coverage_label.setStyleSheet(
            f"color: {theme.error()};" if warnings else
            (f"color: {theme.hint()};" if emp else f"color: {theme.warning()};"))

    @Slot()
    def _on_table_changed(self):
        self.reload()

    def _spin(self, lo, hi, default, decimals):
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setValue(default)
        s.setMinimumWidth(85)
        return s
