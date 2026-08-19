"""Job Queue panel: upcoming jobs, the current job's steps, and controls.

Shows each queued Job with its ETA. The running job expands to show its steps
with live status icons (updated from EngineBridge.step_started/step_finished).
Provides:
  - "Abort Sub-process": stops the current step/job (wiped the moment it
    unwinds, same as any job that stops) and unlocks manual control
    INSTANTLY -- it does not close any valve first. See core/fill_test_
    runner.py's module docstring, ABORT MEANS STOP: every valve is left
    exactly as it was commanded, because closing several motor-ball valves
    first would mean the operator waits real travel time before getting the
    hardware back, which defeats the point of the button. Does NOT discard
    whatever else is queued behind it -- but it DOES halt the queue, so
    nothing queued starts running on its own. See procedures/engine.py's
    abort_current_subprocess() for why: without the halt, the worker loop
    would hand the next queued job the hardware within a tick of the abort,
    and the manual panel would re-lock almost immediately -- the opposite of
    what this button is for.
  - "Resume Queue": re-arms the queue after an abort so whatever is still
    queued can run. Only enabled while halted; this is the one deliberate
    action that lets automation touch hardware again post-abort.
  - "Remove selected": drops the queued (not-yet-running) jobs that are
    selected. The tree is in extended-selection mode, so ctrl-click and
    shift-click pick multiple jobs to remove at once. Works whether or not
    the queue is halted.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from gui import theme


def _fmt_eta(seconds):
    seconds = int(seconds)
    m, s = divmod(seconds, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"~{h}h{m:02d}m"
    return f"~{m}m{s:02d}s"


class JobQueuePanel(QGroupBox):
    def __init__(self, engine, timings, parent=None, footer_widget=None):
        """`footer_widget` is placed inside this box, below the halted notice.

        The Control Center puts the condensed timing readout there so timing
        reads as part of the queue block rather than as a separate panel --
        what is queued and how long it has been running are one question.
        Passed in rather than built here so this panel does not have to know
        anything about timing.
        """
        super().__init__("Job Queue", parent)
        self._engine = engine
        self._timings = timings
        self._current_job_name = None
        self._step_items: dict[str, QTreeWidgetItem] = {}

        layout = QVBoxLayout(self)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Job / Sub-process", "ETA / Status"])
        self.tree.setColumnWidth(0, 300)
        # ctrl-click / shift-click to select several jobs to remove at once.
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        layout.addWidget(self.tree)

        btn_row = QHBoxLayout()
        self.abort_btn = QPushButton("Abort Sub-process")
        self.abort_btn.clicked.connect(self._abort)
        self.abort_btn.setEnabled(False)
        btn_row.addWidget(self.abort_btn)

        self.resume_btn = QPushButton("Resume Queue")
        self.resume_btn.setToolTip(
            "Re-arm the queue after an abort so whatever's still queued can run.")
        self.resume_btn.clicked.connect(self._resume_queue)
        self.resume_btn.setEnabled(False)
        btn_row.addWidget(self.resume_btn)

        self.remove_btn = QPushButton("Remove selected jobs")
        self.remove_btn.clicked.connect(self._remove_selected)
        btn_row.addWidget(self.remove_btn)
        layout.addLayout(btn_row)

        self.halted_label = QLabel(
            "Queue halted by abort -- press Resume Queue to let the rest run.")
        self.halted_label.setWordWrap(True)
        self.halted_label.setStyleSheet(f"color: {theme.warning()}; font-weight: bold;")
        self.halted_label.setVisible(False)
        layout.addWidget(self.halted_label)

        if footer_widget is not None:
            line = QFrame()
            line.setFrameShape(QFrame.HLine)
            line.setFrameShadow(QFrame.Sunken)
            layout.addWidget(line)
            layout.addWidget(footer_widget)

    # -- rebuild from engine queue ------------------------------------------
    def refresh_queue(self):
        self.tree.clear()
        self._step_items.clear()
        for job in self._engine.queued_jobs():
            job_item = QTreeWidgetItem([job.name, _fmt_eta(job.estimate_sec(self._timings))])
            job_item.setData(0, Qt.UserRole, job.id)
            self.tree.addTopLevelItem(job_item)
            is_current = (job.name == self._current_job_name)
            for step in job.steps:
                step_item = QTreeWidgetItem([f"  {step.name}", ""])
                job_item.addChild(step_item)
                if is_current:
                    self._step_items[step.name] = step_item
            if is_current:
                job_item.setExpanded(True)

    # -- engine signal handlers ---------------------------------------------
    def on_running_changed(self, running):
        self.abort_btn.setEnabled(running)
        if not running:
            self._current_job_name = None
        self.refresh_queue()

    def on_step_started(self, job_name, step_name):
        self._current_job_name = job_name
        item = self._step_items.get(step_name)
        if item is None:
            self.refresh_queue()
            item = self._step_items.get(step_name)
        if item is not None:
            item.setText(1, "running...")

    def on_step_finished(self, job_name, step_name, ok):
        item = self._step_items.get(step_name)
        if item is not None:
            item.setText(1, "done" if ok else "stopped")

    # -- queue-halted state (set by an abort, cleared by Resume Queue) -------
    def on_queue_halted_changed(self, halted):
        self.halted_label.setVisible(halted)
        self.resume_btn.setEnabled(halted)

    # -- controls ------------------------------------------------------------
    def _abort(self):
        self._engine.abort_current_subprocess()

    def _resume_queue(self):
        self._engine.resume_queue()

    def _remove_selected(self):
        # Map every selected row (job or sub-process) up to its top-level job,
        # de-duplicate, and remove them all. Selecting several steps of one job
        # -- or the job plus some of its steps -- removes that one job once.
        job_ids = []
        for item in self.tree.selectedItems():
            while item.parent() is not None:
                item = item.parent()
            job_id = item.data(0, Qt.UserRole)
            if job_id is not None and job_id not in job_ids:
                job_ids.append(job_id)
        for job_id in job_ids:
            self._engine.remove_job(job_id)
        if job_ids:
            self.refresh_queue()
