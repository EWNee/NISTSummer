"""Dynamic pressure transducer (DPT) placeholder.

We can't pull data from the DPT yet. This SC-shaped stub lets the GUI list DPT
as a (greyed-out) sensor and lets procedure code reference hw["DPT"] without
crashing:

  - read()          -> logs once, returns None. Callers that merely DISPLAY the
                       DPT degrade gracefully (blank reading).
  - read_or_raise() -> raises. Callers that STRUCTURALLY need a DPT value
                       (future DAQ-trigger logic) fail loudly instead of
                       silently using a fake value.

When the DPT comes online, replace read()/read_or_raise() bodies here only.
"""

from __future__ import annotations

import logging

from hardware.components import SC

logger = logging.getLogger(__name__)


class DptSensor(SC):
    def __init__(self, label="DPT", ctx=None, **kwargs):
        super().__init__(label, reader=self._read_impl, kind="placeholder_sensor", **kwargs)
        self._ctx = ctx
        self._warned = False

    def bind_context(self, ctx):
        self._ctx = ctx

    def _read_impl(self):
        if not self._warned:
            msg = "DPT hardware not yet available -- returning no reading."
            if self._ctx is not None:
                self._ctx.log(msg)
            else:
                logger.info(msg)
            self._warned = True
        return None

    def read_or_raise(self) -> float:
        raise NotImplementedError("DPT hardware not yet available.")
