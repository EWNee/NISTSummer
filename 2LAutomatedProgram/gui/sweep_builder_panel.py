"""Equivalence Sweep tab: generate a 2D grid of test conditions (equivalence
ratio x total pressure) and queue one experiment per grid point.

You configure a fuel (single valve or a blend of several), an oxidizer/diluent
mix (any combination of the non-fuel valves), a fixed water mole fraction, and
the phi / total-pressure ranges. core.combustion turns each (phi, P) point into
the per-valve partial pressures + water, which become a RecipeParams ->
build_experiment_job, exactly like the Recipe Builder's single experiments.

Flow: configure -> Preview Grid (review the computed partial pressures in a
table) -> Queue (enqueues N x M jobs, x trials each). Nothing is queued until
you press Queue.

Fuel/oxidizer options and their chemistry come entirely from config/gases.yaml
(reloadable with the button), so re-plumbing a bottle or fixing an R1/R2/R3
formula needs no code change.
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
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.combustion import (
    GasesConfig,
    blended_fuel_demand,
    blended_o2_fraction,
    build_grid,
)
from procedures.jobs import RecipeParams, build_experiment_job

_MAX_CAPACITOR_KV = 15.0


def _valve_label(valve, gases):
    comp = gases.supply_valves.get(valve, {})
    species = "/".join(comp.keys()) if comp else valve
    return f"{valve} ({species})"


class _ComponentRow:
    """One valve's checkbox-like inclusion (proportion spinbox; 0 = excluded)."""

    def __init__(self, valve, label, form):
        self.valve = valve
        self.spin = QDoubleSpinBox()
        self.spin.setRange(0.0, 1000.0)
        self.spin.setDecimals(2)
        self.spin.setSingleStep(1.0)
        form.addRow(f"{label} proportion:", self.spin)

    def proportion(self):
        return self.spin.value()


