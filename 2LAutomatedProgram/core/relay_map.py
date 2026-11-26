"""User overrides for relay numbers and valve roles.

config/components.yaml holds the PROCEDURE DEFAULTS -- exactly what Table 1 of
ProcedureV3.docx says. This module layers an optional, user-editable override
file (config/relay_map.yaml) on top of it, so the bench can be rewired, or a
valve repurposed, without editing the procedure mirror.

    components.yaml  (procedure default, tracked in git)
           |
           v
    relay_map.yaml   (local overrides, written by the Relay Map GUI tab)
           |
           v
    Hardware registry

Only components that are actually overridden appear in the override file, so
an unchanged component silently follows the procedure default forever -- if a
later procedure revision moves a valve, that move takes effect without anyone
having to clear a stale override.

The override file is intentionally absent by default. A missing file, an empty
file, or an unparseable one all mean "no overrides" (the last is logged, not
raised -- a corrupt local file must never stop the program from starting with
procedure defaults).
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from hardware.watchdog import WATCHDOG_RELAY_NUM

logger = logging.getLogger(__name__)

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config" / "relay_map.yaml"

# Roles that mean "exactly one component holds this", as opposed to set membership.
SINGLETON_ROLES = ("oxidizer_o2", "oxidizer_n2", "oxidizer_air")

ALL_ROLES = ("supply", "fuel") + SINGLETON_ROLES

# Valve types the Relay Map tab's dropdown offers (kind == "valve" components
# only -- three-way valves, pumps, etc. aren't this kind of motor/solenoid
# choice). Drives actuation delay: see hardware/components.py::AC.elevate/default
# and hardware/registry.py::Hardware._apply_valve_delay.
VALVE_TYPES = ("motor_ball", "solenoid")

MIN_RELAY = 1
MAX_RELAY = 32


class RelayMapError(ValueError):
    """Raised when a proposed map is invalid (duplicate relay, out of range)."""


def default_path() -> Path:
    return _DEFAULT_PATH


def load(path=None) -> dict:
    """Return {"relays": {label: int|None}, "roles": {label: [str]},
    "valve_types": {label: str}}.

    Always returns the full shape, even when the file is missing."""
    path = Path(path) if path else _DEFAULT_PATH
    empty = {"relays": {}, "roles": {}, "valve_types": {}}
    if not path.exists():
        return empty
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except Exception as e:
        logger.warning("Could not parse %s (%s); using procedure defaults.", path.name, e)
        return empty
    if not isinstance(raw, dict):
        logger.warning("%s is not a mapping; using procedure defaults.", path.name)
        return empty

    relays = raw.get("relays") or {}
    roles = raw.get("roles") or {}
    valve_types = raw.get("valve_types") or {}
    if not isinstance(relays, dict):
        relays = {}
    if not isinstance(roles, dict):
        roles = {}
    if not isinstance(valve_types, dict):
        valve_types = {}
    # Preserve existing bench overrides across the gas valve rename. A file
    # with both names already has an explicit MFGV value; that value wins.
    for mapping in (relays, roles, valve_types):
        if "GCV" in mapping:
            mapping.setdefault("MFGV", mapping.pop("GCV"))
    # Normalize: roles values are always lists of strings.
    roles = {k: list(v) if isinstance(v, (list, tuple)) else [v]
             for k, v in roles.items() if v is not None}
    return {"relays": relays, "roles": roles, "valve_types": valve_types}


def save(relays: dict, roles: dict, path=None, valve_types: dict | None = None) -> Path:
    """Write the override file, omitting anything empty.

    `relays` maps label -> relay number or None (None = deliberately unwired,
    which is different from "not overridden" and so IS recorded)."""
    path = Path(path) if path else _DEFAULT_PATH
    doc = {}
    if relays:
        doc["relays"] = dict(relays)
    if roles:
        doc["roles"] = {k: list(v) for k, v in roles.items()}
    if valve_types:
        doc["valve_types"] = dict(valve_types)

    header = (
        "# LOCAL OVERRIDES for config/components.yaml -- written by the GUI's\n"
        "# \"Relay Map\" tab. Only components that differ from ProcedureV3's\n"
        "# Table 1 appear here; everything else follows the procedure default.\n"
        "#\n"
        "# Delete this file (or press \"Reset to Procedure Defaults\") to go back\n"
        "# to exactly what the procedure specifies.\n"
    )
    body = yaml.safe_dump(doc, sort_keys=True, default_flow_style=False) if doc else ""
    path.write_text(header + body)
    return path


def clear(path=None) -> None:
    """Remove the override file entirely (back to procedure defaults)."""
    path = Path(path) if path else _DEFAULT_PATH
    if path.exists():
        path.unlink()


def validate(assignments: dict) -> None:
    """Check a full {label: relay_num_or_None} assignment for range + collisions.

    Raises RelayMapError listing every problem found, so the GUI can show them
    all at once instead of one per save attempt."""
    problems = []
    seen: dict[int, str] = {WATCHDOG_RELAY_NUM: "WD (reserved watchdog)"}
    for label, relay in sorted(assignments.items()):
        if relay is None:
            continue
        if type(relay) is not int:
            problems.append(f"{label}: relay {relay!r} is not a whole number")
            continue
        if not (MIN_RELAY <= relay <= MAX_RELAY):
            problems.append(f"{label}: relay {relay} is outside {MIN_RELAY}-{MAX_RELAY}")
            continue
        if relay in seen:
            problems.append(f"relay {relay} is assigned to both {seen[relay]} and {label}")
            continue
        seen[relay] = label
    if problems:
        raise RelayMapError("\n".join(problems))


def validate_valve_types(valve_types: dict) -> None:
    """Check a {label: valve_type} assignment against VALVE_TYPES.

    A defensive backstop -- the GUI dropdown only ever offers legal values --
    so a bad map can't silently reach the override file."""
    problems = [f"{label}: valve type {vt!r} is not one of {VALVE_TYPES}"
                for label, vt in sorted(valve_types.items()) if vt not in VALVE_TYPES]
    if problems:
        raise RelayMapError("\n".join(problems))
