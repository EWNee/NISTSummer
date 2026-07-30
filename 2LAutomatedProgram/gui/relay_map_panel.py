"""Relay Map tab: reassign relay numbers and valve roles without editing YAML.

config/components.yaml mirrors ProcedureV3's Table 1 and is the DEFAULT. This
tab writes a thin override file (config/relay_map.yaml) on top of it, so the
bench can be rewired -- or a spare valve pressed into service as a fuel line --
without touching the procedure mirror or any Python.

Each row shows the procedure's relay for that component next to the one actually
in use, so a drifted bench is obvious at a glance; changed rows are highlighted.
"Reset to Procedure Defaults" deletes the override file outright, which means a
future procedure revision that moves a valve takes effect immediately rather
than being masked by a stale override.

Saving both persists the file AND applies the change to the live registry, so
no restart is needed. The tab is locked while automation is running -- a relay
must never be reassigned out from under a step that is mid-actuation.

ProcedureV3 lists V3/V7/V8 (the R1-R3 fuel supplies) as relay "N/A"; they are
seeded onto relays 19-21 so the procedure is runnable, and this tab is where
they get moved once the real wiring exists.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import relay_map
from gui import theme

# Column indices.
_COL_LABEL = 0
_COL_DESC = 1
_COL_TYPE = 2
_COL_PROC = 3
_COL_RELAY = 4
_COL_ROLES = 5

_HEADERS = ["Component", "Description", "Valve type",
            "Procedure relay", "Assigned relay", "Roles"]

_UNASSIGNED = 0   # QSpinBox special value: shown as "unassigned", stored as None

_ROLE_HELP = {
    "supply": "Manifold gas supply: gets a Recipe Builder field, is a legal\n"
              "gas_valve for Appendix G/L, and is cycled by Appendix O.",
    "fuel": "Selectable as a fuel in the Equivalence Sweep (needs a gamma entry).",
    "oxidizer_o2": "Where the sweep doses O2. Exactly one component.",
    "oxidizer_n2": "Where the sweep doses N2. Exactly one component.",
}


class _RoleCell(QWidget):
    """The role checkboxes for one component."""

    def __init__(self, roles, on_change):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(4, 0, 4, 0)
        h.setSpacing(10)
        self.boxes = {}
        for role in relay_map.ALL_ROLES:
            cb = QCheckBox(role)
            cb.setChecked(role in roles)
            cb.setToolTip(_ROLE_HELP.get(role, ""))
            cb.stateChanged.connect(on_change)
            h.addWidget(cb)
            self.boxes[role] = cb
        h.addStretch(1)

    def roles(self):
        return [r for r, cb in self.boxes.items() if cb.isChecked()]

    def set_roles(self, roles):
        for role, cb in self.boxes.items():
            cb.blockSignals(True)
            cb.setChecked(role in roles)
            cb.blockSignals(False)


class RelayMapPanel(QGroupBox):
    """Editor for component -> relay assignment and valve roles."""

    # Emitted after a successful save, so panels whose valve lists depend on
    # roles (Recipe Builder, Equivalence Sweep) can rebuild themselves.
    map_changed = Signal()

    def __init__(self, hardware, log_fn=None, parent=None):
        super().__init__("Relay / Role Map", parent)
        self._hw = hardware
        self._log = log_fn or (lambda m: None)
        self._rows = []          # (label, component, relay_spin, role_cell)
        self._locked = False

        root = QVBoxLayout(self)

        blurb = QLabel(
            "Relay numbers and roles default to ProcedureV3's Table 1 "
            "(config/components.yaml). Changes here are saved as local overrides "
            "in config/relay_map.yaml and applied immediately — the procedure "
            "mirror is never edited. Components ProcedureV3 lists as “N/A” "
            "(V3/V7/V8) are seeded onto relays 19–21; move them here once the "
            "real wiring is known.")
        blurb.setWordWrap(True)
        blurb.setStyleSheet(f"color: {theme.hint()};")
        root.addWidget(blurb)

        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setHorizontalHeaderLabels(_HEADERS)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(_COL_DESC, QHeaderView.Stretch)
        header.setSectionResizeMode(_COL_ROLES, QHeaderView.ResizeToContents)
        root.addWidget(self.table, stretch=1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        btns = QHBoxLayout()
        self.save_btn = QPushButton("Save && Apply")
        self.save_btn.clicked.connect(self._save)
        btns.addWidget(self.save_btn)
        self.revert_btn = QPushButton("Revert Edits")
        self.revert_btn.setToolTip("Discard unsaved edits and reload what's currently in use.")
        self.revert_btn.clicked.connect(self.reload)
        btns.addWidget(self.revert_btn)
        self.reset_btn = QPushButton("Reset to Procedure Defaults")
        self.reset_btn.setToolTip("Delete config/relay_map.yaml and go back to "
                                  "exactly what ProcedureV3 Table 1 specifies.")
        self.reset_btn.clicked.connect(self._reset)
        btns.addWidget(self.reset_btn)
        btns.addStretch(1)
        root.addLayout(btns)

        self.reload()

    # -- population ----------------------------------------------------------
    def reload(self):
        """Rebuild the table from the live registry (discards unsaved edits)."""
        components = self._hw.configurable()
        self.table.setRowCount(len(components))
        self._rows = []

        for row, (label, c) in enumerate(components):
            self._set_text(row, _COL_LABEL, label)
            self._set_text(row, _COL_DESC, c.description)
            self._set_text(row, _COL_TYPE, (c.valve_type or c.kind or "").replace("_", "/"))

            proc = c.procedure_relay
            self._set_text(row, _COL_PROC, "N/A" if proc is None else str(proc))

            spin = QSpinBox()
            spin.setRange(_UNASSIGNED, relay_map.MAX_RELAY)
            spin.setSpecialValueText("unassigned")
            spin.setValue(c.relay_num if c.relay_num is not None else _UNASSIGNED)
            spin.valueChanged.connect(self._on_edit)
            self.table.setCellWidget(row, _COL_RELAY, spin)

            roles = _RoleCell(getattr(c, "roles", []), self._on_edit)
            self.table.setCellWidget(row, _COL_ROLES, roles)

            self._rows.append((label, c, spin, roles))

        self.table.resizeColumnsToContents()
        self._on_edit()

    def _set_text(self, row, col, text):
        item = QTableWidgetItem(text)
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, col, item)

    # -- editing -------------------------------------------------------------
    def _current_relay(self, spin):
        v = spin.value()
        return None if v == _UNASSIGNED else v

    def _on_edit(self, *_):
        """Highlight rows that differ from the procedure and report collisions."""
        assignments = {label: self._current_relay(spin)
                       for label, _, spin, _ in self._rows}

        # Which relays are claimed more than once?
        counts = {}
        for relay in assignments.values():
            if relay is not None:
                counts[relay] = counts.get(relay, 0) + 1
        clashing = {r for r, n in counts.items() if n > 1}

        changed = 0
        for row, (label, c, spin, role_cell) in enumerate(self._rows):
            relay = self._current_relay(spin)
            differs = (relay != c.procedure_relay
                       or sorted(role_cell.roles()) != sorted(c.procedure_roles))
            if differs:
                changed += 1
            item = self.table.item(row, _COL_LABEL)
            if relay is not None and relay in clashing:
                item.setForeground(QBrush(QColor(theme.error())))   # collision
            elif differs:
                item.setForeground(QBrush(QColor(theme.warning())))   # overridden
            else:
                item.setForeground(QBrush())

        msgs = []
        if clashing:
            msgs.append("Relay collision on " +
                        ", ".join(str(r) for r in sorted(clashing)) +
                        " — fix before saving.")
        for role in relay_map.SINGLETON_ROLES:
            holders = [label for label, _, _, rc in self._rows if role in rc.roles()]
            if len(holders) > 1:
                msgs.append(f"{role} is on {len(holders)} components "
                            f"({', '.join(holders)}); it should be on exactly one.")
            elif not holders:
                msgs.append(f"No component holds {role}; the sweep will fall back "
                            f"to its built-in default.")
        if not msgs:
            msgs.append(f"{changed} component(s) overridden from the procedure default."
                        if changed else "Matches ProcedureV3 Table 1 exactly.")
        self.status.setText("  ".join(msgs))
        self.save_btn.setEnabled(not clashing and not self._locked)

    # -- persistence ---------------------------------------------------------
    def _save(self):
        assignments = {label: self._current_relay(spin)
                       for label, _, spin, _ in self._rows}
        try:
            relay_map.validate(assignments)
        except relay_map.RelayMapError as e:
            QMessageBox.warning(self, "Invalid relay map", str(e))
            return

        # Persist only what actually differs from the procedure, so an unchanged
        # component keeps following components.yaml if a later revision moves it.
        relay_overrides = {}
        role_overrides = {}
        for label, c, spin, role_cell in self._rows:
            relay = self._current_relay(spin)
            if relay != c.procedure_relay:
                relay_overrides[label] = relay
            roles = role_cell.roles()
            if sorted(roles) != sorted(c.procedure_roles):
                role_overrides[label] = roles

        try:
            if relay_overrides or role_overrides:
                path = relay_map.save(relay_overrides, role_overrides,
                                      self._hw.overrides_path)
            else:
                relay_map.clear(self._hw.overrides_path)
                path = self._hw.overrides_path
        except OSError as e:
            QMessageBox.warning(self, "Could not save relay map", str(e))
            return

        # Apply to the live registry: full assignment, not just the overrides,
        # so clearing an override reverts that component in this session too.
        self._hw.apply_map(
            assignments,
            {label: rc.roles() for label, _, _, rc in self._rows},
        )

        n = len(relay_overrides) + len(role_overrides)
        if n:
            self._log(f"Relay map saved to {path.name}: {len(relay_overrides)} relay "
                      f"and {len(role_overrides)} role override(s), applied live.")
        else:
            self._log("Relay map now matches ProcedureV3 defaults; overrides cleared.")
        self.reload()
        self.map_changed.emit()

    def _reset(self):
        answer = QMessageBox.question(
            self, "Reset relay map?",
            "Delete config/relay_map.yaml and return every component to the relay "
            "and roles in ProcedureV3's Table 1?\n\nUnsaved edits are discarded.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        try:
            relay_map.clear(self._hw.overrides_path)
        except OSError as e:
            QMessageBox.warning(self, "Could not reset relay map", str(e))
            return
        self._hw.apply_map(
            {label: c.procedure_relay for label, c, _, _ in self._rows},
            {label: list(c.procedure_roles) for label, c, _, _ in self._rows},
        )
        self._log("Relay map reset to ProcedureV3 defaults.")
        self.reload()
        self.map_changed.emit()

    # -- run locking ---------------------------------------------------------
    def set_locked(self, locked):
        """Disable editing while automation runs -- reassigning a relay mid-step
        would leave the previously-commanded relay energized with nothing
        tracking it."""
        self._locked = locked
        self.table.setEnabled(not locked)
        self.save_btn.setEnabled(not locked)
        self.revert_btn.setEnabled(not locked)
        self.reset_btn.setEnabled(not locked)
        if not locked:
            self._on_edit()
