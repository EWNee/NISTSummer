import time as _time

_soft_test = False


def set_soft_test(enabled: bool):
    global _soft_test
    _soft_test = enabled


def is_soft_test() -> bool:
    return _soft_test


def sleep(seconds: float):
    """Drop-in for time.sleep; no-op in soft test mode."""
    if not _soft_test:
        _time.sleep(seconds)
