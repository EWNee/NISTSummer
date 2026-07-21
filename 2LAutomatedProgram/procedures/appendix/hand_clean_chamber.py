"""Appendix Q. Hand Clean Chamber.

Fully manual deep cleaning. The program just walks the operator through the
physical steps, then runs Clean System (Appendix P) at the end.
"""

from procedures.appendix import clean_system

NAME = "Hand Clean Chamber"

_STEPS = [
    "Disconnect the PCB pressure gage cable and the N2 line.",
    "Use a torque wrench to remove the connector bolts.",
    "Place cardboard near the chamber, upside down.",
    "Remove the upper half of the chamber and place it on the cardboard.",
    "Put on nitrile gloves.",
    "Clean the inner chamber walls and threaded ports with kim-wipes and ethanol.",
    "Use the shop-vac to remove kim-wipe debris from the chamber.",
    "Put the upper chamber half back in place.",
    "Replace the connector bolts with a torque wrench.",
    "Reconnect the PCB pressure gage cable and the N2 line.",
]


def run(hw, ctx, **params):
    ctx.narrate("Appendix Q: Hand Clean Chamber (manual)")
    for step in _STEPS:
        ctx.prompt(step)
    clean_system.run(hw, ctx)
