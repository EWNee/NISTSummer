import logging

from core.prompts import confirm
from procedures.appendix import h_purge_manifold

logger = logging.getLogger(__name__)

# Mirrors the literal order of the procedure doc.
_CHECK_SEQUENCE = [
    ("ac", "MVV"),
    ("ac", "VRV"),
    ("ac", "PVV"),
    ("ac", "SPTV"),
    ("ac", "LIPV"),
    ("ac", "N2IV"),
    ("ac", "MPIV"),
    ("ac", "MP32"),
    ("ac", "GIV"),
    ("ac", "MP31"),
]

# MVE is a manual 3-way exhaust valve — operator cycles it manually.
_MVE_DEFAULT_DESC = "Chamber in, vent out"
_MVE_ELEVATED_DESC = "Chamber in, vacuum out"


def _check_ac(component):
    component.elevate()
    confirm(f"Confirm {component.label} actuated to {component.elevated_label}.")
    component.default()
    confirm(f"Confirm {component.label} actuated to {component.default_label}.")


def run(hw, cfg):
    """Appendix O. Check Solenoid Actuation."""
    logger.info("Running Appendix O: Check Solenoid Actuation")

    for _, label in _CHECK_SEQUENCE:
        _check_ac(hw[label])

    confirm(
        f"Manually cycle MVE: set to elevated position ({_MVE_ELEVATED_DESC}), "
        f"then back to default ({_MVE_DEFAULT_DESC}). Confirm when done."
    )

    h_purge_manifold.run(hw, cfg)

    for label in ["V1", "V2", "V3", "V4", "V5", "V6"]:
        _check_ac(hw[label])
        h_purge_manifold.run(hw, cfg)


if __name__ == "__main__":
    import yaml

    from hardware.registry import Hardware

    hw = Hardware("config/components.yaml", simulate=True)
    cfg = yaml.safe_load(open("config/timings.yaml"))
    run(hw, cfg)
