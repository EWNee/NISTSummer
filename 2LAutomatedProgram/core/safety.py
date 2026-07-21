"""Default-state safety check.

ProcedureV2.docx requires that all components be in their default state (Table 1)
before AND after every appendix subprocess. If the check fails, the program
throws an error and pauses -- except Appendix C (Post-Ignition Purge Chamber),
which explicitly must NOT halt on a failed check (the chamber isn't in default
state right after ignition, which is the whole reason C runs).

State is software-tracked (the relay modules have no coil-status readback), so
this verifies each AC's last-commanded state, not verified hardware state.
Manual components (MV1, MV2, MEV) have no feedback and are excluded -- the
appendices that flip them prompt the operator explicitly instead.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# Watchdog is owned by WatchdogPulser and pulses constantly; never part of the
# default-state model. (It's already excluded from the registry via kind:reserved,
# but keep the name here as defense in depth.)
_EXCLUDED_LABELS = frozenset({"WD"})


class DefaultStateCheckError(RuntimeError):
    def __init__(self, violations):
        self.violations = list(violations)
        super().__init__("Default-state check failed for: " + ", ".join(self.violations))


def check_default_state(hardware, *, halt_on_failure=True, exclude=_EXCLUDED_LABELS):
    """Return a list of component labels not in their default state (empty = OK).

    Manual components (is_default_state() -> None) are skipped. If
    halt_on_failure and there are violations, raises DefaultStateCheckError.
    """
    violations = []
    for c in hardware.actuators():
        if c.label in exclude:
            continue
        state = c.is_default_state()
        if state is None:
            continue   # manual / no feedback
        if not state:
            violations.append(c.label)

    if violations:
        msg = "Default-state check failed for: " + ", ".join(violations)
        if halt_on_failure:
            logger.error(msg)
            raise DefaultStateCheckError(violations)
        logger.warning("%s (continuing -- halt_on_failure=False)", msg)
    return violations
