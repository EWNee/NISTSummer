import logging
from abc import ABC, abstractmethod

logger = logging.getLogger(__name__)


class Component(ABC):
    def __init__(self, label, description, connection, simulate=False):
        self.label = label
        self.description = description
        self.connection = connection
        self.simulate = simulate

    @abstractmethod
    def is_default_state(self) -> bool:
        ...

    def __repr__(self):
        return f"<{type(self).__name__} {self.label}>"


class AC(Component):
    """Action Component — any binary-output device (solenoid valve, 3-way valve, pump).

    Two states: default (de-energised / safe) and elevated (energised / active).
    Convenience aliases open/close and on/off are provided so procedure code
    stays readable without knowing the underlying device type.
    """

    def __init__(self, label, description, connection,
                 default_label="off", elevated_label="on", simulate=False):
        super().__init__(label, description, connection, simulate)
        self.default_label = default_label
        self.elevated_label = elevated_label
        self._elevated = False

    @property
    def is_elevated(self):
        return self._elevated

    def elevate(self):
        self._write(True)
        self._elevated = True
        logger.info(f"{self.label} elevated -> {self.elevated_label}")

    def default(self):
        self._write(False)
        self._elevated = False
        logger.info(f"{self.label} defaulted -> {self.default_label}")

    # Aliases so solenoid-style (open/close) and pump-style (on/off) calls work.
    open = elevate
    close = default
    on = elevate
    off = default

    def is_default_state(self):
        return not self._elevated

    def _write(self, value):
        if self.simulate:
            return
        raise NotImplementedError(f"No hardware driver wired up for {self.label}")


class SC(Component):
    """Sensor Component — passive read-only device (pressure transducer, etc.)."""

    def __init__(self, label, description, connection, units="torr", simulate=False):
        super().__init__(label, description, connection, simulate)
        self.units = units

    def read(self) -> float:
        if self.simulate:
            return 0.0
        raise NotImplementedError(f"No hardware driver wired up for {self.label}")

    def is_default_state(self):
        return True
