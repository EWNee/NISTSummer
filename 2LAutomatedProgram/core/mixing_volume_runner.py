"""Runs the mixing-line dead-volume measurement: evacuate the line, fill the
chamber to a target, run the mixing line, watch the pressure fall, repeat.

WHAT IT MEASURES AND WHY THE ARITHMETIC WORKS. See core/mixing_volume.py for
the physics; the short version is that the gas dosed into the chamber expands
into the mixing line the moment Appendix E opens it, so P_before/P_after gives
V_line/V_chamber directly. The whole point of getting that number is that a
future fill scheme can OVERFILL by exactly that factor and land on the intended
pressure after mixing instead of below it -- so this runner's real product is
not the printout, it is the persisted factor (core.mixing_volume.save_factor)
and the CSV history behind it.

WHY THE EVACUATION STEP IS NOT OPTIONAL. Boyle's law in the form above assumes
the dead volume starts EMPTY. If the mixing line still holds gas at some
unknown pressure P_line, opening it gives

    P_after = (P_before * V_c + P_line * V_l) / (V_c + V_l)

and P_before/P_after - 1 is then not V_l/V_c but some smaller number that
depends on how much gas happened to be left in the line -- the fuller the line,
the smaller the apparent dead volume, all the way to zero for a line already at
chamber pressure. That failure is silent: it produces a perfectly plausible
small ratio with no outward sign anything is wrong. So EVERY CYCLE begins by
pulling the chamber and line down with the existing Appendix D sub-process, and
the vacuum it ACHIEVED is recorded and gated
(`start_vacuum_threshold_torr`) rather than assumed -- a pump that only got to
50 Torr must surface as a failed measurement, not as a quietly wrong ratio.

Per CYCLE, not per run, and not optional. An earlier version pumped down once
and then let later cycles re-fill a line that still held the previous cycle's
gas; that produced a shrinking sequence of ratios of which only the first was
a dead volume at all. Making that a setting would have meant offering an
option whose result is not the quantity this tab claims to measure, so it is
gone: the operator's procedure is Appendix D at the start of every trial, and
that is the only behaviour here. The cost is a full pumpdown per cycle; what it
buys is that all N cycles are independent measurements of the same quantity,
so N > 1 gives an average and, more importantly, a SPREAD -- the only thing
that can distinguish a calibration from a leak.

NOTHING HERE REIMPLEMENTS A VALVE SEQUENCE. The four phases are the existing
sub-processes, called as-is:

    evacuate_chamber_with_mixing_pump.run  (Appendix D)  -- pull the line down
    evacuate_manifold.run                  (Appendix H)  -- purge the supply side
                                                            (FIRST CYCLE ONLY)
    add_gas_reactants.run                  (Appendix G)  -- fill to target
    run_mixing_line.run                    (Appendix E)  -- mix, then settle

OPTIONAL PRESSURE SWEEP. A run can walk a list of fill targets instead of one,
doing `cycles` cycles at each, grouped in the order given. This is not "more
measurements" -- V_line/V_chamber is a ratio of volumes and MUST be identical
at every fill pressure, so a sweep tests the measurement itself. The per-
pressure means are reported separately before being averaged, because a ratio
that trends with pressure means the Boyle's-law model is missing something
real (adsorption, gauge non-linearity, a pressure-dependent leak) and the
pooled mean would hide precisely the finding worth having.

WHY THE MANIFOLD IS PURGED SEPARATELY, WHEN APPENDIX D ALREADY PUMPED. Appendix
D evacuates through HFGV -- the V3 high-flow leg -- and deliberately leaves GCV
CLOSED so the pumpdown isn't throttled by the metering valve. That is right for
getting the chamber down fast, but it means the one leg the dose actually
travels through is the one leg D does not empty. Whatever that leg held (the
previous cycle's gas, or another gas entirely from earlier work on the bench)
is still sitting there when Appendix G opens the supply valve and then GIV.
Appendix H opens GCV and HFGV together with GIV closed, so it empties both legs
without touching the chamber vacuum D just established -- which is exactly the
gap, and why the purge goes AFTER D rather than instead of it. It runs on the
FIRST CYCLE ONLY: Appendix G already ends with its own evacuate_manifold, so
every later cycle inherits a leg the previous fill emptied, and cycle 1 is the
only one facing whatever the previous session left behind.

Two things go wrong without it, and only one of them is obvious. The visible
one is composition: residual gas gets pushed into the chamber, so the "N2 fill"
is N2 plus a slug of whatever came before. The quieter one is that the slug
arrives as an uncontrolled step the moment GIV opens, BEFORE the dosing loop
has admitted anything -- gas the controller never commanded and cannot take
back. A big enough leg can carry the chamber past target on its own, which
reads as a fill scheme that overshot when the scheme never opened GCV at all.

The mix duration is applied by overriding `run_mixing_line.mix_duration_sec` in
this run's own copy of the timings (core.context.merge_timings), never by
re-typing Appendix E's valve moves. Appendix E already ends by waiting for the
pressure to stop moving and returning that settled reading, which is precisely
P_after -- an unsettled reading taken right after the pump stops would still be
relaxing thermally and would read low, inflating the apparent dead volume.

WHICH FILL PATH IS USED (the defensive seam, now joined). Step 2 must fill
using the OPERATOR'S selected fill scheme. That selection is owned elsewhere --
core/fill_scheme_prefs.py's persisted "active fill scheme", which is also what
core.sensing.dose_to_pressure drives. So: the fill always goes through Appendix
G, which calls dose_to_pressure -- meaning this tab picked up the operator's
choice the moment that work landed, with NO edit here, exactly as intended.
Separately, `resolve_active_fill_scheme()` probes for an accessor to that
selection purely so the run can NAME the scheme in the log, the CSV and the
persisted record; it now finds core.fill_scheme_prefs.active_scheme(), and
still reports a named fallback if it ever finds nothing. Neither the probe
failing nor the probe succeeding changes which code fills the chamber, which is
what made the seam safe to land before the other half of it existed.

THREADING / SAFETY, mirroring core/fill_test_runner.py because this is the same
kind of object (a long hardware sequence driven from a GUI tab on its own
thread): the hardware actuation lock is acquired NON-BLOCKING and the run
refuses rather than waits; a default-state pre-flight check runs first;
ABSOLUTE_PRESSURE_CEILING_TORR is checked against the RAW SPT reading (never a
derived or predicted value) at every reading this runner takes and before the
run starts, against the operator's target; sleeps are interruptible by an abort
Event; and on every NORMAL stop (complete, a ceiling breach, vacuum not
reached, a genuine error) a finally block closes every valve and pump this
sequence can touch INDEPENDENTLY, so one failed close cannot leave the others
open. An OPERATOR ABORT is the one exception to that finally block -- see
core/fill_test_runner.py's module docstring, ABORT MEANS STOP: cleanup is
deliberately skipped so the operator gets the hardware back instantly instead
of waiting out however many motor-ball valves this run has open.

The ceiling is checked at each phase boundary rather than by a background
poller: SPT is a real serial/DAQ gauge that the running sub-process is already
reading on its own schedule, and a second thread hammering the same gauge would
contend with those reads for no gain -- the sub-processes' own waits
(wait_until_above during dosing) are what actually bound how long an
overpressure can go unnoticed, and the target itself is refused up front if it
is anywhere near the ceiling.

No Qt anywhere in this module; `skip_waits=True` makes the whole sequence run
in milliseconds against a synthetic sensor (see
tests_manual/check_mixing_volume.py).
"""

