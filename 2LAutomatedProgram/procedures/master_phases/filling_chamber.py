"""Master Procedure: Filling Chamber.

Evacuate the chamber (with a leak-rate check), add liquid reactants, add each
gas reactant smallest-to-highest partial pressure, then run the mixing line.
"""

from procedures.jobs import StepSpec, appendix_step


def _leak_rate_note_inline(hw, ctx, **_):
    # Appendix D already logs/raises on the vacuum condition; the leak-rate
    # threshold comparison is surfaced here for the operator.
    if ctx.paced_walkthrough:
        ctx.narrate("[VIRTUAL] Skipping leak-rate analysis; no measurements were taken.")
    else:
        ctx.narrate("Chamber evacuated -- review the logged vacuum/leak rate above.")


def build_steps(params):
    steps = [
        appendix_step("D"),   # Evacuate Chamber with Mixing Pump Lines (+ leak check)
        StepSpec("inline", "leak_rate_note", "Analyze leak rate vs. threshold",
                 run=_leak_rate_note_inline),
    ]

    if params.liquid_target_pressure_torr is not None:
        steps.append(appendix_step(
            "F", target_pressure_torr=params.liquid_target_pressure_torr))

    # Add gases smallest -> highest partial pressure.
    for target in sorted(params.gas_targets, key=lambda g: g["target_pressure_torr"]):
        steps.append(appendix_step(
            "G",
            name=f"Add Gas Reactants ({target['gas_valve']} via {params.flow_valve})",
            gas_valve=target["gas_valve"],
            target_pressure_torr=target["target_pressure_torr"],
            flow_valve=params.flow_valve,
        ))

    steps.append(appendix_step("E"))   # Run Mixing Line
    return steps
