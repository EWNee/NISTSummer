"""The ONE fill-control scheme every real fill uses, and its saved parameters.

CONTEXT. core/fill_control.py's schemes could only ever be exercised from the
Fill Testing tab, which builds a throwaway controller out of spinboxes for one
test run and then drops it on the floor. Nothing about that choice survived the
run, let alone an app restart, so the metering step every actual procedure goes
through (core.sensing.dose_to_pressure, called by Appendix F and G) had no way
to use any of it and stayed the naive open/poll/close fill its own docstring
warned would overshoot.

This module is the missing link. The operator tunes a scheme on the Fill
Testing tab, presses "Use this scheme for all fills", and THAT scheme -- its
name plus every one of its parameter values, plus the runner-level timing the
scheme was tuned against -- is written to config/fill_scheme.yaml, which
dose_to_pressure reads on every dose. Selecting a scheme is therefore an
operator action with a file behind it, not a code edit.

WHY A SEPARATE FILE, not a section in config/timings.yaml. timings.yaml holds
the PROCEDURE's tunable numbers, namespaced by appendix module name, hand-edited
and edited by the Timing Config dialog. This is a different kind of fact: a
bench-level choice of control STRATEGY, written by one button, whose very keys
depend on which scheme is selected (each FillController declares its own PARAMS).
Mixing a shape like that into timings.yaml would break the "one section per
appendix, every key known ahead of time" property the timing dialog and
core/timings_file.py both rely on. Instead this follows core/sensor_prefs.py
exactly -- a tiny, self-describing, GUI-written YAML file next to the others,
with the same load / save / clear shape and the same never-raise-on-load rule.

NOTHING HERE MAY RAISE ON LOAD. This is read in the middle of a running
procedure with gas in the manifold. A missing file, a corrupt file, a scheme
name that no longer exists, a parameter that was since renamed, a value that
now falls outside its ControllerParam range -- every one of those resolves to a
WELL-DEFINED result plus a loud log line, never an exception:

  * unreadable/absent/unparseable file, or an unknown scheme name -> the whole
    selection falls back to FALLBACK_SCHEME with its own defaults. That is
    deliberately bang-bang: the exact behaviour dose_to_pressure had before any
    of this existed, so the fallback is a known quantity rather than a surprise,
    and it still runs through FillTestRunner (absolute pressure ceiling, valve
    closed on every exit path) rather than the old unguarded fill.
  * a single parameter out of range -> CLAMPED to that ControllerParam's own
    minimum/maximum, and noted. The rest of the operator's tuning is still
    theirs; discarding it wholesale over one stale number would be the ruder
    answer.
  * a parameter the scheme no longer declares -> dropped, and noted.
  * a parameter the scheme declares but the file omits -> that param's default.

Crashing a dose to complain about a config file would be strictly worse than
dosing with the baseline scheme and saying so loudly.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from core.fill_control import CONTROLLERS, build_controller

logger = logging.getLogger(__name__)

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "config" / "fill_scheme.yaml"

# The behaviour a dose falls back to when there is no usable saved selection.
# Bang-bang with its own defaults == what dose_to_pressure did before this
# existed, so "no scheme saved yet" changes nothing about how the rig behaves;
# it only starts saying so in the log.
FALLBACK_SCHEME = "bang_bang"

# Runner-level timing defaults, matching core.fill_test_runner.FillTestConfig's
# own defaults (and the Fill Testing tab's initial spinbox values) so a file
# that omits the timing block behaves exactly like a fresh Fill Test would.
FALLBACK_PERIOD_SEC = 2.0
FALLBACK_PWM_SWITCH_SEC = 0.1
FALLBACK_SETTLE_PERIODS = 3

# Bounds for the runner-level timings, mirrored from the Fill Testing tab's
# spinbox ranges (gui/fill_test_panel.py). The controller PARAMS carry their own
# bounds; these three do not belong to any controller, so they're bounded here.
_PERIOD_BOUNDS = (0.05, 300.0)
_PWM_SWITCH_BOUNDS = (0.02, 300.0)
_SETTLE_PERIODS_BOUNDS = (1, 100)


def default_path() -> Path:
    return _DEFAULT_PATH


@dataclass(frozen=True)
class ActiveFillScheme:
    """A resolved, ready-to-use selection: a known scheme name, a complete set
    of in-range parameter values for it, and the runner timing to drive it with.

    Always valid by construction -- `load()` is the only thing that produces one
    and it never returns an invalid selection, it returns the fallback instead.
    `notes` carries the human-readable reasons anything was substituted, so the
    caller can log them at the point of use (where an operator watching a
    procedure will actually see them) rather than only into the log file."""

    scheme: str
    params: dict = field(default_factory=dict)
    period_sec: float = FALLBACK_PERIOD_SEC
    pwm_switch_sec: float = FALLBACK_PWM_SWITCH_SEC
    settle_periods: int = FALLBACK_SETTLE_PERIODS
    saved_at: str = None
    is_fallback: bool = False
    notes: tuple = ()

    def build(self):
        """Instantiate the FillController this selection names, with the saved
        values applied. Safe by construction (see the class docstring)."""
        return build_controller(self.scheme, **self.params)

    @property
    def output_mode(self) -> str:
        return getattr(CONTROLLERS[self.scheme], "output_mode", "duty")

    def headline(self) -> str:
        """One line naming what real fills will do, for a GUI label or a log."""
        when = f", saved {self.saved_at}" if self.saved_at else ""
        if self.is_fallback:
            return (f"{self.scheme} ({self.output_mode}) -- FALLBACK, no valid "
                    f"saved scheme")
        return f"{self.scheme} ({self.output_mode}){when}"

    def params_text(self) -> str:
        """The saved knob values, in PARAMS order, as one readable line."""
        cls = CONTROLLERS[self.scheme]
        return ", ".join(f"{p.key}={self.params[p.key]:g}"
                         for p in cls.PARAMS if p.key in self.params)

    def timing_text(self) -> str:
        return (f"period={self.period_sec:g}s, pwm_switch={self.pwm_switch_sec:g}s, "
                f"settle_periods={self.settle_periods:d}")

    def describe(self) -> str:
        return f"{self.headline()} [{self.params_text()}] ({self.timing_text()})"


def fallback(notes=()) -> ActiveFillScheme:
    """The well-defined selection used whenever no valid one can be read."""
    cls = CONTROLLERS[FALLBACK_SCHEME]
    return ActiveFillScheme(
        scheme=FALLBACK_SCHEME,
        params={p.key: p.default for p in cls.PARAMS},
        is_fallback=True,
        notes=tuple(notes),
    )


# ---------------------------------------------------------------------------
def load(path=None, *, log_fn=None) -> ActiveFillScheme:
    """Read the operator's saved selection. NEVER raises -- see the module
    docstring. Anything unusable becomes `fallback()` with an explanatory note;
    anything merely stale (one out-of-range or unknown param) is repaired in
    place and noted.

    :param log_fn: optional callable(str) that also receives each note, so a
                   running procedure can surface the reason on the operator's
                   own screen rather than only in the log file."""
    path = Path(path) if path else _DEFAULT_PATH
    notes: list[str] = []

    def _note(message, *, loud=True):
        notes.append(message)
        if loud:
            logger.warning("%s", message)
        if log_fn:
            log_fn(f"[fill scheme] {message}")

    if not path.exists():
        _note(f"No active fill scheme saved ({path.name} does not exist) -- "
              f"falling back to '{FALLBACK_SCHEME}' defaults. Set one from the "
              f"Fill Testing tab's \"Use this scheme for all fills\" button.")
        return fallback(notes)

    try:
        raw = yaml.safe_load(path.read_text())
    except Exception as e:
        _note(f"Could not parse {path.name} ({e}) -- falling back to "
              f"'{FALLBACK_SCHEME}' defaults.")
        return fallback(notes)

    if not isinstance(raw, dict):
        _note(f"{path.name} is not a mapping -- falling back to "
              f"'{FALLBACK_SCHEME}' defaults.")
        return fallback(notes)

    scheme = raw.get("scheme")
    if scheme not in CONTROLLERS:
        _note(f"{path.name} names fill scheme {scheme!r}, which no longer "
              f"exists (known: {sorted(CONTROLLERS)}) -- falling back to "
              f"'{FALLBACK_SCHEME}' defaults.")
        return fallback(notes)

    raw_params = raw.get("params")
    if raw_params is None:
        if CONTROLLERS[scheme].PARAMS:
            _note(f"{path.name} saves no 'params' for '{scheme}' -- using its "
                  f"defaults for every knob.")
        raw_params = {}
    elif not isinstance(raw_params, dict):
        _note(f"{path.name}'s 'params' is not a mapping -- using {scheme}'s "
              f"defaults for every knob.")
        raw_params = {}

    params = _resolve_params(scheme, raw_params, _note, path.name)
    timing = raw.get("timing")
    if not isinstance(timing, dict):
        timing = {}
    period = _resolve_number(timing.get("period_sec"), _PERIOD_BOUNDS,
                             FALLBACK_PERIOD_SEC, "timing.period_sec", _note, path.name)
    pwm = _resolve_number(timing.get("pwm_switch_sec"), _PWM_SWITCH_BOUNDS,
                          FALLBACK_PWM_SWITCH_SEC, "timing.pwm_switch_sec", _note, path.name)
    settle = _resolve_number(timing.get("settle_periods"), _SETTLE_PERIODS_BOUNDS,
                             FALLBACK_SETTLE_PERIODS, "timing.settle_periods",
                             _note, path.name)

    return ActiveFillScheme(
        scheme=scheme,
        params=params,
        period_sec=float(period),
        pwm_switch_sec=float(pwm),
        settle_periods=int(round(settle)),
        saved_at=str(raw.get("saved_at")) if raw.get("saved_at") else None,
        is_fallback=False,
        notes=tuple(notes),
    )


def active_scheme() -> dict:
    """The current selection as a plain {"scheme", "params", "source"} dict.

    This is the REPORTING view of load(), for callers that only want to LABEL a
    run with what it filled using rather than drive anything: see
    core/mixing_volume_runner.py's resolve_active_fill_scheme(), which was
    written before this module existed and probes for exactly this shape so it
    could pick the selection up with no edit of its own. Never raises, for the
    same reason load() never does."""
    selection = load()
    return {
        "scheme": selection.scheme,
        "params": dict(selection.params),
        "source": (f"{default_path()} (fallback -- no valid selection)"
                   if selection.is_fallback else str(default_path())),
    }


def _resolve_params(scheme, raw_params, note, filename) -> dict:
    """Map the file's params onto what `scheme` actually declares today: every
    declared knob gets a usable float, unknown keys are dropped, out-of-range
    values are clamped to that ControllerParam's own bounds."""
    cls = CONTROLLERS[scheme]
    declared = {p.key: p for p in cls.PARAMS}
    for key in raw_params:
        if key not in declared:
            note(f"{filename}: '{scheme}' has no parameter {key!r} anymore -- ignoring it.")

    resolved = {}
    for key, spec in declared.items():
        if key not in raw_params:
            if raw_params:      # a wholly empty params block was already noted
                note(f"{filename}: no saved value for '{scheme}.{key}' -- "
                     f"using its default ({spec.default:g}).")
            resolved[key] = spec.default
            continue
        try:
            value = float(raw_params[key])
        except (TypeError, ValueError):
            note(f"{filename}: '{scheme}.{key}' = {raw_params[key]!r} is not a "
                 f"number -- using its default ({spec.default:g}).")
            resolved[key] = spec.default
            continue
        clamped = max(spec.minimum, min(spec.maximum, value))
        if clamped != value:
            note(f"{filename}: '{scheme}.{key}' = {value:g} is outside "
                 f"[{spec.minimum:g}, {spec.maximum:g}] -- clamped to {clamped:g}.")
        resolved[key] = clamped
    return resolved


