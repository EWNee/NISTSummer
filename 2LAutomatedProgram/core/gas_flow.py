"""The three parallel gas flow branches; a fill test drives one at a time."""

GAS_FLOW_VALVES = ("HFGV", "MFGV", "LFGV")
DEFAULT_GAS_FLOW_VALVE = "MFGV"


def valve_unavailable_reason(hw, label):
    """Explain why a branch can't be pulsed, or return None if configured."""
    valve = hw.get(label) if label in GAS_FLOW_VALVES else None
    if valve is None:
        return f"{label!r} is not a gas flow valve."
    if valve.relay_num is None:
        return f"{label} has no assigned relay. Configure it in the Relay Map."
    if valve.valve_type != "solenoid":
        return f"{label} must be configured as a solenoid to run a fill or pulse test."
    return None


def unclosed_branches(hw):
    """Mapped branches not known closed, including unacknowledged writes."""
    return [label for label in GAS_FLOW_VALVES
            if (valve := hw.get(label)) is not None and valve.relay_num is not None
            and (valve.is_elevated or valve.flow_position is not False)]
