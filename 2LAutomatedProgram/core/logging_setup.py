"""Per-session logging: a timestamped run log file plus console output.

Mirrors the timestamp style control_gui.py uses, but writes to a rotating
per-run file under logs/ so each session is self-contained and pressure/leak
readings (logged via RunContext.log) are preserved for later analysis.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

_DEFAULT_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"


def setup_logging(log_dir=None, level=logging.INFO):
    log_dir = Path(log_dir) if log_dir else _DEFAULT_LOG_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = log_dir / f"run_{timestamp}.log"

    root = logging.getLogger()
    root.setLevel(level)
    # Avoid duplicate handlers if setup is called more than once.
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    if not any(isinstance(h, logging.FileHandler) and
               getattr(h, "_run_log", False) for h in root.handlers):
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        fh._run_log = True
        root.addHandler(fh)
    if not any(isinstance(h, logging.StreamHandler) and
               not isinstance(h, logging.FileHandler) for h in root.handlers):
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)

    return log_file
