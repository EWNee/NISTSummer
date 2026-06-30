import yaml

from hardware.base import AC, SC


class Hardware:
    """Loads config/components.yaml and exposes every component by its
    procedure-document label (e.g. hw["SPTV"], hw["V1"], hw["MP"]).
    """

    def __init__(self, config_path, simulate=False):
        self.simulate = simulate
        self._components = {}
        self._load(config_path)

    def _load(self, config_path):
        with open(config_path) as f:
            cfg = yaml.safe_load(f) or {}

        for label, spec in cfg.get("solenoid_valves", {}).items():
            self._components[label] = AC(
                label, spec["description"], spec.get("connection"),
                default_label="closed", elevated_label="open",
                simulate=self.simulate,
            )

        for label, spec in cfg.get("three_way_valves", {}).items():
            self._components[label] = AC(
                label, spec["description"], spec.get("connection"),
                default_label=spec["default_label"],
                elevated_label=spec["elevated_label"],
                simulate=self.simulate,
            )

        for label, spec in cfg.get("pumps", {}).items():
            self._components[label] = AC(
                label, spec["description"], spec.get("connection"),
                default_label="off", elevated_label="on",
                simulate=self.simulate,
            )

        for label, spec in cfg.get("pressure_sensors", {}).items():
            self._components[label] = SC(
                label,
                spec["description"],
                spec.get("connection"),
                spec.get("units", "torr"),
                simulate=self.simulate,
            )

    def __getitem__(self, label):
        return self._components[label]

    def __iter__(self):
        return iter(self._components.values())

    def get(self, label, default=None):
        return self._components.get(label, default)
