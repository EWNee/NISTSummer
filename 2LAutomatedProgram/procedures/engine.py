"""ProcedureEngine: runs queued Jobs step by step on a background thread.

Deliberately framework-agnostic (plain Python + threading, NO Qt) so it runs
identically under the GUI and under run_headless.py / tests. The GUI subscribes
via gui/engine_bridge.py, which re-emits these callbacks as Qt signals for
thread-safe delivery to widgets.

Subscribe by appending callables to the on_* lists. Each fires on the worker
thread, so GUI subscribers must marshal to the GUI thread (the bridge does this).

Threading model mirrors control_gui.py: one daemon worker thread; all blocking
(waits, prompts, default-state pauses) happens on that thread only, never the
GUI thread.
"""

from __future__ import annotations

import logging
import threading
import time

from core.context import AbortedProcedure, RunContext, merge_timings
from core.safety import check_default_state
from procedures.appendix_map import APPENDIX_MAP

logger = logging.getLogger(__name__)


class ProcedureEngine:
    def __init__(self, hardware, timings, *, simulate=False, skip_waits=False,
                 ignition=None):
        self.hw = hardware
        self.timings = timings
        self._ignition = ignition

        # Callback lists (subscribe by appending). Run events fire on the worker
        # thread; queue edits can also emit from the caller's thread.
        self.on_step_started = []        # (job_name, step_name)
        self.on_step_finished = []       # (job_name, step_name, ok: bool)
        self.on_job_status = []          # (job_id, state, detail)
        self.on_progress = []            # (text,)
        self.on_prompt = []              # (message, ack_event)
        self.on_error = []               # (message,)
        self.on_default_state_violation = []   # (list_of_labels,)
        self.on_automation_running_changed = []   # (running: bool,)
        self.on_queue_changed = []       # ()
        self.on_queue_halted_changed = []   # (halted: bool,)

        self._queue: list = []
        self._lock = threading.Lock()
        self._worker = None
        self._wake = threading.Event()       # signals "queue has work / re-check"
        self._shutdown = threading.Event()

        # Pause/resume for default-state violations and step errors.
        self._resume = threading.Event()

        # Set by abort_current_subprocess(), cleared by resume_queue(). While
        # True, _next_job() refuses to hand the worker loop anything even
        # though jobs may still sit in _queue -- see abort_current_subprocess.
        self._queue_halted = False

        # Timing snapshot state (guarded by _lock).
        self._session_start = None
        self._job_start = None
        self._step_start = None
        self._current_job = None
        self._current_step = None
        self._current_step_estimate = 0.0
        self._running = False
        self._hw_wait_logged = False

        self.ctx = self._make_context(simulate, skip_waits)
        self.hw.bind_context(self.ctx)
        if self._ignition is not None and hasattr(self._ignition, "bind_context"):
            self._ignition.bind_context(self.ctx)

    # -- context wiring ------------------------------------------------------
    def _make_context(self, simulate, skip_waits):
        return RunContext(
            self.timings,
            simulate=simulate,
            skip_waits=skip_waits,
            ignition=self._ignition,
            log_fn=lambda m: self._emit(self.on_progress, m),
            narrate_fn=lambda m: self._emit(self.on_progress, m),
            error_fn=lambda m: self._emit(self.on_error, m),
            prompt_fn=lambda msg, ack: self._emit(self.on_prompt, msg, ack),
        )

    @staticmethod
    def _emit(callbacks, *args):
        for cb in list(callbacks):
            try:
                cb(*args)
            except Exception:
                logger.exception("Engine callback raised.")

    # -- queue management ----------------------------------------------------
    def enqueue_job(self, job):
        self.enqueue_jobs([job])

    def enqueue_jobs(self, jobs):
        with self._lock:
            self._queue.extend(jobs)
        self._emit(self.on_queue_changed)
        self._wake.set()

    def remove_job(self, job_id):
        with self._lock:
            old_count = len(self._queue)
            self._queue = [j for j in self._queue
                           if j.id != job_id or j is self._current_job]
            removed = len(self._queue) < old_count
        if removed:
            self._emit(self.on_job_status, job_id, "removed", "")
        self._emit(self.on_queue_changed)

    def queued_jobs(self):
        with self._lock:
            return list(self._queue)

    def clear_queue(self):
        with self._lock:
            removed = [j.id for j in self._queue if j is not self._current_job]
            self._queue = [self._current_job] if self._current_job else []
        for job_id in removed:
            self._emit(self.on_job_status, job_id, "removed", "")
        self._emit(self.on_queue_changed)

    # -- lifecycle -----------------------------------------------------------
    def start(self):
        if self._worker is not None:
            return
        self._session_start = time.monotonic()
        self._worker = threading.Thread(target=self._worker_loop, daemon=True,
                                        name="procedure-engine")
        self._worker.start()

    def shutdown(self):
        self._shutdown.set()
        self.ctx.request_abort()   # interrupt an in-progress ctx.sleep()/prompt() promptly
        self._wake.set()
        self._resume.set()
        if self._worker is not None:
            self._worker.join(timeout=5.0)

    # -- abort / resume ------------------------------------------------------
    def abort_current_subprocess(self):
        """Abort the running step AND halt the queue.

        The job that's aborting is wiped -- it stops mid-sequence and
        _run_job_locked's own finally block pops it from _queue the moment it
        unwinds, same as any job that stops. Everything ELSE already queued
        stays queued: Abort is not "clear my work", it's "stop touching
        hardware right now". But without halting, the worker loop's own
        _next_job()/_run_job() would pick up whatever was queued behind the
        aborted job and start actuating again within a worker-loop tick, so
        "abort" would only ever interrupt the CURRENT job while automation
        kept running and the manual panel re-locked almost immediately -- the
        opposite of what pressing this button is for. Halting instead of
        clearing means the operator gets the hardware back for good AND keeps
        the work they had lined up, resumable with one deliberate action
        (resume_queue()) instead of having to re-build the queue from
        scratch."""
        with self._lock:
            self._queue_halted = True
            self.ctx.request_abort()
        self._resume.set()
        self._emit(self.on_queue_halted_changed, True)

    def resume_queue(self):
        """Let the worker loop pick up queued jobs again after an abort
        halted it. The operator must do this explicitly -- see
        abort_current_subprocess -- so a queue never resumes itself."""
        with self._lock:
            self._queue_halted = False
        self._emit(self.on_queue_halted_changed, False)
        self._wake.set()

    def resume(self):
        """Continue past a paused default-state violation or step error."""
        self._resume.set()

    @property
    def is_running(self):
        with self._lock:
            return self._running

    @property
    def queue_halted(self):
        with self._lock:
            return self._queue_halted

    # -- worker loop ---------------------------------------------------------
    def _worker_loop(self):
        while not self._shutdown.is_set():
            job = self._next_job()
            if job is None:
                self._wake.wait(0.5)
                self._wake.clear()
                continue
            self._run_job(job)

    def _next_job(self):
        with self._lock:
            if self._queue_halted:
                return None
            for job in self._queue:
                return job
            return None

    def _pop_job(self, job):
        with self._lock:
            if job in self._queue:
                self._queue.remove(job)
        self._emit(self.on_queue_changed)

    def _run_job(self, job):
        # Refuse to start if something else (the Fill Testing tab) already
        # holds the hardware -- both actuate the same relays from their own
        # thread, and nothing else stands between them. Re-check on the next
        # worker-loop pass rather than blocking: the job stays queued, so it
        # runs as soon as the other user releases the hardware.
        if not self.hw.actuation_lock.acquire(blocking=False):
            if not self._hw_wait_logged:
                self._emit(self.on_progress,
                           f"'{job.name}' is waiting -- hardware is in use "
                           f"elsewhere (e.g. a Fill Test). Will retry.")
                self._hw_wait_logged = True
            time.sleep(0.5)
            return
        self._hw_wait_logged = False
        try:
            self._run_job_locked(job)
        finally:
            self.hw.actuation_lock.release()

    def _run_job_locked(self, job):
        if not self._set_running(True, job):
            return
        # Step results are per-job: a measurement job's recorder steps read what
        # THIS job's appendices returned, and carrying a previous job's numbers
        # into the next one is exactly the sort of stale-data bug that would be
        # invisible in the output.
        self.ctx.step_results = {}
        self.ctx.last_step_result = None

        # Timing overrides and virtual pacing are local to the queued job.
        base_timings = self.ctx.timings
        base_skip_waits = self.ctx.skip_waits
        state = "stopped"
        skipped = False
        try:
            if job.timing_overrides:
                self.ctx.timings = merge_timings(base_timings, job.timing_overrides)
                self._emit(self.on_progress,
                           f"Timing overrides for '{job.name}': {job.timing_overrides}")
            if self.ctx.simulate and job.walkthrough_speed is not None:
                self.ctx.walkthrough_speed = job.walkthrough_speed
                self.ctx.skip_waits = False
                self._emit(self.on_progress,
                           f"[VIRTUAL] Walkthrough at {job.walkthrough_speed:g}×; "
                           "no pressure simulation or measurements.")

            for index, step in enumerate(job.steps, start=1):
                if self._shutdown.is_set() or self.ctx.aborted:
                    break
                result = self._run_step(job, step, index)
                if result == "stopped":
                    break
                skipped |= result == "skipped"
            else:
                if not self._shutdown.is_set() and not self.ctx.aborted:
                    state = "complete_with_skips" if skipped else "complete"
        finally:
            self.ctx.timings = base_timings
            self.ctx.walkthrough_speed = None
            self.ctx.skip_waits = base_skip_waits
            self._pop_job(job)
            self._set_running(False, None)
            self._emit(self.on_job_status, job.id, state, job.name)
            if state == "stopped":
                self._emit(self.on_progress,
                           f"Job '{job.name}' stopped. Manual control unlocked.")
            elif state == "complete_with_skips":
                self._emit(self.on_progress, f"Job '{job.name}' complete with skipped steps.")
            else:
                self._emit(self.on_progress, f"Job '{job.name}' complete.")

    def _run_step(self, job, step, index) -> str:
        self._set_current_step(step)
        detail = f"{job.name} — step {index}/{len(job.steps)}: {step.name}"
        if self.ctx.paced_walkthrough:
            detail += f" ({self.ctx.walkthrough_speed:g}×)"
        self._emit(self.on_step_started, job.name, step.name)

        skip_check = getattr(step, "skip_default_state_check_on_failure", False)

        # Pre-step default-state check.
        if not self._default_state_gate(skip_check, when="before", step=step, job=job):
            self._emit(self.on_step_finished, job.name, step.name, False)
            return "stopped"
        self._emit(self.on_job_status, job.id, "running", detail)

        # Execute the step.
        try:
            self.ctx.check_abort()
            self._dispatch(step)
            self.ctx.check_abort()
        except AbortedProcedure:
            self._emit(self.on_step_finished, job.name, step.name, False)
            return "stopped"
        except Exception as e:
            logger.exception("Step %s failed.", step.name)
            action = self._wait_for_resume(job, f"Step '{step.name}' failed: {e}")
            self._emit(self.on_step_finished, job.name, step.name, action == "resume")
            return "skipped" if action == "resume" else "stopped"

        # Post-step default-state check.
        ok = self._default_state_gate(skip_check, when="after", step=step, job=job)
        self._emit(self.on_step_finished, job.name, step.name, ok)
        return "done" if ok else "stopped"

    def _dispatch(self, step):
        """Run one step and KEEP what it returned.

        Appendices return their measurements (Appendix D its achieved vacuum, G
        its settled fill pressure, E its settled post-mix pressure). Recording
        them on the context is what lets a later step in the same job read a
        number an earlier step measured, instead of re-reading the sensor and
        getting a different, later value. See core.context.RunContext.
        step_results."""
        if step.kind == "appendix":
            entry = APPENDIX_MAP[step.ref]
            result = entry.run(self.hw, self.ctx, **step.params)
        elif step.run is not None:
            result = step.run(self.hw, self.ctx, **step.params)
        else:
            raise ValueError(f"Step {step.name!r} has no runnable action.")
        self.ctx.step_results[step.id] = result
        self.ctx.last_step_result = result
        return result

    def _default_state_gate(self, skip_check, *, when, step, job) -> bool:
        """Run a default-state check. Returns True to continue, False to abort.
        On violation (unless skip_check), emit + pause for operator decision."""
        violations = check_default_state(self.hw, halt_on_failure=False)
        if not violations:
            return True
        self._emit(self.on_default_state_violation, violations)
        if skip_check:
            self._emit(self.on_progress,
                       f"Default-state violation {violations} allowed for this step "
                       f"({when}); continuing.")
            return True
        message = (f"Default-state check failed {when} '{step.name}': "
                   f"{', '.join(violations)}. Resolve, then Resume or Abort.")
        return self._wait_for_resume(job, message) == "resume"

    def _wait_for_resume(self, job, message) -> str:
        """Arm the wait before publishing the pause so a quick reply isn't lost."""
        self._resume.clear()
        if self._shutdown.is_set() or self.ctx.aborted:
            return "abort"
        self._emit(self.on_job_status, job.id, "paused", message)
        self._emit(self.on_error, message)
        self._resume.wait()
        return "abort" if self._shutdown.is_set() or self.ctx.aborted else "resume"

    # -- timing snapshot -----------------------------------------------------
    def _set_running(self, running, job):
        with self._lock:
            if running:
                # A queued job can be removed (or the queue halted) while the
                # worker is acquiring the actuation lock. Claim it atomically.
                if self._queue_halted or self._shutdown.is_set() or job not in self._queue:
                    return False
                self.ctx.clear_abort()
            self._running = running
            self._current_job = job
            self._job_start = time.monotonic() if running else None
            if not running:
                self._current_step = None
                self._step_start = None
        self._emit(self.on_automation_running_changed, running)
        return True

    def _set_current_step(self, step):
        with self._lock:
            self._current_step = step
            self._step_start = time.monotonic()
            self._current_step_estimate = self.ctx.wall_seconds(step.estimate_sec(self.ctx.timings))

    def get_timing_snapshot(self):
        """Thread-safe read for the timing panel (polled once/sec on GUI thread)."""
        now = time.monotonic()
        with self._lock:
            session_elapsed = (now - self._session_start) if self._session_start else 0.0
            job_elapsed = (now - self._job_start) if self._job_start else 0.0
            step_elapsed = (now - self._step_start) if self._step_start else 0.0
            job_eta = self._current_job.estimate_sec(self.timings) if self._current_job else 0.0
            step_eta = self._current_step_estimate if self._current_step else 0.0
            return {
                "running": self._running,
                "job_name": self._current_job.name if self._current_job else None,
                "step_name": self._current_step.name if self._current_step else None,
                "session_elapsed": session_elapsed,
                "job_elapsed": job_elapsed,
                "step_elapsed": step_elapsed,
                "job_estimate": job_eta,
                "step_estimate": step_eta,
                "job_remaining": max(0.0, job_eta - job_elapsed),
                "step_remaining": max(0.0, step_eta - step_elapsed),
            }
