"""The mixing line's dead volume, expressed relative to the chamber -- the
arithmetic, the append-only CSV log, and the one persisted number a future fill
scheme is meant to read.

WHY THIS NUMBER EXISTS AT ALL. The mixing line is plumbing that is NOT part of
the chamber while gas is being dosed in: during Appendix G the gas goes into
the chamber with MPIV shut, so the chamber alone holds it and SPT reads the
chamber alone. The moment Appendix E (Run Mixing Line) opens GIV/MPIV and turns
MP on, that gas expands into the mixing line's tubing, pump head and fittings.
Nothing leaked and nothing was consumed -- the same moles now occupy a larger
volume, so the pressure falls. Every recipe that fills to a partial pressure
and THEN mixes therefore ends up below the pressure it was filled to, by a
factor that is a property of the rig's plumbing, not of the gas.

Isothermal Boyle's law, with the line starting at vacuum:

    P_before * V_chamber = P_after * (V_chamber + V_line)
    =>  V_line / V_chamber = P_before / P_after - 1

so the measured pressure ratio P_before/P_after IS the multiplier a filler
needs: to land on `P_want` after mixing, fill to `P_want * P_before/P_after`.
That is exactly what `overfill_target_torr()` returns.

WHY IT IS PERSISTED RATHER THAN PRINTED. The measurement is a calibration of
the hardware, not a per-run observation: it changes only when the plumbing
changes. The intended consumer is a future fill scheme that deliberately
OVERFILLS in anticipation of the mixing drop, and that consumer runs in a
different session from the one that measured it. So the result is written to a
small JSON file and read back through the accessors below.

THE SEAM, AND WHAT IS DELIBERATELY NOT WIRED YET. Nothing in this codebase
currently calls `overfill_target_factor()` or `overfill_target_torr()` -- by
design. Wiring an automatic overfill into dosing changes what every recipe
actually puts in the chamber, which is an operator decision that should be made
deliberately and separately from measuring the number. When that decision is
made, the fill path calls:

    from core import mixing_volume
    target = mixing_volume.overfill_target_torr(desired_after_mixing_torr)

and gets the desired pressure back unchanged (factor 1.0) whenever no
measurement has been taken yet, so adding the call can never make an
unmeasured rig behave worse than it does today. `load_factor()` returns the
full record (ratio, when, how many cycles, at what target) for anything that
wants to decide for itself whether the calibration is fresh enough to trust.

THE CSV IS APPEND-ONLY AND SHARED ACROSS SESSIONS. logs/ otherwise holds
per-session run logs; this one file deliberately accumulates instead, because
the question the operator is actually asking -- "is this number repeatable, and
does it drift?" -- can only be answered by rows from different days sitting
next to each other.
"""

from __future__ import annotations

import csv
import datetime
import json
import logging
from dataclasses import dataclass, asdict
from pathlib import Path

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent

# Append-only across sessions -- see the module docstring.
_DEFAULT_CSV_PATH = _ROOT / "logs" / "mixing_volume_tests.csv"

# The single persisted "current best known" record. Deliberately NOT under
# config/: config/ holds hand-edited rig configuration, and this file is
# written by a measurement, never typed by a human.
_DEFAULT_STORE_PATH = _ROOT / "data" / "mixing_volume.json"

CSV_COLUMNS = (
    "timestamp",
    "session",
    "cycle",
    "cycle_at_target",
    "cycles_total",
    "target_torr",
    "mix_duration_sec",
    "fill_scheme",
    "start_vacuum_torr",
    "p_before_torr",
    "p_after_torr",
    "delta_torr",
    "pressure_ratio",
    "volume_ratio",
)

# A column this file used to carry. Every cycle now re-evacuates the line
# (see core/mixing_volume_runner.py), so `line_evacuated` was true on every row
# it could ever be written to -- a column that cannot vary is not data. It is
# named here, not just deleted, because the CSV is append-only across sessions
# and a bench may already hold a file with it: see append_rows().
_RETIRED_COLUMNS = ("line_evacuated",)


