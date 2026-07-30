"""Timing panel: always-visible session / job / subprocess timing.

Polls engine.get_timing_snapshot() once a second on the GUI thread (via QTimer)
rather than relying on a per-second engine signal -- keeps all the fast-changing
timer reads on the GUI thread and off the worker thread.
"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QGridLayout, QGroupBox, QLabel

from gui import theme


def _fmt(seconds):
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


class TimingPanel(QGroupBox):
    def __init__(self, engine=None, parent=None):
        super().__init__("Timing", parent)
        self._engine = engine

        grid = QGridLayout(self)
        self._labels = {}

        self.current_label = QLabel("Idle")
        self.current_label.setStyleSheet("font-weight: bold;")
        grid.addWidget(self.current_label, 0, 0, 1, 3)

        rows = [
            ("Session", "session_elapsed", None),
            ("Job", "job_elapsed", "job_remaining"),
            ("Sub-process", "step_elapsed", "step_remaining"),
        ]
        for i, (title, elapsed_key, remaining_key) in enumerate(rows, start=1):
            grid.addWidget(QLabel(f"{title}:"), i, 0)
            elapsed = QLabel("00:00")
            grid.addWidget(elapsed, i, 1)
            self._labels[elapsed_key] = elapsed
            if remaining_key:
                remaining = QLabel("(-00:00 to go)")
                remaining.setStyleSheet(f"color: {theme.hint()};")
                grid.addWidget(remaining, i, 2)
                self._labels[remaining_key] = remaining

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(1000)

    def set_engine(self, engine):
        self._engine = engine

    def _refresh(self):
        if self._engine is None:
            return
        snap = self._engine.get_timing_snapshot()
        if snap["running"]:
            job = snap.get("job_name") or "?"
            step = snap.get("step_name") or "?"
            self.current_label.setText(f"Running: {job} — {step}")
            self.current_label.setStyleSheet(f"font-weight: bold; color: {theme.accent()};")
        else:
            self.current_label.setText("Idle")
            self.current_label.setStyleSheet(f"font-weight: bold; color: {theme.hint()};")

        self._labels["session_elapsed"].setText(_fmt(snap["session_elapsed"]))
        self._labels["job_elapsed"].setText(_fmt(snap["job_elapsed"]))
        self._labels["step_elapsed"].setText(_fmt(snap["step_elapsed"]))
        self._labels["job_remaining"].setText(f"(~{_fmt(snap['job_remaining'])} to go)")
        self._labels["step_remaining"].setText(f"(~{_fmt(snap['step_remaining'])} to go)")