from __future__ import annotations

import logging
import statistics
import threading
import uuid
from dataclasses import dataclass, field

from core import mixing_volume
from core.context import AbortedProcedure, RunContext, merge_timings
from core.fill_test_runner import (
    ABSOLUTE_PRESSURE_CEILING_TORR,
    FillTestCeilingBreach,
)
from core.safety import check_default_state
from procedures.appendix import (
    add_gas_reactants,
    evacuate_chamber_with_mixing_pump,
    evacuate_manifold,
    run_mixing_line,
)

logger = logging.getLogger(__name__)

# Every actuator any of the three composed sub-processes can touch. Closed
# independently on every exit path -- see _safe_close_all.
_TOUCHED_LABELS = ("GCV", "GIV", "SPTV", "HFGV", "MPIV", "MVV",
                   "MP31", "MP32", "VRV", "MP", "VP")

# How close to the absolute ceiling a target is allowed to be. A fill that
# aims at 445 Torr is asking the dosing loop to overshoot into the ceiling; the
# run is refused up front instead.
_TARGET_HEADROOM_TORR = 25.0


class MixingVolumeAborted(Exception):
    """Raised internally when the operator stops a running measurement."""


class MixingVolumeError(RuntimeError):
    """A condition the measurement cannot safely or meaningfully continue past
    (dirty default state, hardware held elsewhere, a sub-process failure).
    Hardware is always closed before this propagates."""


class MixingVolumeCeilingBreach(MixingVolumeError):
    """SPT read above ABSOLUTE_PRESSURE_CEILING_TORR. Distinct so a caller can
    latch on it specifically -- this is a hard fault, not a normal stop."""


class VacuumNotReached(MixingVolumeError):
    """The mixing line did not reach a low enough starting vacuum. Surfaced as
    its own stop reason because the ratio a run would produce from a
    partially-full line is silently wrong rather than obviously wrong -- see
    the module docstring."""


@dataclass
class MixingVolumeConfig:
    supply_valve: str                          # e.g. "V6" -- which gas to fill with
    target_pressure_torr: float
    mix_duration_sec: float = 120.0            # overrides run_mixing_line.mix_duration_sec
    cycles: int = 3                            # cycles AT EACH target pressure
    # Sanity gate on the vacuum ACHIEVED by the evacuation step. None means
    # "use timings global.vacuum_threshold_torr", the same number Appendix D
    # itself pumps down to. Set it lower to demand a better starting vacuum
    # than the general-purpose threshold.
    start_vacuum_threshold_torr: float = None
    # OPTIONAL PRESSURE SWEEP. None/empty means "just target_pressure_torr".
    # Given a list, the run walks it in order, doing `cycles` cycles at each --
    # grouped, not interleaved, so each pressure gets its own directly
    # comparable spread.
    #
    # WHY SWEEP AT ALL: V_line/V_chamber is a ratio of volumes, so it must come
    # out the SAME at every fill pressure. A sweep is therefore not more
    # measurements of the number, it is a test of whether the number is real --
    # a ratio that trends with pressure is evidence of something the Boyle's-law
    # model doesn't include (adsorption on the tubing walls, gauge
    # non-linearity, a leak whose rate depends on pressure), and averaging it
    # away would hide exactly the thing worth seeing.
    target_pressures_torr: list = None

    @property
    def targets(self) -> list:
        """Every fill target this run will visit, in order. One-element list
        for an ordinary single-pressure run, so the loop has one shape."""
        if self.target_pressures_torr:
            return list(self.target_pressures_torr)
        return [self.target_pressure_torr]

    @property
    def is_sweep(self) -> bool:
        return len(self.targets) > 1

    @property
    def total_cycles(self) -> int:
        return len(self.targets) * self.cycles


