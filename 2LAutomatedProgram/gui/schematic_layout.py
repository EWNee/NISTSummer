"""Presentation metadata for the Manual Control Panel.

This is a PLACEHOLDER for the eventual graphical plumbing schematic (the GUI doc
wants relays overlaid on a diagram of the real setup). For now components are
grouped by subsystem. When a real schematic image arrives, this is the file that
gains per-component (x, y) overlay coordinates and a background image path --
the relay-to-component wiring in manual_control_panel.py doesn't change.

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
