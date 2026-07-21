"""Hardware registry: loads config/components.yaml and exposes every component
by its procedure-document label (hw["V1"], hw["SPT"], hw["MP"]).

The registry is deliberately decoupled from *how* relays/sensors actually work:
it's handed a relay backend (real or simulated) and a sensor hub, and wires each
component to them. Swap the backend for SimulatedRelayBackend and the entire
component tree runs with no hardware attached.
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from hardware.components import (
    AC,
    ManualAC,
    PlaceholderActuator,
    Pump,
    SC,
    ThreeWayValve,
    Valve,
)

logger = logging.getLogger(__name__)

_DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config" / "components.yaml"

# kinds that are excluded from the component tree entirely (owned elsewhere).
_RESERVED_KINDS = {"reserved"}


class Hardware:
    def __init__(self, relay_backend, sensor_hub=None, *,
                 config_path=None, dpt_sensor=None):
        """
        :param relay_backend: object with .set(relay_num_1_32, on: bool) -> bool
        :param sensor_hub: object exposing named gauge readers (see hardware/sensors.py);
                           may be None in pure-simulate contexts that don't read sensors.
        :param dpt_sensor: optional DptSensor (hardware/dpt_stub.py). If given, registered as "DPT".
        """
        self._backend = relay_backend
        self._sensor_hub = sensor_hub
        self._dpt_sensor = dpt_sensor
        self._components: dict[str, object] = {}
        self._load(Path(config_path) if config_path else _DEFAULT_CONFIG)

    def _load(self, config_path: Path):
        with open(config_path) as f:
            cfg = yaml.safe_load(f) or {}

        for label, spec in cfg.get("components", {}).items():
            kind = spec.get("kind", "valve")
            if kind in _RESERVED_KINDS:
                continue
            component = self._build(label, spec, kind)
            if component is not None:
                self._components[label] = component

        logger.info("Loaded %d components from %s", len(self._components), config_path.name)

    def _build(self, label, spec, kind):
        common = dict(
            description=spec.get("description", ""),
            default_state=spec.get("default_state", "off"),
            elevated_state=spec.get("elevated_state", "on"),
            default_label=spec.get("default_label"),
            elevated_label=spec.get("elevated_label"),
            group=spec.get("group"),
            kind=kind,
        )
        relay = spec.get("relay")

        if kind == "valve":
            return Valve(label, relay, self._backend, **common)
        if kind == "three_way_valve":
            return ThreeWayValve(label, relay, self._backend, **common)
        if kind == "pump":
            return Pump(label, relay, self._backend, **common)
        if kind == "placeholder_actuator":
            return PlaceholderActuator(label, relay, self._backend, **common)
        if kind == "manual_valve":
            return ManualAC(label, self._backend, **common)
        if kind == "sensor":
            return self._build_sensor(label, spec)
        if kind == "placeholder_sensor":
            if self._dpt_sensor is not None:
                return self._dpt_sensor
            return None   # DPT not provided; skip
        logger.warning("Unknown component kind %r for %s; skipping.", kind, label)
        return None

    def _build_sensor(self, label, spec):
        backends = spec.get("sensor_backends", [])
        unit = spec.get("unit", "Torr")
        group = spec.get("group")
        description = spec.get("description", "")

        def reader():
            if self._sensor_hub is None:
                return None
            return self._sensor_hub.read_primary(backends)

        return SC(label, reader, description=description, unit=unit, group=group)

    # -- access --------------------------------------------------------------
    def __getitem__(self, label):
        return self._components[label]

    def __contains__(self, label):
        return label in self._components

    def __iter__(self):
        return iter(self._components.values())

    def get(self, label, default=None):
        return self._components.get(label, default)

    def bind_context(self, ctx):
        """Give every manual component the run context so its prompts route to
        the GUI/CLI. Called by the engine before a job runs."""
        for c in self._components.values():
            if isinstance(c, ManualAC):
                c.bind_context(ctx)

    def actuators(self):
        """All AC components (excludes sensors and manual valves)."""
        return [c for c in self._components.values()
                if isinstance(c, AC) and not isinstance(c, ManualAC)]

    def manual_components(self):
        return [c for c in self._components.values() if isinstance(c, ManualAC)]

    def sensors(self):
        return [c for c in self._components.values() if isinstance(c, SC)]

    def by_group(self):
        """dict[group] -> list of components, preserving insertion order."""
        groups: dict[str, list] = {}
        for c in self._components.values():
            groups.setdefault(getattr(c, "group", None), []).append(c)
        return groups
