"""Cross-application hardware lock.

The automated GUI and 2LManualProgram/control_gui.py must never drive the relay
hardware at the same time -- both pulse the watchdog and open sockets to the
same two relay modules, which would corrupt relay state. This provides a single
OS-level advisory lock both apps acquire at startup.

The lock is an open file handle with an OS byte-range lock held for the life of
the process. The OS drops the lock automatically on exit OR crash, so there's
no stale-lockfile problem to clean up.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# Shared, well-known path both apps agree on (repo-relative, sibling tree).
_LOCK_PATH = Path(__file__).resolve().parent.parent.parent / "2LManualProgram" / ".hardware.lock"


class HardwareBusyError(RuntimeError):
    """Raised when another process already holds the hardware lock."""


class HardwareLock:
    """Acquire with acquire(); release with release() or a context manager.

    Windows uses msvcrt byte-range locking; POSIX uses fcntl.flock. Either way
    the lock is released by the OS if the process dies.
    """

    def __init__(self, path: Path = _LOCK_PATH):
        self._path = path
        self._fh = None

    def acquire(self):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self._path, "a+")
        try:
            self._os_lock(self._fh)
        except OSError as e:
            self._fh.close()
            self._fh = None
            raise HardwareBusyError(
                "The relay hardware is already in use by another program "
                "(2LManualProgram or another copy of this app). Close it first."
            ) from e
        logger.info("Acquired hardware lock at %s", self._path)
        return self

    def release(self):
        if self._fh is None:
            return
        try:
            self._os_unlock(self._fh)
        except OSError:
            pass
        self._fh.close()
        self._fh = None
        logger.info("Released hardware lock.")

    @staticmethod
    def _os_lock(fh):
        try:
            import msvcrt
            fh.seek(0)   # lock a fixed byte range regardless of file position
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except ImportError:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    @staticmethod
    def _os_unlock(fh):
        try:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except ImportError:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False