@dataclass
class MixingCycle:
    """One fill-then-mix observation."""
    index: int                     # 1-based, across the WHOLE run
    timestamp: str
    target_torr: float
    p_before_torr: float
    p_after_torr: float
    fill_scheme: str = ""
    start_vacuum_torr: float = None
    # 1-based within this cycle's own pressure group. For a single-pressure run
    # it tracks `index`; in a sweep it is what pairs a row with the `cycles`
    # setting, while `index` stays unique across the session.
    cycle_at_target: int = None

    @property
    def delta_torr(self):
        if self.p_before_torr is None or self.p_after_torr is None:
            return None
        return self.p_before_torr - self.p_after_torr

    @property
    def pressure_ratio(self):
        return mixing_volume.pressure_ratio(self.p_before_torr, self.p_after_torr)

    @property
    def volume_ratio(self):
        return mixing_volume.volume_ratio(self.p_before_torr, self.p_after_torr)

    @property
    def usable(self) -> bool:
        """May this cycle feed the persisted factor? Every cycle starts from
        its own verified pumpdown now, so the only remaining question is
        whether the before/after pair produced sane arithmetic (see
        core.mixing_volume.volume_ratio for what disqualifies a pair)."""
        return self.volume_ratio is not None

    def csv_row(self, *, session, cycles_total, mix_duration_sec):
        return {
            "timestamp": self.timestamp,
            "session": session,
            "cycle": self.index,
            "cycle_at_target": self.cycle_at_target,
            "cycles_total": cycles_total,
            "target_torr": _r(self.target_torr),
            "mix_duration_sec": _r(mix_duration_sec),
            "fill_scheme": self.fill_scheme,
            "start_vacuum_torr": _r(self.start_vacuum_torr),
            "p_before_torr": _r(self.p_before_torr),
            "p_after_torr": _r(self.p_after_torr),
            "delta_torr": _r(self.delta_torr),
            "pressure_ratio": _r(self.pressure_ratio, 6),
            "volume_ratio": _r(self.volume_ratio, 6),
        }


@dataclass
class MixingVolumeResult:
    cycles: list = field(default_factory=list)
    stopped_reason: str = "error"   # complete | aborted | error | ceiling_breach | vacuum_not_reached
    error_message: str = ""
    start_vacuum_torr: float = None
    fill_scheme: str = ""
    fill_scheme_source: str = ""
    session: str = ""
    csv_path: str = ""
    factor = None                   # MixingVolumeFactor persisted by this run, or None

    @property
    def ok(self) -> bool:
        return self.stopped_reason == "complete"

    @property
    def usable_cycles(self):
        return [c for c in self.cycles if c.usable]

    @property
    def volume_ratio(self):
        """Mean V_line/V_chamber over the cycles that produced a usable ratio.

        Every cycle re-evacuated the line, so every cycle is an independent
        measurement of the same quantity; the mean is the estimate and
        `factor.spread_text()` is how much to trust it."""
        usable = self.usable_cycles
        if not usable:
            return None
        return sum(c.volume_ratio for c in usable) / len(usable)

    @property
    def pressure_ratio(self):
        v = self.volume_ratio
        return None if v is None else v + 1.0

    def ratios_by_target(self) -> dict:
        """{fill target -> [usable V_line/V_chamber at that target]}.

        The shape a sweep is actually read in: the question a sweep asks is
        whether the ratio is the same at every pressure, which needs the cycles
        grouped by target rather than pooled."""
        grouped = {}
        for c in self.usable_cycles:
            grouped.setdefault(c.target_torr, []).append(c.volume_ratio)
        return grouped


@dataclass
class FillSchemeInfo:
    """What the run believes it filled with, for the log/CSV/record only."""
    name: str
    params: dict = field(default_factory=dict)
    source: str = ""      # where the name came from, or why it fell back


# The fallback identity, used if no active-scheme accessor is found at all.
# core.fill_scheme_prefs.active_scheme() now satisfies the probe below, so this
# should only be reached if that module is renamed or removed.
_FALLBACK_SCHEME = FillSchemeInfo(
    name="dose_to_pressure",
    source="no active fill scheme found -- Appendix G's core.sensing."
           "dose_to_pressure used as-is")

# Where an "active fill scheme" selection might live, and the zero-argument
# accessors that might expose it. Probed in order; the first one that returns
# something interpretable wins -- today that is
# core.fill_scheme_prefs.active_scheme(). Kept as a list of GUESSES rather than
# collapsed to one hard import now that one of them resolves: this is reporting,
# and a rename here must still cost nothing but a mislabelled row.
_ACTIVE_SCHEME_PROBES = (
    # The real one: core/fill_scheme_prefs.py, backed by config/fill_scheme.yaml
    # and written by the Fill Testing tab. active_scheme() is that module's
    # REPORTING view and is tried first; load() is the same selection as a
    # richer object and works too, but it re-logs its resolution notes on every
    # call, which is noise when all this wants is a label.
    ("core.fill_scheme_prefs", ("active_scheme", "get_active_scheme", "load")),
    ("core.fill_control", ("get_active_scheme", "active_scheme",
                           "load_active_scheme", "build_active_controller")),
    ("core.fill_scheme", ("load", "get_active_scheme", "active_scheme")),
    ("core.active_fill_scheme", ("load", "get", "get_active_scheme")),
    ("core.fill_prefs", ("load", "get_active_scheme", "active_scheme")),
)


