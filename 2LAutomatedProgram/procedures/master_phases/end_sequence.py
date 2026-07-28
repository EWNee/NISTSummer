"""Master Procedure: End Sequence.

ProcedureV3's End Sequence is three steps:

    1. Check all components in default state
    2. Clean System                     (Appendix P)
    3. Optionally, Hand Clean Chamber   (Appendix Q)

This existed as a phase, was dropped as redundant (the engine already runs a
default-state check after every step, so it was "just Appendix P"), and is back
now that Procedures is a first-class tab: "end the session" is a thing operators
do as one action, and making them remember it means P is one click among
seventeen appendices.

Appendix Q is opt-in via params -- hand-cleaning means pulling the chamber
apart, which is not something to queue by default at the end of every session.
"""

from core.safety import check_default_state
from procedures.jobs import StepSpec, appendix_step


def _check_default_state_inline(hw, ctx, **_):
    ctx.narrate("Checking all components are in default state...")
    check_default_state(hw, halt_on_failure=True)


def build_steps(params=None, *, hand_clean=False):
    """:param hand_clean: also queue Appendix Q (manual chamber teardown)."""
    steps = [
        StepSpec("inline", "default_state_check", "Check all components in default state",
                 run=_check_default_state_inline),
        appendix_step("P"),   # Clean System
    ]
    if hand_clean:
        steps.append(appendix_step("Q"))   # Hand Clean Chamber
    return steps
