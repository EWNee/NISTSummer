"""Job Queue panel: upcoming jobs, the current job's steps, and controls.

Shows each queued Job with its ETA. The running job expands to show its steps
with live status icons (updated from EngineBridge.step_started/step_finished).
Provides:
  - "Abort Sub-process": stops the current step/job and unlocks manual control
    (does NOT auto-advance to the next job -- an abort mid-subprocess likely
    leaves the chamber non-default).
  - "Remove selected": drops the queued (not-yet-running) jobs that are
    selected. The tree is in extended-selection mode, so ctrl-click and
    shift-click pick multiple jobs to remove at once.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGroupBox,
    QHBoxLayout,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)


def _fmt_eta(seconds):
    seconds = int(seconds)
    m, s = divmod(seconds, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"~{h}h{m:02d}m"
    return f"~{m}m{s:02d}s"


class JobQueuePanel(QGroupBox):
    def __init__(self, engine, timings, parent=None):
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

        self.remove_btn = QPushButton("Remove selected jobs")
        self.remove_btn.clicked.connect(self._remove_selected)
        btn_row.addWidget(self.remove_btn)
        layout.addLayout(btn_row)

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

    # -- controls ------------------------------------------------------------
    def _abort(self):
        self._engine.abort_current_subprocess()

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
