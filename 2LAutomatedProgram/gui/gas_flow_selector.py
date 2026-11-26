"""Shared branch picker for both Fill Testing tools."""

from PySide6.QtCore import Qt

from core.gas_flow import DEFAULT_GAS_FLOW_VALVE, GAS_FLOW_VALVES, valve_unavailable_reason


def refresh(combo, hw):
    selected = combo.currentData() or DEFAULT_GAS_FLOW_VALVE
    combo.blockSignals(True)
    combo.clear()
    for label in GAS_FLOW_VALVES:
        valve = hw.get(label)
        name = f"{label} ({valve.description})" if valve else label
        if reason := valve_unavailable_reason(hw, label):
            name += " — unavailable"
        combo.addItem(name, label)
        combo.setItemData(combo.count() - 1, reason, Qt.ToolTipRole)
    combo.setCurrentIndex(combo.findData(selected))
    combo.blockSignals(False)
