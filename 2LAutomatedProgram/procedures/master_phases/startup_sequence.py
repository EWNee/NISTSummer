"""Master Procedure: Startup Sequence (skipped on sequential trials).

build_steps(params) expands this phase into a flat list of StepSpecs. The
ordering here -- together with the letters in appendix_map.py -- is the seam a
V3 revision edits; the appendix bodies never change.

NOTE (ProcedureV2 gap): the master sequence lists "Air Purge Mixing Lines" but
V2 defines no matching appendix (A-R). It's represented here as an inline
placeholder that narrates the gap and continues, flagged for V3.
"""

from core.safety import check_default_state
from procedures.jobs import StepSpec, appendix_step


def _check_default_state_inline(hw, ctx, **_):
    ctx.narrate("Checking all components are in default state...")
    check_default_state(hw, halt_on_failure=True)


def _startup_prompts_inline(hw, ctx, **_):
    ctx.prompt("Turn on the PCB DPT signal conditioner.")
    ctx.prompt("Turn on the Baritron (if used).")
    ctx.prompt("Turn the DAS on.")
    ctx.prompt("Ensure MEV is set to the HF scrubber path.")
    ctx.prompt("Ensure the exhaust hood is working.")
    ctx.prompt("Check all plumbing for leaks, cracks, etc.")


def _open_bottles_inline(hw, ctx, **_):
    ctx.prompt("Open the required reactant bottles (N2, Air, O2, CO2, CH4, "
               "and/or fuel reactant 3).")


def _air_purge_mixing_lines_placeholder(hw, ctx, **_):
    ctx.narrate("[PLACEHOLDER] 'Air Purge Mixing Lines' has no defined appendix "
                "in ProcedureV2 -- skipping. Define it in V3.")


def _open_liquid_container_inline(hw, ctx, **_):
    ctx.prompt("Open the liquid container.")


def _prepare_ignition_inline(hw, ctx, **_):
    ctx.prompt("Verify the 2L chamber electrodes are connected to the spark generator.")
    ctx.prompt("Inspect the ignition lines.")


def build_steps(params):
    steps = [
        StepSpec("inline", "startup_prompts", "Startup checks & signal conditioners",
                 run=_startup_prompts_inline),
        StepSpec("inline", "default_state_check", "Check all components in default state",
                 run=_check_default_state_inline),
        appendix_step("O"),   # Check Solenoid Actuation
        appendix_step("N"),   # Check VP/MP Function
        StepSpec("inline", "open_bottles", "Open reactant bottles",
                 run=_open_bottles_inline),
    ]

    # If fuel reactants 1-2 are required, swap them in (Appendix J), per line.
    for line in params.fuel_line_swaps:
        steps.append(appendix_step("J", name=f"Additional Fuel Reactants ({line})", line=line))

    # Bleed each reactant line in use (Appendix L), one per configured gas.
    for target in params.gas_targets:
        gv = target["gas_valve"]
        steps.append(appendix_step("L", name=f"Evacuate/Fill Reactant Line ({gv})", gas_valve=gv))

    steps += [
        StepSpec("inline", "open_liquid", "Open liquid container",
                 run=_open_liquid_container_inline),
        appendix_step("M"),   # Purge Liquid Line
        appendix_step("A"),   # Air Flush Chamber
        StepSpec("inline", "air_purge_mixing_lines", "Air Purge Mixing Lines (placeholder)",
                 run=_air_purge_mixing_lines_placeholder),
        appendix_step("B"),   # Vacuum Test
        appendix_step("K", recipe=params.as_recipe_dict()),   # Request User Inputs
        StepSpec("inline", "prepare_ignition", "Prepare ignition system",
                 run=_prepare_ignition_inline),
    ]

    # Change Capacitor Bank (Appendix I) is its own standalone subprocess now
    # (see gui/subprocess_library_panel.py) -- queue it separately when needed,
    # rather than bundling it into every startup run.

    return steps
