"""RunContext: the object every procedure function receives alongside `hw`.

It carries the tunable timings, the simulate flag, and -- crucially -- the
callbacks that connect procedure code to the outside world (GUI or CLI) without
the procedure code knowing which one it's talking to:

    ctx.log(msg)            one-off log line (also mirrored to the terminal)
    ctx.narrate(msg)        "what the automation is doing right now" (terminal)
    ctx.prompt(msg)         BLOCKS the worker thread until the operator acks
                            (used for human-facing / underlined procedure steps)
    ctx.sleep(seconds)      interruptible wait (abort raises AbortedProcedure)
    ctx.timings["name"]     this run's copy of timings.yaml
    ctx.check_abort()       raise AbortedProcedure if the user hit "abort"

Everything blocks only the worker thread; the GUI thread stays responsive and
resolves prompts/aborts by setting events.
"""

from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger(__name__)


class AbortedProcedure(Exception):
    """Raised inside a procedure when the operator aborts the current subprocess."""


class RunContext:
    def __init__(self, timings, *, simulate=False,
                 log_fn=None, narrate_fn=None, prompt_fn=None, error_fn=None,
                 skip_waits=False, ignition=None, dpt_recorder=None,
                 ignition_table=None):
        """
        :param timings: parsed timings.yaml dict
        :param simulate: no real hardware; sensor waits short-circuit
        :param skip_waits: fast-forward sleeps (soft test). Independent of simulate.
        :param log_fn / narrate_fn / error_fn: callables(str). Default -> logging.
        :param prompt_fn: callable(message: str, ack_event: threading.Event).
                          Should arrange for ack_event.set() when the operator
                          acknowledges. If None, prompts auto-acknowledge (CLI/sim).
        :param ignition: optional IgnitionSystem, so inline ignition steps and
                         Appendix I can reach it without build-time coupling.
        :param dpt_recorder: optional DptRecorder (hardware/dpt.py), reached the
                             same way by the ignition phase for the pressure
                             trace. None simply means the shot isn't recorded.
        :param ignition_table: the shared IgnitionEnergyTable (core/ignition.py).
                             This is how a procedure step WRITES a measurement --
                             the future minimum-ignition test calls
                             ctx.ignition_table.record_measurement(...), and the
                             GUI updates via the table's listeners. It is the
                             same instance the Equivalence Sweep reads from, so
                             a measurement is visible to the next sweep with no
                             reload.
        """
        self.timings = timings or {}
        self.simulate = simulate
        self.skip_waits = skip_waits
        self.walkthrough_speed = None  # set only for the duration of a paced sweep job
        self.ignition = ignition
        self.dpt_recorder = dpt_recorder
        self.ignition_table = ignition_table
        self._log_fn = log_fn
        self._narrate_fn = narrate_fn
        self._prompt_fn = prompt_fn
        self._error_fn = error_fn
        self._abort = threading.Event()
        # This rig's Hardware.actuation_lock, bound in
        # Hardware.bind_context. None until then, which reads as "no
        # automation" -- correct for a bare context in a test.
        self._actuation_lock = None
        # What the steps of the CURRENT job returned, keyed by StepSpec.id, plus
        # the most recent one. Appendices already return their measurements
        # (Appendix D its achieved vacuum, G its settled fill pressure, E its
        # settled post-mix pressure); before this existed the engine dispatched
        # them and threw the return value away, so a job could sequence
        # appendices but could not READ them. That is what a measurement job
        # needs: core/mixing_volume_job.py's recorder steps pull P_before and
        # P_after out of here rather than re-reading SPT, which would be a
        # different (later, re-settled) number than the one the appendix
        # actually measured. Cleared at the start of every job -- see
        # ProcedureEngine._run_job_locked.
        self.step_results = {}
        self.last_step_result = None

    # -- output --------------------------------------------------------------
    def log(self, message):
        (self._log_fn or logger.info)(message)

    def narrate(self, message):
        if self._narrate_fn:
            self._narrate_fn(message)
        else:
            logger.info(message)

    def error(self, message):
        if self._error_fn:
            self._error_fn(message)
        else:
            logger.error(message)

    # -- operator interaction ------------------------------------------------
    def prompt(self, message):
        """Display a human-facing instruction and block until acknowledged.
        Raises AbortedProcedure if aborted while waiting."""
        self.check_abort()
        self.narrate(f"[ACTION REQUIRED] {message}")
        if self._prompt_fn is None:
            self.log(f"(auto-ack) {message}")
            return
        ack = threading.Event()
        self._prompt_fn(message, ack)
        while not ack.wait(0.1):
            if self._abort.is_set():
                raise AbortedProcedure(f"Aborted while waiting on prompt: {message}")

    # -- timing --------------------------------------------------------------
    @property
    def paced_walkthrough(self):
        return self.simulate and self.walkthrough_speed is not None

    def wall_seconds(self, seconds):
        """Convert configured procedure time to wall time for a virtual sweep."""
        return seconds / self.walkthrough_speed if self.paced_walkthrough else seconds

    def sleep(self, seconds):
        """Interruptible sleep. In skip_waits mode returns immediately. Raises
        AbortedProcedure if aborted mid-wait."""
        self.check_abort()
        if self.skip_waits or seconds <= 0:
            return
        deadline = time.monotonic() + self.wall_seconds(seconds)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if self._abort.wait(min(remaining, 0.1)):
                raise AbortedProcedure("Aborted during wait.")

    # -- actuation -------------------------------------------------------------
    def bind_actuation_lock(self, lock):
        """Given this rig's Hardware.actuation_lock, so pause_for_actuation can
        tell automation apart from an operator. Bound in Hardware.bind_context."""
        self._actuation_lock = lock

    def pause_for_actuation(self, seconds):
        """Wait up to `seconds`, returning EARLY (never raising) when an abort
        is requested OF AUTOMATION. Used by hardware/components.py's
        AC._actuation_wait for a motor-ball valve's travel-time wait: the relay
        write has ALREADY happened by the time this runs, so an abort here
        cannot undo the valve's physical travel -- it only means the calling
        code stops sitting out the rest of that wait once the operator has hit
        Abort, instead of blocking the worker thread (and therefore the manual
        panel's unlock) for up to motor_valve_close_sec more seconds.

        Deliberately does NOT raise, unlike sleep(): the Manual Control Panel
        and Terminal share this exact context (see hardware.registry.Hardware.
        bind_context), and a leftover abort flag from a PREVIOUS run must not
        turn an operator's own manual valve click into an unexpected
        AbortedProcedure.

        WHY THE LOCK IS CONSULTED. Not raising was not enough, because
        returning early is itself wrong for a manual click. The abort flag is
        cleared only when the NEXT job starts (ProcedureEngine._run_job_locked),
        and aborting deliberately HALTS the queue so the operator gets the
        hardware back -- so "abort requested, flag still set, nothing running"
        is not an edge case, it is the normal state of the rig for as long as
        the operator is standing there using the manual panel afterwards.
        Every motor-valve click in that window returned instantly, which meant
        the button stopped flashing and settled to a resting colour about
        fifteen seconds before the ball finished swinging -- reporting a
        position the valve had not reached yet, the same unearned claim
        gui/actuation.py's UNREACHABLE state exists to refuse.

        So the flag is honoured only while the actuation lock is actually held,
        which is exactly when automation owns the rig (ProcedureEngine._run_job,
        FillTestRunner.run, the mixing-volume runner and the MFGV duty panel all
        take it; the manual panel and Terminal never do). An automated wait
        still aborts promptly. A manual click waits out the real travel, which
        is the only honest thing it can do -- nothing about a stale flag makes
        the valve move any faster."""
        if seconds <= 0:
            return
        automated = self._actuation_lock is not None and self._actuation_lock.locked()
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            slice_seconds = min(remaining, 0.1)
            if not automated:
                # Plain sleep, NOT Event.wait: an already-set flag makes wait()
                # return True immediately, so watching it here would spin the
                # whole travel time away in a hot loop instead of waiting.
                time.sleep(slice_seconds)
            elif self._abort.wait(slice_seconds):
                return

    # -- abort ---------------------------------------------------------------
    def request_abort(self):
        self._abort.set()

    def clear_abort(self):
        self._abort.clear()

    @property
    def aborted(self) -> bool:
        return self._abort.is_set()

    def check_abort(self):
        if self._abort.is_set():
            raise AbortedProcedure("Procedure aborted by operator.")

    # -- config helper -------------------------------------------------------
    def t(self, section):
        """Shorthand for ctx.timings[section], with a clear error if missing."""
        try:
            return self.timings[section]
        except KeyError:
            raise KeyError(
                f"timings.yaml has no section '{section}' "
                f"(needed by the procedure of the same name)."
            )


def merge_timings(base: dict, overrides: dict) -> dict:
    """Merge flat "section.key" -> value overrides (from a Recipe Builder
    timing-overrides field) into a nested copy of the base timings dict.
    Never mutates base -- the engine swaps ctx.timings to the merged result
    only for the duration of the job that requested the overrides.
    Malformed keys (no ".") are ignored rather than raising, since this is
    fed from free-typed GUI input."""
    merged = {section: (dict(values) if isinstance(values, dict) else values)
             for section, values in base.items()}
    for path, value in overrides.items():
        if "." not in path:
            continue
        section, key = path.split(".", 1)
        if not isinstance(merged.get(section), dict):
            merged[section] = {}
        merged[section][key] = value
    return merged
