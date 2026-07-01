import msvcrt
import time as _time

_soft_test = False


def set_soft_test(enabled: bool):
    global _soft_test
    _soft_test = enabled


def is_soft_test() -> bool:
    return _soft_test


def _fmt(seconds: float) -> str:
    if seconds >= 3600:
        return f"{seconds/3600:.4g}h"
    if seconds >= 60:
        return f"{seconds/60:.4g}min"
    return f"{seconds:.4g}s"


def sleep(seconds: float):
    """Drop-in for time.sleep. In soft test mode the timer still runs but
    pressing Enter skips it early."""
    if not _soft_test:
        _time.sleep(seconds)
        return

    # Drain any buffered keystrokes left over from a previous prompt so a
    # stray Enter doesn't immediately skip this timer.
    while msvcrt.kbhit():
        msvcrt.getwch()

    print(f"\n    [Timer: {_fmt(seconds)}]  Press Enter to skip...", end="", flush=True)
    deadline = _time.time() + seconds
    while _time.time() < deadline:
        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in (b'\r', b'\n', '\r', '\n'):
                print("  skipped.")
                return
        _time.sleep(0.05)
    print("  done.")