def csv_path() -> Path:
    return _DEFAULT_CSV_PATH


def store_path() -> Path:
    return _DEFAULT_STORE_PATH


# ---------------------------------------------------------------------------
# the arithmetic
# ---------------------------------------------------------------------------
def volume_ratio(p_before, p_after):
    """V_line / V_chamber from one before/after pair, or None if the pair
    can't support the calculation.

    None (rather than a number or an exception) for a missing reading, a
    non-positive pressure, or a pressure that ROSE across mixing: all three
    mean the run measured something other than gas expanding into an evacuated
    dead volume (dead gauge, vented chamber, a leak inward), and a garbage
    ratio quietly averaged into the persisted factor is exactly the failure
    this whole module exists to make impossible."""
    if p_before is None or p_after is None:
        return None
    if p_before <= 0 or p_after <= 0:
        return None
    if p_after > p_before:
        return None
    return p_before / p_after - 1.0


def pressure_ratio(p_before, p_after):
    """P_before / P_after -- the overfill multiplier itself. Same guards as
    volume_ratio(); this is just 1 + that."""
    ratio = volume_ratio(p_before, p_after)
    return None if ratio is None else ratio + 1.0


def predicted_pressure_after_mixing(p_before, v_ratio):
    """What a fill to `p_before` will read once the line is opened, given a
    known V_line/V_chamber. The inverse of overfill_target_torr()."""
    return p_before / (1.0 + v_ratio)


# ---------------------------------------------------------------------------
# the persisted factor
# ---------------------------------------------------------------------------
@dataclass
class MixingVolumeFactor:
    """The current best-known calibration. `volume_ratio` is V_line/V_chamber;
    everything else is provenance, so a consumer can judge whether to trust it
    (measured at what target, over how many cycles, how long ago).

    `volume_ratio` is the MEAN over the cycles of the run that produced it.
    Every cycle re-evacuates the line, so every cycle is an independent
    measurement of the same physical quantity and averaging them is the whole
    point of running more than one. The spread fields (`min_volume_ratio`,
    `max_volume_ratio`, `stdev_volume_ratio`) are what say whether that mean
    means anything: cycles that agree to the third decimal are a calibration,
    cycles scattered by 20% are a leak or a fill that isn't reaching target,
    and the mean alone cannot tell those apart."""
    volume_ratio: float
    pressure_ratio: float
    measured_at: str = ""
    cycles_used: int = 0
    cycles_total: int = 0
    target_torr: float = None
    mix_duration_sec: float = None
    start_vacuum_torr: float = None
    fill_scheme: str = ""
    min_volume_ratio: float = None
    max_volume_ratio: float = None
    stdev_volume_ratio: float = None      # None for a single-cycle run
    note: str = ""

    def overfill_target_torr(self, desired_after_mixing_torr: float) -> float:
        return desired_after_mixing_torr * self.pressure_ratio

    def spread_text(self) -> str:
        """One line describing how well the cycles agreed, for a GUI label, a
        lab note or a log. Says so plainly when there was only one cycle --
        a single measurement has no spread, which is itself worth knowing."""
        if self.cycles_used <= 1:
            return "single cycle -- no spread to report"
        parts = []
        if self.min_volume_ratio is not None and self.max_volume_ratio is not None:
            parts.append(f"range {self.min_volume_ratio:.4f}..{self.max_volume_ratio:.4f}")
        if self.stdev_volume_ratio is not None:
            parts.append(f"sd {self.stdev_volume_ratio:.4f}")
        return f"{self.cycles_used} cycles, " + (", ".join(parts) or "no spread recorded")