def resolve_active_fill_scheme() -> FillSchemeInfo:
    """Best-effort NAME (and params) of the operator's selected fill scheme.

    Returns _FALLBACK_SCHEME when nothing is found, and never raises: this is
    reporting, not control flow. The chamber is filled by Appendix G either
    way, so a wrong or missing answer here mislabels a row -- it cannot
    misfill the chamber."""
    import importlib

    for module_name, attrs in _ACTIVE_SCHEME_PROBES:
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        for attr in attrs:
            fn = getattr(module, attr, None)
            if fn is None:
                continue
            try:
                value = fn() if callable(fn) else fn
            except Exception as e:
                logger.debug("%s.%s() raised (%s); continuing to probe.",
                             module_name, attr, e)
                continue
            info = _interpret_scheme(value, f"{module_name}.{attr}")
            if info is not None:
                return info
    return _FALLBACK_SCHEME


def _interpret_scheme(value, source):
    """Turn whatever the accessor returned into a name + params, or None if it
    isn't recognisable. Handles the shapes the other half of this seam could
    plausibly use: a bare name, a (name, params) pair, a dict, or a built
    controller object."""
    if value is None:
        return None
    if isinstance(value, str):
        return FillSchemeInfo(name=value, source=source)
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str):
        params = value[1] if isinstance(value[1], dict) else {}
        return FillSchemeInfo(name=value[0], params=dict(params), source=source)
    if isinstance(value, dict):
        name = value.get("name") or value.get("scheme") or value.get("controller")
        if not isinstance(name, str):
            return None
        params = value.get("params") or value.get("kwargs") or {}
        if not isinstance(params, dict):
            params = {}
        detail = value.get("source")
        return FillSchemeInfo(
            name=name, params=dict(params),
            source=f"{source}: {detail}" if isinstance(detail, str) and detail
                   else source)
    # An object: core.fill_scheme_prefs.ActiveFillScheme (.scheme/.params, and
    # a .headline() saying whether it is a real selection or that module's own
    # fallback), or any controller-ish thing carrying a .name.
    name = getattr(value, "scheme", None) or getattr(value, "name", None)
    if not isinstance(name, str):
        return None
    params = getattr(value, "params", None)
    headline = getattr(value, "headline", None)
    detail = ""
    try:
        detail = headline() if callable(headline) else ""
    except Exception:
        detail = ""
    if getattr(value, "is_fallback", False):
        detail = (detail or name) + " -- that module's own fallback, i.e. no "
        detail += "scheme has been saved from the Fill Testing tab yet"
    return FillSchemeInfo(
        name=name, params=dict(params) if isinstance(params, dict) else {},
        source=f"{source}: {detail}" if detail else source)


