"""Appendix C. Post-Ignition Purge Chamber.

Fast purge of HF out of the chamber using N2, then air. Exhausts through the HF
scrubber.

CHANGED IN V3: ProcedureV2 carried the line "DO NOT HALT PROGRAM IF DEFAULT
STATE CHECK FAILS" on this appendix; V3 drops it, so this entry no longer sets
skip_default_state_check_on_failure in APPENDIX_MAP and a failed default-state
check WILL halt the run here, same as anywhere else.
"""

from procedures.appendix import evacuate_manifold

NAME = "Post-Ignition Purge Chamber"


def run(hw, ctx, **params):
    t = ctx.t("post_ignition_purge_chamber")
    ctx.narrate("Appendix C: Post-Ignition Purge Chamber (N2 then air)")

    hw["PVV"].open()
    ctx.sleep(t["pvv_settle_sec"])
    hw["N2IV"].open()
    ctx.sleep(t["n2_purge_sec"])
    hw["N2IV"].close()

    hw["V4"].open()
    hw["GIV"].open()
    hw["HFGV"].open()   # V3: full-flow air purge of the HF out of the chamber
    ctx.sleep(t["air_purge_sec"])
    hw["HFGV"].close()
    hw["GIV"].close()
    hw["V4"].close()
    hw["PVV"].close()

    evacuate_manifold.run(hw, ctx)
