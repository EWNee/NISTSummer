"""Appendix C. Post-Ignition Purge Chamber.

Fast purge of HF out of the chamber using N2, then air. Exhausts through the HF
scrubber.

IMPORTANT: this appendix must NOT halt on a failed default-state check -- right
after ignition the chamber legitimately isn't in default state. The engine
enforces this via APPENDIX_MAP's skip_default_state_check_on_failure=True for
this entry; nothing special is needed in the body here.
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
    ctx.sleep(t["air_purge_sec"])
    hw["GIV"].close()
    hw["V4"].close()
    hw["PVV"].close()

    evacuate_manifold.run(hw, ctx)