class MixingVolumeRunner:
    def __init__(self, hw, config: MixingVolumeConfig, *, timings=None,
                 simulate=False, skip_waits=False, log_fn=None, narrate_fn=None,
                 cycle_fn=None, csv_path=None, store_path=None, persist=True):
        """
        :param hw: the shared Hardware registry (same instance the engine uses)
        :param timings: parsed timings.yaml. The sub-processes need their own
                        sections; a run's copy has run_mixing_line.
                        mix_duration_sec overridden to the operator's value.
        :param cycle_fn: callable(MixingCycle) -- fired as each cycle completes,
                        on the runner's own thread (the GUI wraps it to marshal
                        onto the Qt thread).
        :param persist: write the derived factor to the store. False for tests
                        and for anyone who wants the numbers without adopting
                        them as the rig's calibration.
        """
        self.hw = hw
        self.config = config
        self.simulate = simulate
        self.skip_waits = skip_waits
        self._log = log_fn or (lambda m: None)
        self._narrate = narrate_fn or (lambda m: None)
        self._cycle_fn = cycle_fn or (lambda c: None)
        self._csv_path = csv_path
        self._store_path = store_path
        self._persist = persist
        self._abort = threading.Event()
        self.session = uuid.uuid4().hex[:8]

        base = dict(timings or {})
        self._timings = merge_timings(
            base, {"run_mixing_line.mix_duration_sec": config.mix_duration_sec})
        self.ctx = RunContext(
            self._timings, simulate=simulate, skip_waits=skip_waits,
            log_fn=self._log, narrate_fn=self._narrate, error_fn=self._log)

    def request_abort(self):
        """Stop as soon as the current wait or sub-process step notices. Both
        this runner's own sleeps and the sub-processes' ctx.sleep()/
        check_abort() have to be interrupted, hence both flags."""
        self._abort.set()
        self.ctx.request_abort()

    # -- the run -------------------------------------------------------------
    def run(self) -> MixingVolumeResult:
        cfg = self.config
        hw = self.hw
        result = MixingVolumeResult(session=self.session)
        have_lock = False
        started = False

        try:
            # Refuse rather than wait -- see core/fill_test_runner.py.
            have_lock = hw.actuation_lock.acquire(blocking=False)
            if not have_lock:
                raise MixingVolumeError(
                    "Hardware is in use elsewhere (automation or a fill test is "
                    "running). Wait for it to finish, or abort it, before "
                    "starting a mixing-volume measurement.")

            self._preflight()
            scheme = resolve_active_fill_scheme()
            result.fill_scheme = scheme.name
            result.fill_scheme_source = scheme.source
            if cfg.is_sweep:
                self._narrate(
                    "Mixing-volume test: sweeping "
                    + ", ".join(f"{t:g}" for t in cfg.targets) +
                    f" Torr via {cfg.supply_valve}, {cfg.cycles} cycle(s) at "
                    f"each ({cfg.total_cycles} total), mixing "
                    f"{cfg.mix_duration_sec:g}s each. V_line/V_chamber should "
                    "come out the SAME at every pressure -- a trend with "
                    "pressure is a finding, not noise.")
            else:
                self._narrate(
                    f"Mixing-volume test: {cfg.cycles} cycle(s) filling "
                    f"{cfg.supply_valve} to {cfg.target_pressure_torr:g} Torr, "
                    f"mixing {cfg.mix_duration_sec:g}s each.")
            self._log(f"Fill path: {scheme.name} ({scheme.source}).")

            started = True
            index = 0
            for target in cfg.targets:
                if cfg.is_sweep:
                    self._narrate(f"Sweep point: {target:g} Torr "
                                  f"({cfg.cycles} cycle(s)).")
                for at_target in range(1, cfg.cycles + 1):
                    index += 1
                    self._check_abort()
                    # Appendix D at the top of EVERY cycle -- this is what makes
                    # each cycle an independent measurement rather than a reading
                    # of however much gas the last one left in the line.
                    vacuum = self._evacuate_line()
                    if index == 1:
                        result.start_vacuum_torr = vacuum
                    cycle = self._one_cycle(index, at_target, target, scheme,
                                            vacuum, first_of_run=(index == 1))
                    result.cycles.append(cycle)
                    self._cycle_fn(cycle)

            result.stopped_reason = "complete"

        except MixingVolumeAborted:
            result.stopped_reason = "aborted"
        except AbortedProcedure:
            result.stopped_reason = "aborted"
        except (MixingVolumeCeilingBreach, FillTestCeilingBreach) as e:
            # FillTestCeilingBreach comes from the dosing loop itself: since
            # core.sensing.dose_to_pressure became a FillTestRunner, the fill
            # step enforces the SAME absolute ceiling from the inside, at its
            # own sub-second cadence, and raises through Appendix G. It is the
            # identical fault by a different route, so it gets the identical
            # stop reason rather than being flattened into a generic error.
            result.stopped_reason = "ceiling_breach"
            result.error_message = str(e)
            self._log(f"MIXING VOLUME HARD FAULT: {e}")
        except VacuumNotReached as e:
            result.stopped_reason = "vacuum_not_reached"
            result.error_message = str(e)
            self._log(f"Mixing volume test stopped: {e}")
        except MixingVolumeError as e:
            result.stopped_reason = "error"
            result.error_message = str(e)
            self._log(f"Mixing volume test stopped: {e}")
        except Exception as e:                     # a sub-process blew up
            result.stopped_reason = "error"
            result.error_message = f"{type(e).__name__}: {e}"
            logger.exception("Mixing volume test failed.")
            self._log(f"Mixing volume test failed: {result.error_message}")
        finally:
            # An operator abort does NOT clean up -- see core.fill_test_
            # runner's module docstring, ABORT MEANS STOP: closing this
            # sequence's motor-ball valves costs real travel time, and the
            # whole point of Abort is getting the hardware back instantly,
            # not after automation tidies up first. Every OTHER stop reason
            # (ceiling breach, vacuum not reached, error, normal completion)
            # still closes up as before.
            if started and result.stopped_reason != "aborted":
                self._safe_close_all()
            if have_lock:
                hw.actuation_lock.release()

        self._record(result)
        return result

    # -- phases --------------------------------------------------------------
    def _preflight(self):
        cfg = self.config
        violations = check_default_state(self.hw, halt_on_failure=False)
        if violations:
            raise MixingVolumeError(
                "Default-state check failed for: " + ", ".join(violations) +
                " -- resolve before starting a mixing-volume measurement.")
        if cfg.supply_valve not in self.hw:
            raise MixingVolumeError(f"No such supply valve: {cfg.supply_valve!r}")
        if cfg.cycles < 1:
            raise MixingVolumeError("Repeat count must be at least 1.")
        if cfg.mix_duration_sec <= 0:
            raise MixingVolumeError("Mixing duration must be > 0.")
        targets = cfg.targets
        if not targets:
            raise MixingVolumeError("No target pressure to fill to.")
        # Every sweep point is checked, not just the first: one bad entry in a
        # typed list must stop the run before it actuates anything, not three
        # pressures in when the rig is already full of gas.
        ceiling = ABSOLUTE_PRESSURE_CEILING_TORR - _TARGET_HEADROOM_TORR
        for target in targets:
            if target is None or target <= 0:
                raise MixingVolumeError(
                    f"Target pressure must be > 0 (got {target!r}).")
            if target > ceiling:
                raise MixingVolumeError(
                    f"Target {target:g} Torr leaves no room below the "
                    f"{ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr absolute ceiling "
                    f"(max allowed target is {ceiling:g} Torr). This limit is "
                    "not configurable -- see core/fill_test_runner.py.")

    def _evacuate_line(self):
        """Appendix D, then GATE on what it actually achieved.

        Appendix D raises on its own if it can't reach the global vacuum
        threshold; the extra check here is for the operator's (possibly
        stricter) `start_vacuum_threshold_torr`, and for simulate mode, where
        Appendix D short-circuits its wait and cannot fail. See the module
        docstring for why a partially-full line is worse than a failed run."""
        self._check_abort()
        self._narrate("Evacuating the chamber and mixing line (Appendix D) so "
                      "the dead volume starts empty...")
        try:
            out = evacuate_chamber_with_mixing_pump.run(self.hw, self.ctx) or {}
        except evacuate_chamber_with_mixing_pump.VacuumNotReachedError as e:
            raise VacuumNotReached(str(e))
        vacuum = out.get("vacuum_torr")
        self._check_ceiling(vacuum)
        threshold = self._vacuum_threshold()
        if self.simulate:
            self._log(f"[SIM] starting vacuum reported as {vacuum} Torr "
                      "(not gated -- simulate short-circuits the pumpdown wait).")
            return vacuum
        if vacuum is None:
            raise VacuumNotReached(
                "No SPT reading after the pumpdown -- cannot confirm the mixing "
                "line started empty, so the ratio would be meaningless.")
        if vacuum >= threshold:
            raise VacuumNotReached(
                f"Mixing line only reached {vacuum:g} Torr, at or above the "
                f"{threshold:g} Torr starting-vacuum limit. Gas left in the line "
                "makes the measured drop smaller than the true dead volume, so "
                "this run would report a plausible but wrong ratio.")
        self._log(f"Starting vacuum: {vacuum:g} Torr (limit {threshold:g} Torr).")
        return vacuum

    def _vacuum_threshold(self):
        if self.config.start_vacuum_threshold_torr is not None:
            return self.config.start_vacuum_threshold_torr
        return self._timings.get("global", {}).get("vacuum_threshold_torr", 4.6)

    def _purge_manifold(self):
        """Appendix H, between the pumpdown and the fill -- ON THE FIRST CYCLE
        OF THE RUN ONLY.

        Not redundant with Appendix D: D leaves GCV closed and pumps through
        HFGV, so the metering leg the dose travels through is the one leg it
        never empties. See the module docstring for what that residual gas does
        to both the gas composition and the fill's controllability. GIV is
        closed throughout Appendix H, so this cannot spoil the chamber vacuum D
        just achieved.

        WHY ONLY THE FIRST CYCLE. Appendix G already ENDS with its own
        evacuate_manifold call, so from cycle 2 onward the metering leg was
        emptied by the previous cycle's own fill and purging again buys nothing
        but a pumpdown's worth of time. Cycle 1 is the exception precisely
        because nothing in this run has touched that leg yet -- it holds
        whatever the previous session left there, which is the case Appendix G's
        trailing purge cannot cover. Unlike the Appendix D scoping question,
        this changes no measurement: the manifold is upstream of GIV and plays
        no part in the Boyle's-law arithmetic."""
        self._check_abort()
        self._narrate("Purging the manifold (Appendix H) so the first fill "
                      "starts from an empty supply leg...")
        evacuate_manifold.run(self.hw, self.ctx)

    def _one_cycle(self, index, at_target, target, scheme, vacuum, *,
                   first_of_run) -> MixingCycle:
        cfg = self.config
        if first_of_run:
            self._purge_manifold()
        label = self._cycle_label(index, at_target, target)
        self._narrate(f"{label}: filling to {target:g} Torr via "
                      f"{cfg.supply_valve}.")
        p_before = self._fill_to_target(target)
        self._check_ceiling(p_before)

        self._check_abort()
        self._narrate(f"{label}: running the mixing line for "
                      f"{cfg.mix_duration_sec:g}s, then waiting for the pressure "
                      "to settle.")
        out = run_mixing_line.run(self.hw, self.ctx) or {}
        p_after = out.get("settled_pressure_torr")
        self._check_ceiling(p_after)

        cycle = MixingCycle(
            index=index, timestamp=mixing_volume.utc_timestamp(),
            target_torr=target, cycle_at_target=at_target,
            p_before_torr=p_before, p_after_torr=p_after,
            fill_scheme=scheme.name, start_vacuum_torr=vacuum)
        ratio = cycle.volume_ratio
        if ratio is None:
            self._log(f"{label}: P_before={p_before}, P_after={p_after} -- "
                      "no usable ratio from this pair (see core/mixing_volume.py).")
        else:
            self._log(
                f"{label}: P_before={p_before:.4g} Torr, "
                f"P_after={p_after:.4g} Torr, drop={cycle.delta_torr:.4g} Torr, "
                f"ratio={cycle.pressure_ratio:.4f}, "
                f"V_line/V_chamber={ratio:.4f}")
        return cycle

    def _cycle_label(self, index, at_target, target):
        """"Cycle 3/6" for a single-pressure run; "200 Torr, cycle 1/3
        (3/6)" in a sweep, where both the position within the pressure group
        and the position in the whole run are worth seeing."""
        cfg = self.config
        if not cfg.is_sweep:
            return f"Cycle {index}/{cfg.cycles}"
        return (f"{target:g} Torr, cycle {at_target}/{cfg.cycles} "
                f"({index}/{cfg.total_cycles})")

    def _fill_to_target(self, target):
        """Appendix G, which meters through core.sensing.dose_to_pressure --
        the function the operator's active fill scheme becomes. Appendix G also
        waits for the chamber to stop moving and returns that settled reading,
        which is P_before; a reading taken while the gas is still equalizing
        would read high and inflate the apparent dead volume."""
        self._check_abort()
        out = add_gas_reactants.run(
            self.hw, self.ctx, gas_valve=self.config.supply_valve,
            target_pressure_torr=target) or {}
        p_before = out.get("final_pressure_torr")
        if p_before is None:
            raise MixingVolumeError(
                "The fill step returned no chamber pressure -- without P_before "
                "there is nothing to compare P_after against.")
        return p_before

    # -- persistence ---------------------------------------------------------
    def _record(self, result):
        """Delegates to the module-level record_result() so the queued-job path
        and this one cannot drift apart."""
        record_result(result, self.config, csv_path=self._csv_path,
                      store_path=self._store_path, persist=self._persist,
                      simulate=self.simulate, log_fn=self._log)

    # -- safety --------------------------------------------------------------
    def _check_ceiling(self, reading):
        """RAW reading only -- never a ratio, never a prediction, never
        anything the config can influence."""
        if reading is not None and reading > ABSOLUTE_PRESSURE_CEILING_TORR:
            raise MixingVolumeCeilingBreach(
                f"SPT read {reading:g} Torr, above the "
                f"{ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr absolute ceiling. "
                "This is a hard fault, not a normal stop.")

    def _check_abort(self):
        if self._abort.is_set():
            raise MixingVolumeAborted()

    def _safe_close_all(self):
        """Close/stop everything this sequence can touch. Valves close
        CONCURRENTLY with each other (see Hardware.close_many) -- several of
        them (SPTV, GIV, HFGV, MPIV, MVV, VRV, the supply valve) are
        motor-ball valves with a real travel-time wait each, and closing six
        or more of them one at a time stacked that wait for no reason. Pumps
        (MP, VP) are still stopped only AFTER every valve has finished,
        preserving the original ordering: a pump must never be left drawing
        through a path this loop is still in the middle of closing."""
        labels = _TOUCHED_LABELS + (self.config.supply_valve,)
        valve_labels = tuple(l for l in labels if l not in ("MP", "VP"))
        pump_labels = tuple(l for l in labels if l in ("MP", "VP"))
        log_fn = lambda m: self._log(f"{m} after mixing-volume test")
        self.hw.close_many(valve_labels, log_fn=log_fn)
        self.hw.close_many(pump_labels, log_fn=log_fn)


