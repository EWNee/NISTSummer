"""Appendix I. Change Capacitor Bank.

Largely manual procedure for coarse adjustment of ignition energy. HIGH VOLTAGE
HAZARD: the capacitor bank hot leads can be lethal when charged.

Software-commanded capacitor discharge (IgnitionSystem.discharge_capacitor(),
hardware/hvps_ignition_stub.py) energizes the internal ignition relay for
timings.yaml's ignition_circuit.discharge_hold_sec to dump the bank. It can
still fail (DAQ absent, no ignition system wired up), in which case this
appendix fails loudly (a clear Message Window notice) rather than pretending
the bank is safe. Either way, there is no readback to CONFIRM the bank is
discharged, so the manual discharge box steps that follow are never skipped.

Params:
    ignition: IgnitionSystem instance (required for the software-discharge step)
"""

from hardware.hvps_ignition_stub import IgnitionUnavailableError

NAME = "Change Capacitor Bank"


def run(hw, ctx, *, ignition=None, **params):
    ignition = ignition or getattr(ctx, "ignition", None)
    ctx.narrate("Appendix I: Change Capacitor Bank (HIGH VOLTAGE)")

    ctx.prompt("Verify the HVPS is OFF.")
    if ignition is not None and ignition.hvps_is_on:
        ignition.hvps_off()

    ctx.prompt("Don rubber high-voltage safety gloves.")
    ctx.prompt("Unplug the positive coaxial cable lead from the HVPS.")

    # Software discharge -- fails loudly if the circuit can't be reached
    # (no DAQ, no IgnitionSystem) rather than pretending the bank is safe.
    try:
        if ignition is not None:
            ignition.discharge_capacitor()
        else:
            raise NotImplementedError("No IgnitionSystem provided.")
    except (NotImplementedError, IgnitionUnavailableError) as e:
        ctx.error(
            "Software capacitor discharge did not complete "
            f"({e}). Proceed with MANUAL discharge only, and treat the bank as "
            "LIVE until you have discharged it with the manual box."
        )

    ctx.prompt("The software cannot confirm the capacitor is safe. "
               "Discharge the capacitor with the MANUAL discharge box now.")
    ctx.prompt("Discharge against the edge of the stainless steel table.")
    ctx.prompt("Place capacitor shorting clips (with labels) on each capacitor "
               "bank terminal.")
    ctx.prompt("Disconnect the capacitor bank.")
    ctx.prompt("Connect the new capacitor bank.")
    ctx.prompt("Plug the positive lead of the power supply coaxial cable back in.")
    ctx.prompt("Confirm the system is ready to proceed.")
