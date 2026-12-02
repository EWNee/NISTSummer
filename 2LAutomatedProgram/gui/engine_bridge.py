"""EngineBridge: re-emits ProcedureEngine's plain callbacks as Qt signals.

The engine is deliberately Qt-free (so it runs headless). This QObject subscribes
to the engine's on_* callback lists and re-emits each as a Qt Signal. Because the
bridge lives on the GUI thread, Qt automatically queues signal delivery from the
engine's worker thread onto the GUI thread -- the same thread-safety mechanism
control_gui.py uses for its relay/sensor panels.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class EngineBridge(QObject):
    step_started = Signal(str, str)          # (job_name, step_name)
    step_finished = Signal(str, str, bool)   # (job_name, step_name, ok)
    job_status = Signal(int, str, str)        # (job_id, state, detail)
    progress = Signal(str)
    prompt_user = Signal(str, object)        # (message, ack_event)
    error = Signal(str)
    default_state_violation = Signal(list)
    automation_running_changed = Signal(bool)
    queue_changed = Signal()
    queue_halted_changed = Signal(bool)

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self._engine = engine
        engine.on_step_started.append(lambda job, step: self.step_started.emit(job, step))
        engine.on_step_finished.append(
            lambda job, step, ok: self.step_finished.emit(job, step, ok))
        engine.on_job_status.append(self.job_status.emit)
        engine.on_progress.append(self.progress.emit)
        engine.on_prompt.append(lambda msg, ack: self.prompt_user.emit(msg, ack))
        engine.on_error.append(self.error.emit)
        engine.on_default_state_violation.append(
            lambda v: self.default_state_violation.emit(list(v)))
        engine.on_automation_running_changed.append(
            self.automation_running_changed.emit)
        engine.on_queue_changed.append(self.queue_changed.emit)
        engine.on_queue_halted_changed.append(self.queue_halted_changed.emit)

    @property
    def engine(self):
        return self._engine