def record_result(result, config, *, csv_path=None, store_path=None,
                  persist=True, simulate=False, log_fn=None):
    """CSV first, then the factor. The CSV is the raw evidence and is
    written for ANY run that produced cycles -- including an aborted or
    faulted one, whose completed cycles are still real data. The factor is
    a claim about the rig and is only updated from cycles that are actually
    valid measurements.

    NOTHING is written in --simulate. There, core.sensing short-circuits
    every wait to one static injected reading, so P_before and P_after are
    the same number by construction and the run "measures" a ratio of 0 --
    an artefact of the simulation, not of the rig. Writing that into the
    shared CSV would corrupt the one file whose entire value is that rows
    from different days can be compared against each other, and storing it
    as the factor would tell a future fill scheme this rig has no dead
    volume at all. The on-screen table still fills in, so the tab stays
    exercisable with no hardware attached.

    Module-level so BOTH execution paths share it: the queued job's final
    step (procedures/mixing_volume_job.py) and any headless caller. The
    recording rules are the part that must not drift between them."""
    _log = log_fn or (lambda m: None)
    if simulate:
        _log("[SIM] Nothing logged or stored: in --simulate every "
                  "reading is the same injected value, so this run's ratio "
                  "is an artefact of the simulation, not a measurement.")
        return
    if result.cycles:
        try:
            path = mixing_volume.append_rows(
                [c.csv_row(session=(result.session or ''),
                           cycles_total=config.total_cycles,
                           mix_duration_sec=config.mix_duration_sec)
                 for c in result.cycles],
                csv_path)
            result.csv_path = str(path)
            _log(f"Logged {len(result.cycles)} cycle(s) to {path}.")
        except OSError as e:
            _log(f"Could not append to the mixing-volume CSV: {e}")

    usable = result.usable_cycles
    if not usable:
        if result.cycles:
            _log("No cycle in this run produced a usable ratio, so the "
                      "stored factor is unchanged.")
        return
    # HOW N CYCLES BECOME ONE NUMBER: the MEAN of the cycles that produced
    # a usable ratio. Every cycle re-evacuated the line, so they are N
    # independent measurements of one physical quantity and the mean is
    # simply the best estimate of it. Cycles whose before/after pair failed
    # core.mixing_volume.volume_ratio's validity rules are excluded rather
    # than counted as zero -- a dead reading is missing data, not evidence
    # of a small dead volume -- and cycles_used/cycles_total records how
    # many were dropped. No outlier rejection: with a handful of cycles,
    # discarding one on statistical grounds would more likely hide a real
    # problem (a leak, a fill not reaching target) than remove noise, and
    # the spread below is what surfaces that problem to the operator
    # instead.
    ratios = [c.volume_ratio for c in usable]
    mean = sum(ratios) / len(ratios)
    stdev = statistics.stdev(ratios) if len(ratios) > 1 else None

    # A SWEEP IS A CHECK, NOT MORE OF THE SAME MEASUREMENT. V_line/V_chamber
    # is a ratio of volumes and cannot depend on the pressure it was
    # measured at, so the per-pressure means are reported individually
    # before they are averaged together: if they trend with pressure, the
    # single mean below is the WRONG summary of them and the operator needs
    # to see that rather than have it smoothed away. The mean is still what
    # gets stored -- one number is what the seam consumes -- but the spread
    # fields and this breakdown are what say whether to trust it.
    per_target = result.ratios_by_target()
    if len(per_target) > 1:
        for target, group in sorted(per_target.items()):
            group_mean = sum(group) / len(group)
            _log(f"  {target:g} Torr: V_line/V_chamber = "
                      f"{group_mean:.4f} over {len(group)} cycle(s)"
                      + (f", range {min(group):.4f}..{max(group):.4f}"
                         if len(group) > 1 else ""))
        spread = max(per_target) - min(per_target)
        _log(f"Swept {len(per_target)} pressures over {spread:g} Torr: "
                  "the ratio should be flat across them -- a trend points at "
                  "adsorption, gauge non-linearity or a pressure-dependent "
                  "leak, not at the plumbing volume.")

    targets_note = (", ".join(f"{t:g}" for t in sorted(per_target))
                    if len(per_target) > 1 else None)
    factor = mixing_volume.MixingVolumeFactor(
        volume_ratio=mean, pressure_ratio=mean + 1.0,
        measured_at=mixing_volume.utc_timestamp(),
        cycles_used=len(usable), cycles_total=len(result.cycles),
        # For a sweep there is no single fill target; the pressures live in
        # the note instead of pretending one of them was THE target.
        target_torr=(None if targets_note else config.target_pressure_torr),
        mix_duration_sec=config.mix_duration_sec,
        start_vacuum_torr=result.start_vacuum_torr,
        fill_scheme=result.fill_scheme,
        min_volume_ratio=min(ratios), max_volume_ratio=max(ratios),
        stdev_volume_ratio=stdev,
        note=(f"mean of {len(ratios)} cycle(s), each starting from its own "
              f"Appendix D pumpdown"
              + (f"; swept {targets_note} Torr" if targets_note else "")))
    result.factor = factor
    if not persist:
        return
    try:
        path = mixing_volume.save_factor(factor, store_path)
        _log(f"Stored V_line/V_chamber = {mean:.4f} (overfill factor "
                  f"{mean + 1.0:.4f}) in {path} -- {factor.spread_text()}.")
    except OSError as e:
        _log(f"Could not persist the mixing-volume factor: {e}")


