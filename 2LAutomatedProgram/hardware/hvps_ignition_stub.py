"""Ignition system placeholder.

The ignition circuit is not working yet, so the spark trigger and the HVPS
voltage/current readback are stubbed. The HVPS on/off relay (relay 29) IS real
and wired through the normal component layer, so hvps_on()/hvps_off() work
today.

The DPT/DAQ side is NO LONGER stubbed and no longer lives here -- see
hardware/dpt.py and the ignition phase.

When the ignition hardware comes online, this is the ONE file to fill in:
implement read_current_draw() and trigger(). Nothing that calls IgnitionSystem
(ignition_post_ignition.py, change_capacitor_bank.py) needs to change.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class IgnitionSystem:
    def __init__(self, hvps_component, ctx=None):
        """
        :param hvps_component: the HVPS AC component (relay 29) from the registry
        :param ctx: optional RunContext for narration/logging
        """
        self._hvps = hvps_component
        self._ctx = ctx

    def bind_context(self, ctx):
        self._ctx = ctx

    def _log(self, msg):
        if self._ctx is not None:
            self._ctx.log(msg)
        else:
            logger.info(msg)

    # -- real today ----------------------------------------------------------
    def hvps_on(self):
        self._hvps.elevate()
        self._log("HVPS on.")

    def hvps_off(self):
        self._hvps.default()
        self._log("HVPS off.")

    @property
    def hvps_is_on(self) -> bool:
        return self._hvps.is_elevated

    # -- stubbed until ignition hardware is available ------------------------
    def set_charge_voltage(self, voltage_kv: float):
        """Set the HVPS charge voltage (kV) for the desired ignition energy.

        The target energy comes from the ignition-energy lookup table
        (core.ignition), is turned into a (capacitor, voltage) setpoint by
        IgnitionEnergyTable.recommend_setpoint(), and rides on the recipe as
        RecipeParams.capacitor_voltage_kv / capacitor_capacitance_uf. The
        Ignition phase (ignition_post_ignition.py) passes that voltage here
        before trigger(). Coarse control (the capacitor itself) is a manual
        swap -- see Appendix I (change_capacitor_bank.py); this sets the fine
        (voltage) control. Not implemented until the ignition circuit works."""
        raise NotImplementedError(
            "HVPS charge-voltage control not yet implemented (ignition circuit offline)."
        )

    def read_voltage(self) -> float:
        raise NotImplementedError(
            "HVPS voltage readback not yet implemented (ignition circuit offline)."
        )

    def read_current_draw(self) -> float:
        raise NotImplementedError(
            "HVPS current-draw readback not yet implemented (ignition circuit offline)."
        )

    def trigger(self, daq_head_start_ms: float = 15.0):
        """Fire the spark. Not implemented until the ignition circuit is working.

        NOTE: this no longer starts the DAQ. The DPT capture is real today while
        the spark is not, so the ignition phase arms the recorder itself and
        waits out the head start BEFORE calling this -- see
        procedures/master_phases/ignition_post_ignition.py. By the time trigger()
        is called the DAQ is already sampling, and `daq_head_start_ms` is passed
        only so an implementation that needs to emit a hardware trigger pulse
        knows what timing the capture was armed with."""
        raise NotImplementedError(
            "Ignition trigger not yet implemented (ignition circuit offline)."
        )

    def discharge_capacitor(self):
        """Software-commanded capacitor discharge (Appendix I). Stubbed."""
        raise NotImplementedError(
            "Software capacitor discharge not yet implemented (ignition circuit offline)."
        )
