"""Appendix I. Change Capacitor Bank.

Largely manual procedure for coarse adjustment of ignition energy. HIGH VOLTAGE
HAZARD: the capacitor bank hot leads can be lethal when charged.

Software-commanded capacitor discharge depends on the ignition circuit, which
isn't working yet -- IgnitionSystem.discharge_capacitor() raises
NotImplementedError. This appendix runs the human-facing steps up to that point;
when the software discharge is needed it fails loudly (with a clear Message
Window notice) rather than pretending the bank is safe. The operator can still
fall back to the manual discharge box steps that follow.

Params:
    ignition: IgnitionSystem instance (required for the software-discharge step)
"""

NAME = "Change Capacitor Bank"


def run(hw, ctx, *, ignition=None, **params):
    ignition = ignition or getattr(ctx, "ignition", None)
    ctx.narrate("Appendix I: Change Capacitor Bank (HIGH VOLTAGE)")

    ctx.prompt("Verify the HVPS is OFF.")
    if ignition is not None and ignition.hvps_is_on:
        ignition.hvps_off()

    ctx.prompt("Don rubber high-voltage safety gloves.")
    ctx.prompt("Unplug the positive coaxial cable lead from the HVPS.")

    # Software discharge -- stubbed until the ignition circuit is available.
    try:
        if ignition is not None:
            ignition.discharge_capacitor()
        else:
            raise NotImplementedError("No IgnitionSystem provided.")
    except NotImplementedError as e:
        ctx.error(
            "Software capacitor discharge is not yet available "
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
