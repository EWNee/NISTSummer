"""Subsystem grouping for the button-grid Manual Control Panel.

THE SCHEMATIC ARRIVED, AND IT DID NOT LAND HERE. This file used to be the
placeholder for "one day, relays overlaid on a diagram of the real setup", and
predicted it would gain per-component (x, y) overlay coordinates and a
background image path. Neither happened, because neither is needed: the real
schematic is a vector drawing exported from the operator's own OpnPnID editor
(config/Automated2L.pnid.json), so every coordinate is READ FROM THAT FILE by
gui/pnid_scene.py rather than maintained by hand here. See
gui/schematic_control_panel.py. That is a strictly better outcome -- there is no
coordinate table to re-tune when the plumbing changes, only a re-export.

What is left in this file is what it was always actually for: the subsystem
grouping used by the BUTTON-GRID panel (gui/manual_control_panel.py), which is
still very much alive. It backs the Fill Testing and Manual Ignition tabs, and
the Control Center's ignition strip -- the ignition group has no symbol on a
plumbing P&ID, so buttons remain the only way to reach HVPS and IGT_IGB.

`group` values come from components.yaml. GROUP_ORDER/GROUP_TITLES only control
display order and headings.
"""

GROUP_ORDER = [
    "gas_supply",
    "manifold_vacuum",
    "mixing_line",
    "chamber_liquid_injection",
    "ignition",
]

GROUP_TITLES = {
    "gas_supply": "Gas Supply",
    "manifold_vacuum": "Manifold / Vacuum",
    "mixing_line": "Mixing Line",
    "chamber_liquid_injection": "Chamber / Liquid Injection",
    "ignition": "Ignition",
    "system": "System",
    None: "Other",
}


def ordered_groups(groups_present):
    """Return group keys in display order, appending any unexpected groups last."""
    ordered = [g for g in GROUP_ORDER if g in groups_present]
    extra = [g for g in groups_present if g not in GROUP_ORDER and g != "system"]
    return ordered + extra
