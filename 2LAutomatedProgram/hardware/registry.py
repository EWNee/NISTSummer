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

from core import relay_map, sensor_prefs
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

# Fallback motor-ball travel time if timings.yaml is supplied but doesn't
# define these keys. See hardware/components.py::AC.elevate/default.
_DEFAULT_MOTOR_OPEN_SEC = 15
_DEFAULT_MOTOR_CLOSE_SEC = 15


class Hardware:
    def __init__(self, relay_backend, sensor_hub=None, *,
                 config_path=None, dpt_sensor=None, overrides_path=None,
                 apply_overrides=True, timings=None, spt_gauge_path=None):
        """
        :param relay_backend: object with .set(relay_num_1_32, on: bool) -> bool
        :param sensor_hub: object exposing named gauge readers (see hardware/sensors.py);
                           may be None in pure-simulate contexts that don't read sensors.
        :param dpt_sensor: optional DptSensor (hardware/dpt.py). If given, registered as "DPT".
        :param overrides_path: config/relay_map.yaml (defaults to the standard location).
        :param apply_overrides: set False to load pure procedure defaults (used by
                                the config smoke test, which validates the doc mirror).
        :param timings: parsed timings.yaml, used only for motor-ball valve travel
                        time. Left None (the default in every test/smoke script)
                        means motor-ball valves actuate with no delay -- only the
                        real GUI wiring (gui/main_window_support.py) passes this.
        :param spt_gauge_path: config/spt_gauge.yaml (defaults to the standard
                               location). Which real gauge (mensor/baritron/omega)
                               hw["SPT"] reads -- see core/sensor_prefs.py.
        """
        self._backend = relay_backend
        self._sensor_hub = sensor_hub
        self._dpt_sensor = dpt_sensor
        self._timings = timings or {}
        self._components: dict[str, object] = {}
        self.overrides_path = (Path(overrides_path) if overrides_path
                               else relay_map.default_path())
        self.spt_gauge_path = (Path(spt_gauge_path) if spt_gauge_path
                               else sensor_prefs.default_path())
        self._spt_gauge = sensor_prefs.load(self.spt_gauge_path)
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
        # The new branch has no live default. Reject an invalid manual YAML
        # assignment before it could drive the watchdog or another device.
        assignments = self.relay_assignments()
        if (low_relay := assignments.get("LFGV")) is not None:
            relay_map.validate({label: relay for label, relay in assignments.items()
                                if relay == low_relay})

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
            component.procedure_valve_type = spec.get("valve_type")
            component.valve_type = component.procedure_valve_type
            self._apply_valve_delay(component)
            component.note = spec.get("note", "")
            self._components[label] = component

        logger.info("Loaded %d components from %s", len(self._components), config_path.name)

    def _apply_valve_delay(self, component):
        """Set open_delay_sec/close_delay_sec from valve_type + timings.yaml.

        Motor-ball valves take real time to travel; solenoids (MFGV, LCV) don't.
        Re-run whenever valve_type changes (load, override, live reassignment)
        so the two never drift apart."""
        if not self._timings or getattr(component, "valve_type", None) != "motor_ball":
            component.open_delay_sec = 0.0
            component.close_delay_sec = 0.0
            return
        g = self._timings.get("global", {})
        component.open_delay_sec = g.get("motor_valve_open_sec", _DEFAULT_MOTOR_OPEN_SEC)
        component.close_delay_sec = g.get("motor_valve_close_sec", _DEFAULT_MOTOR_CLOSE_SEC)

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
        for label, valve_type in overrides.get("valve_types", {}).items():
            component = self._components.get(label)
            if component is None:
                logger.warning("relay_map.yaml overrides valve type for unknown component %r; "
                               "ignoring.", label)
                continue
            component.valve_type = valve_type
            self._apply_valve_delay(component)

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
            # Read exactly the operator-selected gauge if it's one of this
            # component's valid backends (see core/sensor_prefs.py) -- e.g. an
            # SPT reading should not silently fall back to a DIFFERENT physical
            # gauge than the one selected. Falls back to the hub's own
            # preference order only for a sensor with no selection of its own.
            if backends and self._spt_gauge in backends:
                return self._sensor_hub.read(self._spt_gauge)
            return self._sensor_hub.read_primary(backends)

        return SC(label, reader, description=description, unit=unit, group=group)

    # -- SPT gauge selection ---------------------------------------------------
    @property
    def spt_gauge(self) -> str:
        """Which physical gauge hw["SPT"] currently reads from."""
        return self._spt_gauge

    def set_spt_gauge(self, gauge: str) -> None:
        """Change the live selection -- takes effect on the very next read, no
        component rebuild needed (the reader above reads self._spt_gauge fresh
        each call). Does NOT persist; call core.sensor_prefs.save() for that."""
        if gauge not in sensor_prefs.GAUGES:
            raise ValueError(f"{gauge!r} is not one of {sensor_prefs.GAUGES}")
        self._spt_gauge = gauge

    # -- access --------------------------------------------------------------
    def __getitem__(self, label):
        return self._components[label]

    def __contains__(self, label):
        return label in self._components

    def __iter__(self):
        return iter(self._components.values())

    def get(self, label, default=None):
        return self._components.get(label, default)

    def close_many(self, labels, *, log_fn=None):
        """Close several components CONCURRENTLY instead of one after another.

        Every "abort/finish -- close everything this sequence touched"
        cleanup in the app (FillTestRunner, FillTestJobRunner,
        PulseCharacterizationJobRunner, MixingVolumeRunner) used to do this as
        a plain sequential loop, `.default()` then the next. That is fine for
        solenoids (MFGV, LCV: no travel-time wait) but SPTV/GIV/the supply
        valves/etc. are motor-ball valves that each block for a REAL
        motor_valve_close_sec (config/timings.yaml, currently 15s) while they
        physically swing shut -- see hardware/components.py::AC._actuation_wait.
        Closing three or four of them one at a time stacks that wait 3-4x
        deep for no reason: nothing about valve A finishing its travel is a
        precondition for valve B starting its own, they're independent motors
        on independent relays. That stacked wait was the actual cause of "I
        hit Abort and it took 30+ seconds to get manual control back" --
        the manual panel doesn't unlock until the aborting step's cleanup
        returns, and the cleanup was waiting out N travel times back to back
        instead of the one travel time this takes when done in parallel.

        Unknown/None labels are skipped silently (same as the old loops
        indexing hw.get(label)); a failure on one valve is logged and does
        not stop the others from closing -- same guarantee those loops made,
        just concurrently instead of one at a time."""
        _log = log_fn or (lambda m: None)
        targets = [(label, self._components.get(label)) for label in labels
                  if label is not None]
        targets = [(label, c) for label, c in targets if c is not None]

        def _close(label, component):
            try:
                component.default()
            except Exception as e:
                _log(f"{label} close FAILED: {e}")

        threads = [threading.Thread(target=_close, args=(label, c), daemon=True,
                                    name=f"close-{label}")
                  for label, c in targets]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def bind_context(self, ctx):
        """Give every AC the run context: manual components need it for their
        operator prompts, and every AC needs it so motor-ball valve travel-time
        waits can be fast-forwarded in skip_waits (soft test) mode. Called by
        the engine before a job runs; shared by the manual/terminal panels
        since they actuate the same Hardware instance.

        Also hands the context this rig's actuation_lock, which is how
        RunContext.pause_for_actuation tells an automated travel wait from an
        operator's own manual valve click -- see that method. The two share one
        context precisely BECAUSE they drive the same components, so the lock
        is the only thing left that distinguishes them.

        Optional, because this method has always taken anything context-shaped
        -- the checks in tests_manual pass small stubs with just the fields the
        code under test reads. A stub without it simply never sees the lock,
        which reads as "no automation": the conservative answer, since it means
        waiting out a travel time rather than cutting one short."""
        bind_lock = getattr(ctx, "bind_actuation_lock", None)
        if bind_lock is not None:
            bind_lock(self.actuation_lock)
        for c in self._components.values():
            if isinstance(c, AC):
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

    def apply_map(self, relays: dict, roles: dict, valve_types: dict | None = None):
        """Apply a validated relay/role/valve-type map in place.

        Called by the Relay Map tab after core.relay_map.validate() (and
        .validate_valve_types()) passes, so the change takes effect without
        restarting. Components are only ever reassigned while automation is
        idle (the tab is locked during a run), so no component can change
        relay mid-actuation."""
        for label, relay in relays.items():
            component = self._components.get(label)
            if component is not None:
                component.relay_num = relay
        for label, role_list in roles.items():
            component = self._components.get(label)
            if component is not None:
                component.roles = list(role_list)
        for label, valve_type in (valve_types or {}).items():
            component = self._components.get(label)
            if component is not None:
                component.valve_type = valve_type
                self._apply_valve_delay(component)
