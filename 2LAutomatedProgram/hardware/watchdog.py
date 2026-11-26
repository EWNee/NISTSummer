"""Watchdog pulser.

The relay controller locks out ALL relay commands unless relay 32 (the
watchdog) is toggled at least once a minute. control_gui.py handles this with
MainWindow._watchdog_loop; this is the same logic extracted into a plain
thread so it runs identically whether launched from the GUI or run_headless.py.

Timings come from timings.yaml's `global` section (falling back to the values
hardcoded in control_gui.py) so they stay tunable.
"""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)

WATCHDOG_RELAY_NUM = 32
_DEFAULT_ON_SEC = 0.25
_DEFAULT_OFF_SEC = 44.75


class WatchdogPulser:
    """Pulses the watchdog relay ON for on_sec, OFF for off_sec, forever, on a
    daemon thread, until stop() is called."""

    def __init__(self, relay_backend, on_sec=_DEFAULT_ON_SEC, off_sec=_DEFAULT_OFF_SEC,
                 relay_num=WATCHDOG_RELAY_NUM):
        self._backend = relay_backend
        self._on_sec = on_sec
        self._off_sec = off_sec
        self._relay_num = relay_num
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="watchdog")
        self._thread.start()
        logger.info("Watchdog started: relay %d ON %gs / OFF %gs.",
                    self._relay_num, self._on_sec, self._off_sec)

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._backend.set(self._relay_num, True)
            except Exception as e:
                logger.error("Watchdog ON pulse failed: %s", e)
            if self._stop.wait(self._on_sec):
                break
            try:
                self._backend.set(self._relay_num, False)
            except Exception as e:
                logger.error("Watchdog OFF pulse failed: %s", e)
            self._stop.wait(self._off_sec)

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            # A live backend write can still be in progress. Do not release its
            # connection/lock (or enter virtual mode) until that write has ended.
            self._thread.join()
        try:
            self._backend.set(self._relay_num, False)
        except Exception:
            pass
        logger.info("Watchdog stopped.")
