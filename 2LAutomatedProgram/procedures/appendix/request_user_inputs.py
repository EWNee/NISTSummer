"""Appendix K. Request User Inputs.

In ProcedureV3 this is "a non-linear process (always showing in the GUI)
launched on startup" that collects the run parameters. In this program the
actual collection UI is the Recipe Builder panel; by the time a job runs, its
RecipeParams are already chosen and travel with the job.

This shim therefore just validates/echoes the parameters that came in with the
job, so a run is self-documenting in the log and a headless/CLI run can supply
them directly. Returns the (validated) params dict.
"""

NAME = "Request User Inputs"

_MAX_CAPACITOR_KV = 15.0   # procedure safety limit


def run(hw, ctx, *, recipe=None, **params):
    ctx.narrate("Appendix K: Request User Inputs (validating recipe)")

    if recipe is None:
        ctx.log("No recipe supplied; using defaults from timings.yaml.")
        return {}

    # Validate the capacitor voltage against the 15 kV DC safety maximum.
    voltage_kv = recipe.get("capacitor_voltage_kv")
    if voltage_kv is not None and voltage_kv > _MAX_CAPACITOR_KV:
        raise ValueError(
            f"Capacitor voltage {voltage_kv} kV exceeds the {_MAX_CAPACITOR_KV} kV DC maximum."
        )

    ctx.log(f"Recipe: gas targets={recipe.get('gas_targets')}, "
            f"liquid target={recipe.get('liquid_target_pressure_torr')} Torr, "
            f"trials={recipe.get('num_trials')}, "
            f"spark={recipe.get('spark_energy_j')} J")
    return recipe