def format_lab_note(result: MixingVolumeResult, config: MixingVolumeConfig) -> str:
    """A single readable block for lab_notes.md. Deliberately built here rather
    than in the GUI panel so a headless caller writes the same note."""
    targets = config.targets
    target_text = (", ".join(f"{t:g}" for t in targets) + " Torr (swept)"
                   if len(targets) > 1 else f"{config.target_pressure_torr:g} Torr")
    lines = [f"### Mixing line volume test ({mixing_volume.utc_timestamp()})",
             f"Fill: {config.supply_valve} to {target_text} "
             f"using {result.fill_scheme or 'unknown scheme'}; "
             f"mix {config.mix_duration_sec:g}s x {config.cycles} cycle(s)"
             + (" at each pressure" if len(targets) > 1 else "") + "; "
             f"chamber and mixing line evacuated (Appendix D) at the start of "
             f"every cycle, manifold purged (Appendix H) before the first fill."]
    by_target = result.ratios_by_target()
    if len(by_target) > 1:
        lines.append("Per-pressure means (these should agree -- the ratio is a "
                     "volume ratio and cannot depend on fill pressure):")
        for target, group in sorted(by_target.items()):
            lines.append(f"  {target:g} Torr: {sum(group) / len(group):.4f} "
                         f"over {len(group)} cycle(s)")
    if result.start_vacuum_torr is not None:
        lines.append(f"Starting vacuum (cycle 1): {result.start_vacuum_torr:g} Torr.")
    for c in result.cycles:
        ratio = c.volume_ratio
        lines.append(
            f"  cycle {c.index}"
            + (f" @ {c.target_torr:g} Torr" if len(targets) > 1 else "")
            + f": {c.p_before_torr:.4g} -> {c.p_after_torr:.4g} Torr "
            f"(drop {c.delta_torr:.4g}), "
            + (f"V_line/V_chamber = {ratio:.4f}" if ratio is not None
               else "no usable ratio"))
    v = result.volume_ratio
    if v is not None:
        spread = (result.factor.spread_text() if result.factor is not None
                  else f"{len(result.usable_cycles)} valid cycle(s)")
        lines.append(f"**V_line/V_chamber = {v:.4f}** (overfill factor "
                     f"{v + 1.0:.4f}x), mean of {spread}; stored as the current "
                     "best-known value.")
    else:
        lines.append("No valid dead-volume measurement in this run; the stored "
                     "factor is unchanged.")
    if result.stopped_reason != "complete":
        lines.append(f"Stopped: {result.stopped_reason}"
                     + (f" -- {result.error_message}" if result.error_message else ""))
    return "\n".join(lines)


def _r(value, digits=4):
    """CSV-friendly rounding that leaves None alone (append_rows writes '')."""
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return value
