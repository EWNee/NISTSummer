"""Timing panel: always-visible session / job / subprocess timing.

Polls engine.get_timing_snapshot() once a second on the GUI thread (via QTimer)
rather than relying on a per-second engine signal -- keeps all the fast-changing
timer reads on the GUI thread and off the worker thread.
"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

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


class CompactTimingPanel(QWidget):
    """The same timing snapshot as TimingPanel, as two lines of plain text.

    Built for the Control Center, where timing now lives at the foot of the Job
    Queue rather than in a box of its own. It carries every value the full
    panel does -- nothing was dropped in condensing it -- but as running text
    on two lines instead of a labelled grid:

        Running: <job> - <step>
        session 12:04  |  job 03:20 (~01:10 to go)  |  step 00:42 (~00:18 to go)

    WHY A SEPARATE CLASS rather than a "compact" flag on TimingPanel: that
    class is a QGroupBox, and a flag would have to suppress its title, swap its
    grid for a label, and leave half its widgets unused. Two small classes over
    one conditional one. They share _fmt and poll the same snapshot, so they
    cannot disagree about the numbers.

    FIXED HEIGHT, and the text never wraps. This sits in a column whose width
    is locked, and a timing line that grew to two rows when a job name got long
    would shove the Job Queue upward once a second. Long names are elided
    instead (see _elide).
    """

    #: Longest job/step name kept before eliding, in characters.
    _MAX_NAME = 28

    def __init__(self, engine=None, parent=None):
        super().__init__(parent)
        self._engine = engine

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(1)

        self.current_label = QLabel("Idle")
        self.current_label.setStyleSheet(f"font-weight: bold; color: {theme.hint()};")
        self.detail_label = QLabel("session 00:00  |  job 00:00  |  step 00:00")
        self.detail_label.setStyleSheet(f"color: {theme.hint()};")
        for label in (self.current_label, self.detail_label):
            label.setWordWrap(False)
            layout.addWidget(label)

        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh)
        self._timer.start(1000)

    def set_engine(self, engine):
        self._engine = engine

    @classmethod
    def _elide(cls, text):
        text = text or "?"
        return text if len(text) <= cls._MAX_NAME else text[:cls._MAX_NAME - 1] + "\u2026"

    def _refresh(self):
        if self._engine is None:
            return
        snap = self._engine.get_timing_snapshot()
        if snap["running"]:
            job = self._elide(snap.get("job_name"))
            step = self._elide(snap.get("step_name"))
            self.current_label.setText(f"Running: {job} - {step}")
            self.current_label.setStyleSheet(
                f"font-weight: bold; color: {theme.accent()};")
        else:
            self.current_label.setText("Idle")
            self.current_label.setStyleSheet(
                f"font-weight: bold; color: {theme.hint()};")

        self.detail_label.setText(
            f"session {_fmt(snap['session_elapsed'])}"
            f"  |  job {_fmt(snap['job_elapsed'])} (~{_fmt(snap['job_remaining'])} to go)"
            f"  |  step {_fmt(snap['step_elapsed'])} (~{_fmt(snap['step_remaining'])} to go)")