class SweepBuilderPanel(QGroupBox):
    def __init__(self, engine, gases_path=None, log_fn=None, parent=None):
        super().__init__("Equivalence-Ratio / Pressure Sweep", parent)
        self._engine = engine
        self._log = log_fn or (lambda m: None)
        self._gases_path = gases_path
        self._gases = (GasesConfig.load(gases_path) if gases_path
                       else GasesConfig.load())
        self._grid = []          # cached from last successful preview
        self._grid_recipes = []  # parallel list of RecipeParams

        root = QVBoxLayout(self)

        reload_row = QHBoxLayout()
        self._config_note = QLabel()
        self._config_note.setStyleSheet("color: gray;")
        self._config_note.setWordWrap(True)
        reload_row.addWidget(self._config_note, stretch=1)
        self.reload_btn = QPushButton("Reload gases.yaml")
        self.reload_btn.setToolTip("Re-read fuel/oxidizer options and formulas from "
                                   "config/gases.yaml (e.g. after flipping V1 to R1).")
        self.reload_btn.clicked.connect(self._reload_gases)
        reload_row.addWidget(self.reload_btn)
        root.addLayout(reload_row)

        # -- fuel + oxidizer component boxes (rebuilt on reload) --
        self._fuel_box = QGroupBox()
        self._ox_box = QGroupBox()
        root.addWidget(self._fuel_box)
        root.addWidget(self._ox_box)
        self._build_component_boxes()

        # -- water --
        water_box = QGroupBox("Water (added as liquid, fixed mole fraction)")
        water_form = QFormLayout(water_box)
        self.water_field = QDoubleSpinBox()
        self.water_field.setRange(0.0, 0.99)
        self.water_field.setDecimals(4)
        self.water_field.setSingleStep(0.01)
        water_form.addRow("Water mole fraction:", self.water_field)
        root.addWidget(water_box)

        # -- sweep ranges --
        range_box = QGroupBox("Sweep ranges")
        range_form = QFormLayout(range_box)
        self.phi_min, self.phi_max, self.phi_steps = self._range_row(
            range_form, "Equivalence ratio (phi)", 0.6, 1.4, 5, decimals=3)
        self.p_min, self.p_max, self.p_steps = self._range_row(
            range_form, "Total pressure (Torr)", 400.0, 760.0, 4, decimals=1)
        root.addWidget(range_box)

        # -- per-experiment settings --
        exp_box = QGroupBox("Per-experiment settings")
        exp_form = QFormLayout(exp_box)
        self.trials_field = QSpinBox()
        self.trials_field.setRange(1, 999)
        exp_form.addRow("Trials per grid point:", self.trials_field)
        self.voltage_field = QDoubleSpinBox()
        self.voltage_field.setRange(0.0, _MAX_CAPACITOR_KV)
        self.voltage_field.setDecimals(2)
        self.voltage_field.setSuffix(" kV")
        exp_form.addRow("Capacitor voltage (<= 15 kV):", self.voltage_field)
        self.capacitance_field = QDoubleSpinBox()
        self.capacitance_field.setRange(0.0, 10000.0)
        self.capacitance_field.setDecimals(3)
        self.capacitance_field.setSuffix(" uF")
        exp_form.addRow("Capacitance:", self.capacitance_field)
        root.addWidget(exp_box)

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

        self.table = QTableWidget()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        root.addWidget(self.table, stretch=1)

    # -- config-driven component boxes ---------------------------------------
    def _build_component_boxes(self):
        self._config_note.setText(
            f"Fuel/oxidizer options from config/gases.yaml. "
            f"Fuels: {', '.join(self._gases.fuel_valves()) or '(none)'} | "
            f"Oxidizer/diluent: {', '.join(self._gases.oxidizer_valves()) or '(none)'}")

        # fuel box
        self._fuel_box.setTitle("Fuel (blend by setting >1 proportion; e.g. 50/50)")
        _clear_box(self._fuel_box)
        fuel_form = QFormLayout(self._fuel_box)
        self._fuel_rows = [
            _ComponentRow(v, _valve_label(v, self._gases), fuel_form)
            for v in self._gases.fuel_valves()
        ]
        self._fuel_demand_label = QLabel("blended O2 demand: —")
        self._fuel_demand_label.setStyleSheet("color: gray;")
        fuel_form.addRow("", self._fuel_demand_label)
        for r in self._fuel_rows:
            r.spin.valueChanged.connect(self._update_derived)

        # oxidizer box
        self._ox_box.setTitle("Oxidizer / diluent mix (any combination)")
        _clear_box(self._ox_box)
        ox_form = QFormLayout(self._ox_box)
        self._ox_rows = [
            _ComponentRow(v, _valve_label(v, self._gases), ox_form)
            for v in self._gases.oxidizer_valves()
        ]
        self._ox_o2_label = QLabel("mix O2 fraction: —")
        self._ox_o2_label.setStyleSheet("color: gray;")
        ox_form.addRow("", self._ox_o2_label)
        for r in self._ox_rows:
            r.spin.valueChanged.connect(self._update_derived)

    def _reload_gases(self):
        try:
            self._gases = (GasesConfig.load(self._gases_path) if self._gases_path
                           else GasesConfig.load())
        except Exception as e:
            self._log(f"Could not reload gases.yaml: {e}")
            return
        self._build_component_boxes()
        self._log("Reloaded gases.yaml.")

    def _components(self, rows):
        return {r.valve: r.proportion() for r in rows if r.proportion() > 0}

    def _update_derived(self):
        fuel = self._components(self._fuel_rows)
        ox = self._components(self._ox_rows)
        try:
            self._fuel_demand_label.setText(
                f"blended O2 demand D = {blended_fuel_demand(fuel, self._gases):.3f}")
            self._fuel_demand_label.setStyleSheet("color: black;")
        except Exception:
            self._fuel_demand_label.setText("blended O2 demand: (select fuel)")
            self._fuel_demand_label.setStyleSheet("color: gray;")
        try:
            self._ox_o2_label.setText(
                f"mix O2 fraction y = {blended_o2_fraction(ox, self._gases):.4f}")
            self._ox_o2_label.setStyleSheet("color: black;")
        except Exception:
            self._ox_o2_label.setText("mix O2 fraction: (needs an O2-bearing valve)")
            self._ox_o2_label.setStyleSheet("color: gray;")

    # -- helpers -------------------------------------------------------------
    @staticmethod
    def _range_row(form, label, lo, hi, steps, decimals):
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        lo_s = QDoubleSpinBox(); lo_s.setRange(0.0, 1e6); lo_s.setDecimals(decimals); lo_s.setValue(lo)
        hi_s = QDoubleSpinBox(); hi_s.setRange(0.0, 1e6); hi_s.setDecimals(decimals); hi_s.setValue(hi)
        n_s = QSpinBox(); n_s.setRange(1, 100); n_s.setValue(steps)
        h.addWidget(QLabel("from")); h.addWidget(lo_s)
        h.addWidget(QLabel("to")); h.addWidget(hi_s)
        h.addWidget(QLabel("steps")); h.addWidget(n_s)
        form.addRow(f"{label}:", row)
        return lo_s, hi_s, n_s

    # -- preview -------------------------------------------------------------
    def _preview(self):
        self.queue_btn.setEnabled(False)
        self._grid = []
        self._grid_recipes = []

        fuel = self._components(self._fuel_rows)
        ox = self._components(self._ox_rows)
        if not fuel:
            self._fail("Select at least one fuel valve (proportion > 0).")
            return
        if not ox:
            self._fail("Select at least one oxidizer/diluent valve (proportion > 0).")
            return

        try:
            grid = build_grid(
                phi_range=(self.phi_min.value(), self.phi_max.value(), self.phi_steps.value()),
                pressure_range=(self.p_min.value(), self.p_max.value(), self.p_steps.value()),
                fuel_components=fuel, ox_components=ox,
                water_mole_fraction=self.water_field.value(), gases=self._gases)
        except Exception as e:
            self._fail(f"Could not build grid: {e}")
            return

        self._grid = grid
        self._grid_recipes = [self._recipe_for(gp) for gp in grid]
        self._fill_table(grid)

        n_points = len(grid)
        trials = self.trials_field.value()
        self.queue_btn.setText(f"Queue {n_points} job(s)  ({n_points * trials} trials)")
        self.queue_btn.setEnabled(True)
        self.status_label.setText(
            f"{n_points} grid point(s) computed. Review the partial pressures below, "
            f"then Queue. Each row becomes one experiment ({trials} trial(s) each).")
        self.status_label.setStyleSheet("color: #1a5276;")

    def _fail(self, message):
        self.status_label.setText(message)
        self.status_label.setStyleSheet("color: #c0392b;")
        self.table.clear()
        self.table.setRowCount(0)
        self.table.setColumnCount(0)

    def _recipe_for(self, gp) -> RecipeParams:
        water = gp.water_pressure_torr
        return RecipeParams(
            gas_targets=gp.gas_targets(),
            liquid_target_pressure_torr=(round(water, 4) if water > 0 else None),
            capacitor_voltage_kv=(self.voltage_field.value()
                                  if self.voltage_field.value() > 0 else None),
            capacitor_capacitance_uf=(self.capacitance_field.value()
                                      if self.capacitance_field.value() > 0 else None),
            num_trials=self.trials_field.value(),
        )

    def _fill_table(self, grid):
        # union of valves used (stable order: fuel valves then oxidizer valves)
        valves = [r.valve for r in self._fuel_rows if r.proportion() > 0]
        valves += [r.valve for r in self._ox_rows if r.proportion() > 0]
        has_water = any(gp.water_pressure_torr > 0 for gp in grid)

        headers = ["phi", "P_total (Torr)"] + [f"{v} (Torr)" for v in valves]
        if has_water:
            headers.append("Water (Torr)")

        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(grid))
        for row, gp in enumerate(grid):
            cells = [f"{gp.phi:.3f}", f"{gp.total_pressure_torr:.1f}"]
            cells += [f"{gp.valve_pressures.get(v, 0.0):.2f}" for v in valves]
            if has_water:
                cells.append(f"{gp.water_pressure_torr:.2f}")
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))
        self.table.resizeColumnsToContents()

    # -- queue ---------------------------------------------------------------
    def _queue(self):
        if not self._grid_recipes:
            return
        n = 0
        for gp, params in zip(self._grid, self._grid_recipes):
            name = f"Sweep phi={gp.phi:.2f} P={gp.total_pressure_torr:.0f}Torr"
            job = build_experiment_job(params, name=name)
            self._engine.enqueue_job(job)
            n += 1
        self._log(f"Queued {n} sweep experiment(s) "
                  f"({n * self.trials_field.value()} trials total).")
        self.status_label.setText(f"Queued {n} experiment(s). See the Job Queue.")
        self.status_label.setStyleSheet("color: #27ae60;")
        self.queue_btn.setEnabled(False)


def _clear_box(box):
    """Remove any existing layout+children from a QGroupBox so it can be rebuilt."""
    old = box.layout()
    if old is not None:
        while old.count():
            item = old.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        # reparent the old layout to a throwaway widget so a new one can be set
        QWidget().setLayout(old)
