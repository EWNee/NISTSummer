"""Hardware registry: loads config/components.yaml and exposes every component
by its procedure-document label (hw["V1"], hw["SPT"], hw["MP"]).

The registry is deliberately decoupled from *how* relays/sensors actually work:
it's handed a relay backend (real or simulated) and a sensor hub, and wires each
component to them. Swap the backend for SimulatedRelayBackend and the entire
component tree runs with no hardware attached.

Relay numbers and roles come from components.yaml (the ProcedureV3 defaults)
with config/relay_map.yaml layered on top (see core/relay_map.py). Each
component keeps `procedure_relay` alongside its live `relay_num` so the Relay
Map tab can always show, and revert to, what the procedure actually specifies.

Roles ("supply", "fuel", "oxidizer_o2", "oxidizer_n2") are how the GUI decides
which valves to offer for which job -- by_role() replaces what used to be
hardcoded valve lists in combustion.py and the recipe/sweep panels.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import yaml

from core import relay_map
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
                 config_path=None, dpt_sensor=None, overrides_path=None,
                 apply_overrides=True):
        """
        :param relay_backend: object with .set(relay_num_1_32, on: bool) -> bool
        :param sensor_hub: object exposing named gauge readers (see hardware/sensors.py);
                           may be None in pure-simulate contexts that don't read sensors.
        :param dpt_sensor: optional DptSensor (hardware/dpt.py). If given, registered as "DPT".
        :param overrides_path: config/relay_map.yaml (defaults to the standard location).
        :param apply_overrides: set False to load pure procedure defaults (used by
                                the config smoke test, which validates the doc mirror).
        """
        self._backend = relay_backend
        self._sensor_hub = sensor_hub
        self._dpt_sensor = dpt_sensor
        self._components: dict[str, object] = {}
        self.overrides_path = (Path(overrides_path) if overrides_path
                               else relay_map.default_path())
        # Whoever is actually driving relays right now holds this: the
        # ProcedureEngine's job worker, or the Fill Testing tab's runner. Both
        # are their own thread, both actuate through THIS object, and nothing
        # upstream of either one previously stopped them from doing so at the
        # same time -- acquire non-blocking before actuating, refuse to start
        # if you can't get it. See ProcedureEngine._run_job and
        # core.fill_test_runner.FillTestRunner.run.
        self.actuation_lock = threading.Lock()
        self._load(Path(config_path) if config_path else _DEFAULT_CONFIG)
        if apply_overrides:
            self._apply_overrides()

    def _load(self, config_path: Path):
        with open(config_path) as f:
            cfg = yaml.safe_load(f) or {}

        for label, spec in cfg.get("components", {}).items():
            kind = spec.get("kind", "valve")
            if kind in _RESERVED_KINDS:
                continue
            component = self._build(label, spec, kind)
            if component is None:
                continue
            # Procedure metadata, kept even for components whose relay later
            # gets overridden -- this is what "Reset to Procedure Defaults" uses.
            component.procedure_relay = spec.get("relay")
            component.procedure_roles = list(spec.get("roles") or [])
            component.roles = list(component.procedure_roles)
            component.valve_type = spec.get("valve_type")
            component.note = spec.get("note", "")
            self._components[label] = component

        logger.info("Loaded %d components from %s", len(self._components), config_path.name)

    def _apply_overrides(self):
        overrides = relay_map.load(self.overrides_path)
        for label, relay in overrides["relays"].items():
            component = self._components.get(label)
            if component is None:
                logger.warning("relay_map.yaml overrides unknown component %r; ignoring.", label)
                continue
            component.relay_num = relay
            logger.info("Relay override: %s -> %s (procedure default %s)",
                        label, relay, component.procedure_relay)
        for label, roles in overrides["roles"].items():
            component = self._components.get(label)
            if component is None:
                logger.warning("relay_map.yaml overrides roles for unknown component %r; ignoring.",
                               label)
                continue
            component.roles = list(roles)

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
        if kind == "daq_sensor":
            # The DPT is constructed by the caller (it needs to know simulate,
            # and its DAQ config comes from timings.yaml as well as this file),
            # then injected. Skipped entirely if not supplied, e.g. the config
            # smoke test, which has no reason to touch the NI driver.
            return self._dpt_sensor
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

    # -- roles ---------------------------------------------------------------
    def labels(self):
        return list(self._components)

    def by_role(self, role):
        """Labels of every component carrying `role`, in components.yaml order.

        This is the replacement for the old hardcoded FUEL_VALVES / O2_VALVE /
        N2_VALVE / _SUPPLY_VALVES lists -- callers ask what the configuration
        says rather than assuming V1-V6."""
        return [label for label, c in self._components.items()
                if role in getattr(c, "roles", ())]

    def role_holder(self, role):
        """The single label holding a singleton role (oxidizer_o2/oxidizer_n2),
        or None. If several are tagged, the first wins and the rest are logged
        -- a misconfiguration shouldn't be silent, but it also shouldn't stop a
        run mid-experiment."""
        holders = self.by_role(role)
        if not holders:
            return None
        if len(holders) > 1:
            logger.warning("Role %r held by %s; using %s.", role, holders, holders[0])
        return holders[0]

    # -- live reconfiguration (Relay Map tab) ---------------------------------
    def relay_assignments(self):
        """{label: relay_num_or_None} for every relay-capable component."""
        return {label: c.relay_num for label, c in self._components.items()
                if isinstance(c, AC) and not isinstance(c, ManualAC)}

    def configurable(self):
        """Components the Relay Map tab can reassign: everything relay-driven.
        Sensors and manual valves have no relay to move."""
        return [(label, c) for label, c in self._components.items()
                if isinstance(c, AC) and not isinstance(c, ManualAC)]

    def apply_map(self, relays: dict, roles: dict):
        """Apply a validated relay/role map in place.

        Called by the Relay Map tab after core.relay_map.validate() passes, so
        the change takes effect without restarting. Components are only ever
        reassigned while automation is idle (the tab is locked during a run),
        so no component can change relay mid-actuation."""
        for label, relay in relays.items():
            component = self._components.get(label)
            if component is not None:
                component.relay_num = relay
        for label, role_list in roles.items():
            component = self._components.get(label)
            if component is not None:
                component.roles = list(role_list)