def _resolve_number(value, bounds, default, label, note, filename):
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        note(f"{filename}: '{label}' = {value!r} is not a number -- using {default:g}.")
        return default
    lo, hi = bounds
    clamped = max(lo, min(hi, number))
    if clamped != number:
        note(f"{filename}: '{label}' = {number:g} is outside [{lo:g}, {hi:g}] "
             f"-- clamped to {clamped:g}.")
    return clamped


# ---------------------------------------------------------------------------
def save(scheme: str, params: dict, *, period_sec=FALLBACK_PERIOD_SEC,
         pwm_switch_sec=FALLBACK_PWM_SWITCH_SEC,
         settle_periods=FALLBACK_SETTLE_PERIODS, path=None, saved_at=None) -> Path:
    """Write the selection every real fill will use from now on.

    Unlike load(), this DOES raise on a bad scheme name or an undeclared
    parameter: the only caller is the Fill Testing tab, which builds its form
    from the very PARAMS being written, so anything wrong here is a programming
    error worth surfacing immediately -- not a config file that has aged out
    from under a running procedure."""
    if scheme not in CONTROLLERS:
        raise ValueError(f"Unknown fill scheme {scheme!r}. Known: {sorted(CONTROLLERS)}")
    declared = {p.key for p in CONTROLLERS[scheme].PARAMS}
    unknown = set(params) - declared
    if unknown:
        raise ValueError(f"{scheme!r} has no parameter(s) {sorted(unknown)}.")

    path = Path(path) if path else _DEFAULT_PATH
    payload = {
        "scheme": scheme,
        "saved_at": saved_at or datetime.now().isoformat(timespec="seconds"),
        "params": {p.key: float(params[p.key])
                   for p in CONTROLLERS[scheme].PARAMS if p.key in params},
        "timing": {
            "period_sec": float(period_sec),
            "pwm_switch_sec": float(pwm_switch_sec),
            "settle_periods": int(settle_periods),
        },
    }
    header = (
        "# ACTIVE FILL SCHEME -- the control scheme and parameter values that\n"
        "# EVERY real fill uses (core.sensing.dose_to_pressure, i.e. every\n"
        "# appendix that doses to a pressure: F Add Liquid Reactants, G Add Gas\n"
        "# Reactants, and anything else that calls it).\n"
        "#\n"
        "# Written by the Fill Testing tab's \"Use this scheme for all fills\"\n"
        "# button -- tune there, then save. Editing by hand works too; the\n"
        "# scheme name must be one of core/fill_control.py's CONTROLLERS and\n"
        "# each param must be one that scheme declares. Anything unknown,\n"
        "# missing or out of range is repaired or falls back to the bang-bang\n"
        "# baseline at load time, loudly -- it never stops a running procedure.\n"
        "#\n"
        "# timing: the runner-level knobs the scheme was tuned against.\n"
        "# period_sec/pwm_switch_sec apply to duty (PWM) schemes only; pulse\n"
        "# schemes time their own cycles from their own settle_sec/open time,\n"
        "# and reuse pwm_switch_sec purely as the mid-hold safety re-read\n"
        "# cadence. Dose tolerance and timeout are NOT here -- they stay\n"
        "# per-appendix in config/timings.yaml (dose_tolerance_torr,\n"
        "# dose_timeout_sec), because they are the procedure's requirement on\n"
        "# the dose, not a property of the control scheme.\n"
    )
    path.write_text(header + yaml.safe_dump(payload, sort_keys=False))
    logger.info("Active fill scheme saved to %s: %s", path, scheme)
    return path


def clear(path=None) -> None:
    """Remove the selection file (back to the FALLBACK_SCHEME behaviour)."""
    path = Path(path) if path else _DEFAULT_PATH
    if path.exists():
        path.unlink()
