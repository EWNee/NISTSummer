"""Master Procedure: End Sequence.

Verify default state and clean the system. Hand Clean Chamber (Appendix Q) is
its own standalone subprocess now (see gui/subprocess_library_panel.py) --
queue it separately after End Sequence when a deep clean is actually needed,
rather than bundling it into every run.
"""

from core.safety import check_default_state
from procedures.jobs import StepSpec, appendix_step


def _check_default_state_inline(hw, ctx, **_):
    ctx.narrate("End sequence: checking all components in default state...")
    check_default_state(hw, halt_on_failure=True)


def build_steps(params):
    return [
        StepSpec("inline", "default_state_check", "Check all components in default state",
                 run=_check_default_state_inline),
        appendix_step("P"),   # Clean System
    ]
