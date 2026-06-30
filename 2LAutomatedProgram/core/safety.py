import logging

logger = logging.getLogger(__name__)


class DefaultStateCheckError(Exception):
    pass


def check_default_state(hardware, halt_on_failure=True):
    """Verify all components are in their default state (Table 1).

    Required before and after every subprocess per the procedure notes.
    Appendix C (Post-Ignition Purge Chamber) explicitly calls this with
    halt_on_failure=False, since chamber/sensor state is expected to be
    non-default immediately after ignition.
    """
    failures = [c.label for c in hardware if not c.is_default_state()]
    if failures:
        msg = f"Default-state check failed for: {', '.join(failures)}"
        if halt_on_failure:
            logger.error(msg)
            raise DefaultStateCheckError(msg)
        logger.warning(msg + " (continuing - halt_on_failure=False)")
    return failures
