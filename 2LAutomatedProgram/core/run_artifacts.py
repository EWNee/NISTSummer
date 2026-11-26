"""Saves what a test run produced: its chart, and the parameters behind it.

WHY THE PARAMETERS AND THE PICTURE MUST TRAVEL TOGETHER. A fill-test trace is
uninterpretable on its own -- the same chart shape means completely different
things at Kp=0.04 versus Kp=0.4, on a 2s period versus a 0.5s one, against a
simulated plant versus real gas. Six weeks later "the good-looking one" is
worthless if the settings that produced it are gone. So every save writes a
PNG and a JSON side by side, with the same basename, and the JSON carries
everything needed to reproduce the run: scheme name, every controller
parameter, the timing config, the plant settings if simulated, and the result
summary.

WHERE. logs/fill_tests/ and logs/mixing_volume_runs/ -- under logs/ because
these are per-run output (and logs/ is already gitignored), one subdirectory
per test type so a session's worth of runs sits together in time order.
Filenames are <UTC timestamp>_<label>, which sorts chronologically and stays
unique without a counter.

DELIBERATELY NOT the append-only CSV's job. logs/mixing_volume_tests.csv is the
cross-session TABLE of measurements -- rows from different days compared
against each other. This is the opposite: the full detail of ONE run, including
a picture, that nothing else keeps. Both exist; neither replaces the other.
"""

from __future__ import annotations

import datetime
import json
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent
_LOGS = _ROOT / "logs"

FILL_TEST_DIR = _LOGS / "fill_tests"
MIXING_VOLUME_DIR = _LOGS / "mixing_volume_runs"


def _slug(text, limit=40):
    """A filename-safe label. Windows filenames cannot hold : * ? " < > | and
    a scheme/valve name is operator-facing text, so it is not assumed clean."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(text or "")).strip("-")
    return (cleaned[:limit] or "run")


def run_basename(label) -> str:
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{stamp}_{_slug(label)}"


def save_run(directory, label, params: dict, *, figure=None) -> dict:
    """Write <basename>.json (always) and <basename>.png (if a figure is given).

    Returns {"json": Path, "png": Path|None}. NEVER raises: a test that
    physically happened must not be reported as failed because a disk write
    did not. Failures are logged and reported through the returned dict's
    "error" key instead.
    """
    directory = Path(directory)
    out = {"json": None, "png": None, "error": None}
    try:
        directory.mkdir(parents=True, exist_ok=True)
        base = directory / run_basename(label)
        if figure is not None:
            png = base.with_suffix(".png")
            # bbox_inches="tight" so the saved image isn't mostly whitespace at
            # whatever size the panel happened to be.
            figure.savefig(png, dpi=150, bbox_inches="tight")
            out["png"] = png
        payload = dict(params)
        payload["saved_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        if out["png"] is not None:
            payload["chart_file"] = out["png"].name
        json_path = base.with_suffix(".json")
        json_path.write_text(json.dumps(payload, indent=2, default=str),
                             encoding="utf-8")
        out["json"] = json_path
    except Exception as e:                      # disk full, permissions, ...
        logger.exception("Could not save run artifacts to %s", directory)
        out["error"] = str(e)
    return out


def save_fill_test_run(params: dict, *, figure=None, label=None) -> dict:
    directory = FILL_TEST_DIR / "virtual" if params.get("simulate") else FILL_TEST_DIR
    return save_run(directory, label or params.get("scheme") or "fill-test",
                    params, figure=figure)


def save_mixing_volume_run(params: dict, *, figure=None, label=None) -> dict:
    directory = MIXING_VOLUME_DIR / "virtual" if params.get("simulate") else MIXING_VOLUME_DIR
    return save_run(directory,
                    label or params.get("supply_valve") or "mixing-volume",
                    params, figure=figure)
