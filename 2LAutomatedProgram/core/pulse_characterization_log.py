"""Append-only CSV log for the pulse characterization test: one row per pulse
fired (every trial of every duration in a sweep), across every run, forever --
same shape and same reasons as core/mixing_volume.py's CSV log, which this
mirrors column-for-column in spirit.

WHY APPEND-ONLY ACROSS SESSIONS, NOT ONE FILE PER RUN. A single pulse's
delta-P is noisy; the question this test exists to answer ("does delivered
gas scale with commanded open time, or does it floor out below some real
minimum meaningful actuation?") is answered by looking across MANY runs on
the same valve over time, not by re-opening one run's file. Keeping every
trial in one growing table is what makes that comparison a filter/groupby
instead of a multi-file merge.

THE HEADER OF AN EXISTING FILE WINS, same rule and same reasoning as
core.mixing_volume.append_rows: a bench may already hold a file written
before the column set last changed, and a CSV cannot carry two headers.
"""

from __future__ import annotations

import csv
import datetime
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent

# Append-only across sessions -- see the module docstring.
_DEFAULT_CSV_PATH = _ROOT / "logs" / "pulse_characterization_tests.csv"

CSV_COLUMNS = (
    "timestamp",
    "run_label",
    "supply_valve",
    "flow_valve",
    "trial_index",           # 0-based, across the whole sweep (all durations x repeats)
    "repeat_index",          # which pass through the duration list this pulse belongs to
    "open_sec",
    "settle_sec",
    "pressure_before_torr",
    "pressure_after_torr",
    "delta_torr",
)


def csv_path() -> Path:
    return _DEFAULT_CSV_PATH


def utc_timestamp() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def existing_header(path=None):
    """The column names an existing log was written with, or None if there
    isn't one yet. Unreadable/empty files read as None (start fresh) rather
    than raising."""
    path = Path(path) if path else _DEFAULT_CSV_PATH
    if not path.exists() or path.stat().st_size == 0:
        return None
    try:
        with open(path, newline="", encoding="utf-8") as f:
            header = next(csv.reader(f), None)
    except OSError:
        return None
    return header or None


def append_rows(rows, path=None) -> Path:
    """Append pulse rows, writing the header only when creating the file, so
    runs from different sessions accumulate in one table. See the module
    docstring for why an existing file's header wins over CSV_COLUMNS."""
    path = Path(path) if path else _DEFAULT_CSV_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    header = existing_header(path)
    fieldnames = list(header) if header else list(CSV_COLUMNS)
    if header:
        dropped = [c for c in CSV_COLUMNS if c not in header]
        if dropped:
            logger.warning(
                "%s was written with an older column set; %s will not be "
                "recorded in it. Rename or remove the file to start logging "
                "them.", path.name, ", ".join(dropped))
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        if not header:
            writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if row.get(k) is None else row.get(k))
                             for k in fieldnames})
    return path


def read_rows(path=None):
    """Every row ever logged, as dicts of strings (empty string = no value)."""
    path = Path(path) if path else _DEFAULT_CSV_PATH
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))
