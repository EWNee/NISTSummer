"""Master Procedure: Startup Sequence (skipped on sequential trials).

build_steps(params) expands this phase into a flat list of StepSpecs. The
ordering here -- together with the letters in appendix_map.py -- is the seam a
V3 revision edits; the appendix bodies never change.

NOTE (procedure gap, still open in V3): the master sequence lists "Air Purge
Mixing Lines" but neither V2 nor V3 defines a matching appendix (A-R). It's
represented here as an inline placeholder that narrates the gap and continues.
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
    # V3 dropped V2's parenthetical gas list here; the bottles that matter are
    # whatever the recipe actually doses, so name those instead of a fixed list.
    ctx.prompt("Open the required reactant bottles.")


def _air_purge_mixing_lines_placeholder(hw, ctx, **_):
    ctx.narrate("[PLACEHOLDER] 'Air Purge Mixing Lines' has no defined appendix "
                "in ProcedureV3 (A-R) -- skipping.")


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

    # V2 swapped R1/R2 onto the shared CO2/CH4 lines here via Appendix J. V3
    # gives them their own valves (V7/V8), so there is no swap step any more --
    # they just get bled like any other reactant line below.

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
    # (see the Procedures tab, gui/procedures_panel.py) -- queue it separately
    # when needed, rather than bundling it into every startup run.

    return steps
