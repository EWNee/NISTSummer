"""Equivalence Sweep tab: generate a 2D grid of test conditions (equivalence
ratio x total pressure) and queue one experiment per grid point.

Inputs (per the lab's stoichiometry model, see core.combustion):
  - Fuel: pick which fuel each fuel valve is supplying from the gamma table
    (config/fuels_gamma.csv) and its mole fraction X[j]; the active fractions
    must sum to 1.00. gamma (O2 demand) is looked up per fuel. WHICH valves are
    offered comes from the "fuel" role in components.yaml (editable in the
    Relay Map tab) -- V2/V3/V7/V8 by default under ProcedureV3.
  - Oxidizer: O2 and N2 mole fractions (sum to 1.00) -> XO2ox = O2 fraction.
  - Water: mole fraction of water in the wet-oxidizer stream (O2+N2+H2O).
  - Equivalence-ratio and total-pressure ranges (each a single value or a sweep).

core.combustion turns each (phi, P) point into per-valve partial pressures
(fuels on their valves, O2/N2 on the valves holding the "oxidizer_o2"/
"oxidizer_n2" roles, water -> liquid/LIPV), which become a RecipeParams ->
build_experiment_job, exactly like a Recipe Builder run.

Flow: configure -> Preview Grid (review the table) -> Queue. Nothing is queued
until you press Queue. Edit config/fuels_gamma.csv to add/adjust fuels, then
"Reload gamma table".
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.combustion import (
    AIR_O2_FRACTION,
    FuelChoice,
    GammaTable,
    air_valve,
    build_grid,
    fuel_valves,
    n2_valve,
    o2_valve,
)
from core.gas_flow import valve_unavailable_reason
from gui import gas_flow_selector, theme
from procedures.jobs import RecipeParams, build_experiment_job

_NONE = "(none)"


class _FuelRow:
    """One fuel valve: a fuel dropdown (from the gamma table) + mole fraction."""

    def __init__(self, valve, valve_desc, gamma_table, form, on_change):
        self.valve = valve
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        self.combo = QComboBox()
        self.combo.addItem(_NONE)
        self.combo.addItems(gamma_table.names())
        self.combo.currentIndexChanged.connect(on_change)
        h.addWidget(self.combo, stretch=1)
        h.addWidget(QLabel("X ="))
        self.frac = QDoubleSpinBox()
        self.frac.setRange(0.0, 1.0)
        self.frac.setDecimals(4)
        self.frac.setSingleStep(0.05)
        self.frac.valueChanged.connect(on_change)
        h.addWidget(self.frac)
        form.addRow(f"{valve} ({valve_desc}):", row)

    def fuel_name(self):
        name = self.combo.currentText()
        return None if name == _NONE else name

    def fraction(self):
        return self.frac.value()

    def refresh_fuels(self, gamma_table):
        current = self.combo.currentText()
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.addItem(_NONE)
        self.combo.addItems(gamma_table.names())
        idx = self.combo.findText(current)
        self.combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo.blockSignals(False)


class SweepBuilderPanel(QGroupBox):
    open_run_controls = Signal()

    def __init__(self, engine, hardware, gamma_path=None, ignition_table=None,
                 timing_panel=None, log_fn=None, parent=None):
        super().__init__("Equivalence-Ratio / Pressure Sweep", parent)
        self._engine = engine
        self._hw = hardware
        self._log = log_fn or (lambda m: None)
        self._gamma_path = gamma_path
        self._gamma = (GammaTable.load(gamma_path) if gamma_path else GammaTable.load())
        self._ignition = ignition_table   # shared IgnitionEnergyTable (may be None headless)
        # Shared TimingOverridesPanel -- also read by the Procedures tab, so a
        # Startup/End job honours the same overrides as the sweep's jobs.
        self._timing_panel = timing_panel
        self._grid = []
        self._grid_recipes = []
        self._grid_ignition = []          # parallel: (LookupResult, Setpoint) per point
        self._walkthrough_jobs = {}       # job ID -> (state, detail); survives queue removal
        self._queue_halted = False

        root = QVBoxLayout(self)

        reload_row = QHBoxLayout()
        note = QLabel("Fuels & gamma from config/fuels_gamma.csv.")
        note.setStyleSheet(f"color: {theme.hint()};")
        reload_row.addWidget(note, stretch=1)
        self.edit_gamma_btn = QPushButton("Edit Gamma Table...")
        self.edit_gamma_btn.setToolTip("Edit/add fuels directly; saves to "
                                       "config/fuels_gamma.csv and reloads here.")
        self.edit_gamma_btn.clicked.connect(self._open_gamma_editor)
        reload_row.addWidget(self.edit_gamma_btn)
        self.reload_btn = QPushButton("Reload gamma table")
        self.reload_btn.setToolTip("Re-read the CSV from disk (e.g. after editing it externally).")
        self.reload_btn.clicked.connect(self._reload_gamma)
        reload_row.addWidget(self.reload_btn)
        root.addLayout(reload_row)

        # -- fuel valves (rebuilt by refresh_valves() when roles are remapped) --
        fuel_box = QGroupBox("Fuel (per valve; mole fractions X[j] must sum to 1.00)")
        self._fuel_form = QFormLayout(fuel_box)
        self._fuel_rows = []
        self.fuel_sum_label = QLabel("fuel X sum: 0.00")
        self.fuel_sum_label.setStyleSheet(f"color: {theme.hint()};")
        self._build_fuel_rows()
        root.addWidget(fuel_box)

        # -- oxidizer --
        ox_box = QGroupBox("Oxidizer")
        ox_form = QFormLayout(ox_box)
        self.ox_mode_field = QComboBox()
        self.ox_mode_field.addItems(["N2 / O2 (specific fill)", "Straight air (single supply)"])
        self.ox_mode_field.currentIndexChanged.connect(self._on_ox_mode_changed)
        ox_form.addRow("Fill method:", self.ox_mode_field)
        self.o2_field = QDoubleSpinBox()
        self.o2_field.setRange(0.0, 1.0); self.o2_field.setDecimals(4)
        self.o2_field.setSingleStep(0.01); self.o2_field.setValue(0.21)
        self.o2_field.valueChanged.connect(self._on_o2_changed)
        ox_form.addRow("O2 mole fraction (XO2ox):", self.o2_field)
        self.n2_field = QDoubleSpinBox()
        self.n2_field.setRange(0.0, 1.0); self.n2_field.setDecimals(4)
        self.n2_field.setSingleStep(0.01); self.n2_field.setValue(0.79)
        self.n2_field.valueChanged.connect(self._on_n2_changed)
        ox_form.addRow("N2 mole fraction:", self.n2_field)
        self.ox_sum_label = QLabel("O2 + N2 = 1.0000")
        self.ox_sum_label.setStyleSheet(f"color: {theme.hint()};")
        ox_form.addRow("", self.ox_sum_label)
        self.ox_air_note = QLabel(
            f"Straight air: doses on a single supply valve (V4 by default; the "
            f"\"oxidizer_air\" role in the Relay Map tab) at the standard air "
            f"O2 fraction ({AIR_O2_FRACTION:.4f}). No separate O2/N2 fill needed.")
        self.ox_air_note.setStyleSheet(f"color: {theme.hint()};")
        self.ox_air_note.setWordWrap(True)
        ox_form.addRow(self.ox_air_note)
        root.addWidget(ox_box)
        self._syncing_ox = False
        self._on_ox_mode_changed(0)

        # -- water --
        water_box = QGroupBox("Water (added as liquid, wet-oxidizer basis)")
        water_form = QFormLayout(water_box)
        self.water_field = QDoubleSpinBox()
        self.water_field.setRange(0.0, 0.99); self.water_field.setDecimals(4)
        self.water_field.setSingleStep(0.01)
        water_form.addRow("Water mole fraction of O2+N2+H2O (XH2Oox):", self.water_field)
        root.addWidget(water_box)

        # -- sweep ranges --
        range_box = QGroupBox("Sweep ranges (set steps=1 for a single value)")
        range_form = QFormLayout(range_box)
        self.phi_min, self.phi_max, self.phi_steps = self._range_row(
            range_form, "Equivalence ratio (phi)", 0.6, 1.4, 5, decimals=3)
        self.p_min, self.p_max, self.p_steps = self._range_row(
            range_form, "Total pressure (Torr)", 400.0, 760.0, 4, decimals=1)
        root.addWidget(range_box)

        # -- per-experiment settings --
        exp_box = QGroupBox("Per-experiment settings")
        exp_form = QFormLayout(exp_box)
        self.flow_combo = QComboBox()
        gas_flow_selector.refresh(self.flow_combo, self._hw)
        self.flow_combo.setToolTip(
            "Meter all gases through this branch using the existing active fill scheme. "
            "Tune the scheme for the selected valve. Liquid fills and bulk-flow "
            "purge/evacuation steps are unchanged.")
        exp_form.addRow("Gas flow valve:", self.flow_combo)
        self.trials_field = QSpinBox(); self.trials_field.setRange(1, 999)
        exp_form.addRow("Trials per grid point:", self.trials_field)
        ign_note = QLabel(
            "Ignition energy is looked up per grid point from the ignition-energy "
            "table (config/ignition_energy.json), interpolated and rounded up, then "
            "converted to a capacitor + charge voltage. See the Target E / Source / "
            "Capacitor / Voltage columns in the preview.")
        ign_note.setStyleSheet(f"color: {theme.hint()};")
        ign_note.setWordWrap(True)
        exp_form.addRow(ign_note)
        root.addWidget(exp_box)

        # -- timing overrides (shared instance; see TimingOverridesPanel) --
        if self._timing_panel is not None:
            root.addWidget(self._timing_panel)

        # -- actions + preview --
        btn_row = QHBoxLayout()
        self.preview_btn = QPushButton("Preview Grid")
        self.preview_btn.clicked.connect(self._preview)
        btn_row.addWidget(self.preview_btn)
        self.queue_btn = QPushButton("Queue —")
        self.queue_btn.setEnabled(False)
        self.queue_btn.clicked.connect(self._queue)
        btn_row.addWidget(self.queue_btn)
        root.addLayout(btn_row)

        self.status_label = QLabel("Configure the sweep, then Preview Grid.")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        self.walkthrough_speed = None
        if self._engine.ctx.simulate:
            walkthrough_box = QGroupBox("Virtual walkthrough")
            walkthrough_layout = QFormLayout(walkthrough_box)
            self.walkthrough_speed = QDoubleSpinBox()
            self.walkthrough_speed.setRange(1.0, 100.0)
            self.walkthrough_speed.setDecimals(1)
            self.walkthrough_speed.setValue(10.0)
            self.walkthrough_speed.setSuffix(" ×")
            self.walkthrough_speed.setToolTip(
                "1× uses the full configured delays. Speed is saved when you queue the sweep.")
            walkthrough_layout.addRow("Speed for new jobs:", self.walkthrough_speed)
            hint = QLabel("Configured waits are paced. Pressure checks, dosing and pressure "
                          "capture are skipped; no measurements are taken.")
            hint.setWordWrap(True)
            walkthrough_layout.addRow(hint)
            self.walkthrough_status = QLabel("Idle — queue a sweep to start the walkthrough.")
            self.walkthrough_status.setTextFormat(Qt.PlainText)
            self.walkthrough_status.setWordWrap(True)
            walkthrough_layout.addRow(self.walkthrough_status)
            self.walkthrough_controls_btn = QPushButton("Open Control Center (queue, messages, abort)")
            self.walkthrough_controls_btn.clicked.connect(lambda: self.open_run_controls.emit())
            walkthrough_layout.addRow(self.walkthrough_controls_btn)
            root.addWidget(walkthrough_box)

        self.table = QTableWidget()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        root.addWidget(self.table, stretch=1)

        self._update_derived()
        self.flow_combo.currentIndexChanged.connect(self._invalidate_flow_preview)

    def _invalidate_flow_preview(self):
        self._grid = []
        self._grid_recipes = []
        self._grid_ignition = []
        self.queue_btn.setEnabled(False)
        self.table.clear()
        self.table.setRowCount(0)
        self.status_label.setText("Gas flow selection or relay map changed — Preview Grid again.")
        self.status_label.setStyleSheet("")

    # -- oxidizer O2/N2 auto-complement --------------------------------------
    def _on_o2_changed(self, val):
        if self._syncing_ox:
            return
        self._syncing_ox = True
        self.n2_field.setValue(round(1.0 - val, 6))
        self._syncing_ox = False
        self._update_derived()

    def _on_n2_changed(self, val):
        if self._syncing_ox:
            return
        self._syncing_ox = True
        self.o2_field.setValue(round(1.0 - val, 6))
        self._syncing_ox = False
        self._update_derived()

    # -- oxidizer fill method: specific N2/O2 fill vs. straight air ---------
    def _using_air(self):
        return self.ox_mode_field.currentIndex() == 1

    def _on_ox_mode_changed(self, idx):
        air = (idx == 1)
        self.o2_field.setEnabled(not air)
        self.n2_field.setEnabled(not air)
        self.ox_air_note.setVisible(air)
        if air:
            self._syncing_ox = True
            self.o2_field.setValue(AIR_O2_FRACTION)
            self.n2_field.setValue(round(1.0 - AIR_O2_FRACTION, 6))
            self._syncing_ox = False
        self._update_derived()

    # -- derived live labels -------------------------------------------------
    def _active_fuels(self):
        out = []
        for r in self._fuel_rows:
            name = r.fuel_name()
            if name and r.fraction() > 0:
                out.append(FuelChoice(valve=r.valve, fuel_name=name,
                                      mole_fraction=r.fraction()))
        return out

    def _update_derived(self):
        fuels = self._active_fuels()
        s = sum(f.mole_fraction for f in fuels)
        ok = abs(s - 1.0) <= 1e-6 and fuels
        self.fuel_sum_label.setText(
            f"fuel X sum: {s:.4f}" + ("" if ok else "  (must be 1.00)"))
        self.fuel_sum_label.setStyleSheet(
            f"color: {theme.success()};" if ok else f"color: {theme.error()};")
        o2, n2 = self.o2_field.value(), self.n2_field.value()
        self.ox_sum_label.setText(f"O2 + N2 = {o2 + n2:.4f}")
        self.ox_sum_label.setStyleSheet(
            f"color: {theme.success()};" if abs(o2 + n2 - 1.0) <= 1e-6
            else f"color: {theme.error()};")

    # -- helpers -------------------------------------------------------------
    @staticmethod
    def _range_row(form, label, lo, hi, steps, decimals):
        row = QWidget(); h = QHBoxLayout(row); h.setContentsMargins(0, 0, 0, 0)
        lo_s = QDoubleSpinBox(); lo_s.setRange(0.0, 1e6); lo_s.setDecimals(decimals); lo_s.setValue(lo)
        hi_s = QDoubleSpinBox(); hi_s.setRange(0.0, 1e6); hi_s.setDecimals(decimals); hi_s.setValue(hi)
        n_s = QSpinBox(); n_s.setRange(1, 100); n_s.setValue(steps)
        h.addWidget(QLabel("from")); h.addWidget(lo_s)
        h.addWidget(QLabel("to")); h.addWidget(hi_s)
        h.addWidget(QLabel("steps")); h.addWidget(n_s)
        form.addRow(f"{label}:", row)
        return lo_s, hi_s, n_s

    def _build_fuel_rows(self):
        """(Re)populate one row per "fuel"-role valve, plus the X-sum label."""
        # removeRow deletes its widgets; retain the shared summary for re-use.
        self._fuel_form.removeWidget(self.fuel_sum_label)
        while self._fuel_form.rowCount():
            self._fuel_form.removeRow(0)
        self._fuel_rows = []
        for valve in fuel_valves(self._hw):
            desc = self._hw[valve].description if (self._hw and valve in self._hw) else valve
            self._fuel_rows.append(
                _FuelRow(valve, desc, self._gamma, self._fuel_form, self._update_derived))
        self._fuel_form.addRow("", self.fuel_sum_label)

    def refresh_valves(self):
        """Rebuild the fuel rows after the Relay Map tab changes valve roles.

        Any fuel/fraction the user had selected is discarded -- the set of
        valves it referred to no longer exists as configured, and silently
        carrying a selection onto a differently-roled valve would dose the
        wrong line."""
        self._build_fuel_rows()
        self._update_derived()
        gas_flow_selector.refresh(self.flow_combo, self._hw)
        self._invalidate_flow_preview()

    def _reload_gamma(self):
        try:
            self._gamma = (GammaTable.load(self._gamma_path) if self._gamma_path
                           else GammaTable.load())
        except Exception as e:
            self._log(f"Could not reload gamma table: {e}")
            return
        for r in self._fuel_rows:
            r.refresh_fuels(self._gamma)
        self._log(f"Reloaded gamma table ({len(self._gamma.names())} fuels).")

    def _open_gamma_editor(self):
        if not self._gamma_path:
            self._log("No gamma-table file path configured; cannot edit.")
            return
        from gui.gamma_table_dialog import GammaTableDialog
        dlg = GammaTableDialog(self._gamma, self._gamma_path, log_fn=self._log, parent=self)
        if dlg.exec():
            self._reload_gamma()

    # -- preview -------------------------------------------------------------
    def _preview(self):
        self.queue_btn.setEnabled(False)
        self._grid = []
        self._grid_recipes = []
        self._grid_ignition = []

        if reason := valve_unavailable_reason(self._hw, self.flow_combo.currentData()):
            self._fail(reason)
            return
        fuels = self._active_fuels()
        if not fuels:
            self._fail("Pick at least one fuel (valve + fuel + mole fraction > 0).")
            return
        o2 = self.o2_field.value()
        if o2 <= 0:
            self._fail("Oxidizer O2 mole fraction must be > 0.")
            return
        if abs(self.o2_field.value() + self.n2_field.value() - 1.0) > 1e-6:
            self._fail("O2 + N2 mole fractions must sum to 1.00.")
            return

        try:
            grid = build_grid(
                phi_range=(self.phi_min.value(), self.phi_max.value(), self.phi_steps.value()),
                pressure_range=(self.p_min.value(), self.p_max.value(), self.p_steps.value()),
                fuels=fuels, x_o2_ox=o2, x_h2o_ox=self.water_field.value(),
                gamma_table=self._gamma,
                o2_valve=o2_valve(self._hw), n2_valve=n2_valve(self._hw),
                air_valve=(air_valve(self._hw) if self._using_air() else None))
        except Exception as e:
            self._fail(f"Could not build grid: {e}")
            return

        self._grid = grid
        # look up ignition energy + setpoint per point, then build recipes
        fuel_key = self._fuel_key(fuels)
        self._grid_ignition = [self._ignition_for(gp, fuel_key, o2, self.water_field.value())
                               for gp in grid]
        self._grid_recipes = [self._recipe_for(gp, ign)
                              for gp, ign in zip(grid, self._grid_ignition)]
        self._fill_table(grid)

        n = len(grid); trials = self.trials_field.value()
        infeasible = sum(1 for _, sp in self._grid_ignition if sp is not None and not sp.feasible)
        nodata = self._nodata_count()
        self.queue_btn.setText(f"Queue {n} job(s)  ({n * trials} trials)")
        self.queue_btn.setEnabled(True)
        msg = (f"{n} grid point(s) computed. Gas flow valve: {self.flow_combo.currentData()}. "
               f"Review partial pressures + ignition "
               f"setpoints, then Queue (each row = one experiment, {trials} trial(s)).")
        if nodata:
            msg += (f"  NO IGNITION DATA for {nodata} of {n} point(s) — those use the "
                    f"table default, which is a placeholder, not a measurement. "
                    f"Add records on the Ignition Energy tab.")
        if infeasible:
            msg += (f"  WARNING: {infeasible} point(s) need more energy than the "
                    f"capacitor bank can deliver (see Voltage column).")
        self.status_label.setText(msg)
        self.status_label.setStyleSheet(
            f"color: {theme.error()};" if nodata else
            (f"color: {theme.warning()};" if infeasible else f"color: {theme.accent()};"))

    def _nodata_count(self):
        """Grid points whose ignition energy is the table default rather than
        anything derived from a record."""
        return sum(1 for res, _sp in self._grid_ignition
                   if res is None or not res.has_data)

    def _fail(self, message):
        self.status_label.setText(message)
        self.status_label.setStyleSheet(f"color: {theme.error()};")
        self.table.clear(); self.table.setRowCount(0); self.table.setColumnCount(0)

    @staticmethod
    def _fuel_key(fuels):
        from core.ignition import canonical_fuel_key
        fractions = {}
        for f in fuels:
            fractions[f.fuel_name] = fractions.get(f.fuel_name, 0.0) + f.mole_fraction
        return canonical_fuel_key(fractions)

    def _ignition_for(self, gp, fuel_key, x_o2, x_h2o):
        """Return (LookupResult, Setpoint) for a grid point, or (None, None) if no
        ignition table is configured (headless)."""
        if self._ignition is None:
            return None, None
        conditions = {"fuel": fuel_key, "phi": gp.phi,
                      "total_pressure_torr": gp.total_pressure_torr,
                      "x_o2_ox": x_o2, "x_h2o_ox": x_h2o}
        result = self._ignition.lookup(conditions)
        setpoint = self._ignition.recommend_setpoint(result.energy_mj)
        return result, setpoint

    def _recipe_for(self, gp, ignition) -> RecipeParams:
        water = gp.water_pressure_torr
        result, setpoint = ignition
        return RecipeParams(
            gas_targets=gp.gas_targets(),
            flow_valve=self.flow_combo.currentData(),
            liquid_target_pressure_torr=(round(water, 4) if water > 0 else None),
            capacitor_voltage_kv=(round(setpoint.voltage_kv, 4) if setpoint else None),
            capacitor_capacitance_uf=(setpoint.capacitor.capacitance_uf if setpoint else None),
            target_ignition_energy_mj=(result.energy_mj if result else None),
            ignition_energy_source=(result.provenance if result else ""),
            num_trials=self.trials_field.value(),
        )

    # -- what other tabs ask this panel for ----------------------------------
    def _timing_overrides(self):
        if self._timing_panel is None:
            return {}
        return self._timing_panel.collect_overrides()

    def configured_valves(self) -> list:
        """Every supply valve this sweep will dose: the selected fuels plus the
        O2 and N2 valves. Used by the Procedures tab to decide which reactant
        lines Startup Sequence should bleed.

        Deliberately reads the CURRENT form state, not the last preview -- you
        should be able to set the fuels and immediately queue a matching Startup
        without pressing Preview first."""
        valves = [f.valve for f in self._active_fuels()]
        ox_valves = ([air_valve(self._hw)] if self._using_air()
                    else [o2_valve(self._hw), n2_valve(self._hw)])
        for v in ox_valves:
            if v and v not in valves:
                valves.append(v)
        return valves

    def first_recipe(self):
        """The first previewed grid point as a RecipeParams, or None if nothing
        has been previewed. Lets the Procedures tab queue a single mid-experiment
        phase without a second recipe form existing anywhere."""
        return self._grid_recipes[0] if self._grid_recipes else None

    def _fill_table(self, grid):
        # stable valve order: fuel valves (as configured) then oxidizer valve(s)
        valves = [f.valve for f in self._active_fuels()]
        valves += ([air_valve(self._hw)] if self._using_air()
                  else [o2_valve(self._hw), n2_valve(self._hw)])
        labels = grid[0].labels
        has_water = any(gp.water_pressure_torr > 0 for gp in grid)

        headers = ["phi", "P_total (Torr)"]
        headers += [f"{v} ({labels.get(v, v)}) Torr" for v in valves]
        if has_water:
            headers.append("Water (Torr)")
        headers += ["Target E (mJ)", "Source", "Capacitor (uF)", "Voltage (kV)"]

        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(grid))
        for row, gp in enumerate(grid):
            cells = [f"{gp.phi:.3f}", f"{gp.total_pressure_torr:.1f}"]
            cells += [f"{gp.valve_pressures.get(v, 0.0):.2f}" for v in valves]
            if has_water:
                cells.append(f"{gp.water_pressure_torr:.2f}")
            result, setpoint = self._grid_ignition[row]
            if result is None:
                cells += ["-", "(no table)", "-", "-"]
            else:
                v_txt = f"{setpoint.voltage_kv:.3f}" + ("" if setpoint.feasible else " !!")
                cells += [f"{result.energy_mj:.4g}", result.provenance,
                          f"{setpoint.capacitor.capacitance_uf:g}", v_txt]
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))
        self.table.resizeColumnsToContents()

    # -- queue ---------------------------------------------------------------
    def _queue(self):
        if not self._grid_recipes:
            return
        if reason := valve_unavailable_reason(self._hw, self.flow_combo.currentData()):
            self._fail(reason)
            return

        # A point with no matching records gets the table's default energy --
        # a placeholder number that would otherwise become a real charge
        # voltage on a real capacitor bank. Make that an explicit decision.
        nodata = self._nodata_count()
        if nodata:
            total = len(self._grid_recipes)
            answer = QMessageBox.warning(
                self, "No ignition-energy data",
                f"{nodata} of {total} grid point(s) have NO matching records in the "
                f"ignition-energy table.\n\n"
                f"Those points will use the table default "
                f"({self._ignition.meta.get('default_energy_mj', '?')} mJ if configured), "
                f"which is a placeholder — not a measurement, and not derived from "
                f"one. The recommended capacitor and charge voltage for them are "
                f"arithmetic on that placeholder.\n\n"
                f"Add records on the Ignition Energy tab, or queue anyway?",
                QMessageBox.Cancel | QMessageBox.Ok, QMessageBox.Cancel)
            if answer != QMessageBox.Ok:
                self.status_label.setText(
                    f"Not queued — {nodata} point(s) have no ignition-energy data. "
                    f"Add records on the Ignition Energy tab.")
                self.status_label.setStyleSheet(f"color: {theme.error()};")
                return
            self._log(f"Queueing {nodata} point(s) with NO ignition-energy data "
                      f"(operator acknowledged; energies are table defaults).")

        speed = self.walkthrough_speed.value() if self.walkthrough_speed is not None else None
        timings = self._timing_overrides()  # use values at Queue, not at Preview
        jobs = []
        for gp, params in zip(self._grid, self._grid_recipes):
            name = (f"Sweep phi={gp.phi:.2f} P={gp.total_pressure_torr:.0f}Torr "
                    f"via {params.flow_valve}")
            jobs.append(build_experiment_job(replace(params, timing_overrides=timings),
                                             name=name, walkthrough_speed=speed))
        if speed is not None:
            if not any(state in ("queued", "running", "paused")
                       for state, _ in self._walkthrough_jobs.values()):
                self._walkthrough_jobs.clear()
            self._walkthrough_jobs.update((job.id, ("queued", "")) for job in jobs)
            self._refresh_walkthrough_status()
        self._engine.enqueue_jobs(jobs)
        n = len(jobs)
        trials = sum(job.params["num_trials"] for job in jobs)
        self._log(f"Queued {n} sweep experiment(s) ({trials} trials total).")
        self.status_label.setText(f"Submitted {n} experiment(s). "
                                  + ("See Virtual walkthrough below." if speed is not None
                                     else "See the Job Queue."))
        self.status_label.setStyleSheet(f"color: {theme.success()};")
        self.queue_btn.setEnabled(False)

    @Slot(int, str, str)
    def on_job_status(self, job_id, state, detail):
        if job_id in self._walkthrough_jobs:
            self._walkthrough_jobs[job_id] = (state, detail)
            self._refresh_walkthrough_status()

    @Slot(bool)
    def on_queue_halted_changed(self, halted):
        self._queue_halted = halted
        if self._walkthrough_jobs:
            self._refresh_walkthrough_status()

    def _refresh_walkthrough_status(self):
        counts = Counter(state for state, _ in self._walkthrough_jobs.values())
        active = next(((state, detail) for state, detail in self._walkthrough_jobs.values()
                       if state in ("running", "paused")), None)
        if active is not None:
            state, detail = active
            headline = f"{state.capitalize()} — {detail}"
        elif counts["queued"]:
            headline = ("Paused — queue halted; use Resume Queue in Control Center."
                        if self._queue_halted else "Queued — waiting to start.")
        elif counts["stopped"] or counts["removed"]:
            headline = "Finished — not all experiments ran to completion."
        elif counts["complete_with_skips"]:
            headline = "Complete with skipped steps."
        else:
            headline = "Complete — virtual walkthrough finished."
        summary = ", ".join(f"{counts[state]} {label}" for state, label in (
            ("complete", "complete"), ("complete_with_skips", "complete with skips"),
            ("stopped", "stopped"), ("removed", "removed"), ("queued", "queued"),
        ) if counts[state])
        self.walkthrough_status.setText(f"{headline}\n{summary}" if summary else headline)