def save_factor(factor: MixingVolumeFactor, path=None) -> Path:
    path = Path(path) if path else _DEFAULT_STORE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(factor)
    payload["_note"] = (
        "Written by the Mixing Volume tab (core/mixing_volume_runner.py). "
        "volume_ratio is V_line/V_chamber; pressure_ratio is the factor to "
        "multiply a desired post-mixing pressure by when filling. Read it "
        "through core.mixing_volume.load_factor() / overfill_target_torr(), "
        "not by parsing this file."
    )
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def load_factor(path=None):
    """The stored record, or None if there isn't a usable one.

    Every failure mode -- missing file, unparseable JSON, missing/garbage
    ratio -- returns None rather than raising. A consumer asking "how much
    should I overfill?" must never be the reason the program stops."""
    path = Path(path) if path else _DEFAULT_STORE_PATH
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("Could not parse %s (%s); treating as unmeasured.", path, e)
        return None
    if not isinstance(raw, dict):
        return None
    fields = {f: raw.get(f) for f in MixingVolumeFactor.__dataclass_fields__}
    try:
        v = float(fields.get("volume_ratio"))
    except (TypeError, ValueError):
        logger.warning("%s has no usable volume_ratio; treating as unmeasured.", path)
        return None
    if v < 0:
        return None
    try:
        p = float(fields.get("pressure_ratio"))
    except (TypeError, ValueError):
        p = v + 1.0
    fields["volume_ratio"] = v
    fields["pressure_ratio"] = p
    fields["cycles_used"] = int(fields.get("cycles_used") or 0)
    fields["cycles_total"] = int(fields.get("cycles_total") or 0)
    fields["measured_at"] = fields.get("measured_at") or ""
    fields["fill_scheme"] = fields.get("fill_scheme") or ""
    fields["note"] = fields.get("note") or ""
    return MixingVolumeFactor(**fields)


# -- the accessors a future fill scheme calls -------------------------------
def mixing_dead_volume_ratio(default: float = 0.0, path=None) -> float:
    """V_line/V_chamber, or `default` (0.0 = "no dead volume known") if the
    rig has never been measured."""
    factor = load_factor(path)
    return default if factor is None else factor.volume_ratio


def overfill_target_factor(path=None) -> float:
    """The number to MULTIPLY a fill target by so the pressure lands on the
    intended value AFTER the mixing line is opened. Exactly 1.0 -- i.e. no
    overfill, today's behaviour -- when nothing has been measured yet."""
    factor = load_factor(path)
    return 1.0 if factor is None else factor.pressure_ratio


def overfill_target_torr(desired_after_mixing_torr: float, path=None) -> float:
    """THE seam. Give it the pressure you want the chamber to read after
    mixing; it returns the pressure to actually fill to. Unmeasured rig ->
    returns the input unchanged."""
    return desired_after_mixing_torr * overfill_target_factor(path)


# ---------------------------------------------------------------------------
# the append-only CSV
# ---------------------------------------------------------------------------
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
    """Append cycle rows, writing the header only when creating the file, so
    runs from different sessions accumulate in one table.

    THE HEADER OF AN EXISTING FILE WINS. This log is append-only across
    sessions, so a bench can hold a file written before the column set last
    changed -- and a CSV cannot carry two headers. Writing today's columns
    under yesterday's header would silently shift every value one column left
    from the point of the change, which is worse than either crashing or losing
    a column: the old rows would still parse, just wrongly. So an existing file
    keeps being written in its own shape (fields it doesn't have are dropped,
    fields it has that we no longer produce are left blank), and only a new
    file gets CSV_COLUMNS. A column we no longer produce at all is expected and
    silent (see _RETIRED_COLUMNS); a column we DO produce that the old file
    can't hold is logged, since that value is being dropped -- delete or rename
    the file to start logging it."""
    path = Path(path) if path else _DEFAULT_CSV_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    header = existing_header(path)
    fieldnames = list(header) if header else list(CSV_COLUMNS)
    if header:
        dropped = [c for c in CSV_COLUMNS
                   if c not in header and c not in _RETIRED_COLUMNS]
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
    """Every row ever logged, as dicts of strings (empty string = no value).
    Used by the tab to show history and by the manual test to round-trip."""
    path = Path(path) if path else _DEFAULT_CSV_PATH
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def utc_timestamp() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")
