"""Message Window: always-visible operator prompts and errors.

Renders two kinds of engine messages:
  - prompts  (human-facing procedure steps): shown with an "I've done this"
             button that sets the worker thread's ack event.
  - errors   (default-state failures, step errors): shown with Resume / Abort
             buttons wired to the engine's resume()/abort_current_subprocess().

Prompts queue up (one active at a time) so a burst of prompts is handled in
order without losing any.
"""

from __future__ import annotations

from collections import deque

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from gui import theme


class MessageWindow(QGroupBox):
    _prompt_signal = Signal(str, object)   # (message, ack_event)
    _error_signal = Signal(str)

    def __init__(self, engine=None, parent=None):
        super().__init__("Message Window", parent)
        self._engine = engine
        self._prompt_queue = deque()
        self._active_ack = None

        self._prompt_signal.connect(self._enqueue_prompt)
        self._error_signal.connect(self._show_error)

        layout = QVBoxLayout(self)
        self.message_label = QLabel("No messages.")
        self.message_label.setWordWrap(True)
        self.message_label.setStyleSheet("font-size: 14px;")
        self.message_label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.message_label.setMinimumHeight(60)
        layout.addWidget(self.message_label)

        btn_row = QHBoxLayout()
        self.ack_btn = QPushButton("I've done this")
        self.ack_btn.clicked.connect(self._acknowledge)
        self.ack_btn.setVisible(False)
        btn_row.addWidget(self.ack_btn)

        self.resume_btn = QPushButton("Resume")
        self.resume_btn.clicked.connect(self._resume)
        self.resume_btn.setVisible(False)
        btn_row.addWidget(self.resume_btn)

        self.abort_btn = QPushButton("Abort Sub-process")
        self.abort_btn.clicked.connect(self._abort)
        self.abort_btn.setVisible(False)
        btn_row.addWidget(self.abort_btn)
        layout.addLayout(btn_row)

    def set_engine(self, engine):
        self._engine = engine

    # -- inbound (called from engine callbacks, any thread) ------------------
    def show_prompt(self, message, ack_event):
        self._prompt_signal.emit(message, ack_event)

    def show_error(self, message):
        self._error_signal.emit(message)

    # -- prompt handling -----------------------------------------------------
    @Slot(str, object)
    def _enqueue_prompt(self, message, ack_event):
        self._prompt_queue.append((message, ack_event))
        if self._active_ack is None:
            self._next_prompt()

    def _next_prompt(self):
        if not self._prompt_queue:
            self._active_ack = None
            self.ack_btn.setVisible(False)
            self.message_label.setText("No messages.")
            self.message_label.setStyleSheet(f"font-size: 14px; color: {theme.hint()};")
            return
        message, ack_event = self._prompt_queue.popleft()
        self._active_ack = ack_event
        self.message_label.setText(f"ACTION REQUIRED:\n{message}")
        self.message_label.setStyleSheet(f"font-size: 14px; color: {theme.warning()}; font-weight: bold;")
        self.ack_btn.setVisible(True)
        self.resume_btn.setVisible(False)
        self.abort_btn.setVisible(False)

    def _acknowledge(self):
        if self._active_ack is not None:
            self._active_ack.set()
            self._active_ack = None
        self._next_prompt()

    # -- error handling ------------------------------------------------------
    @Slot(str)
    def _show_error(self, message):
        self.message_label.setText(f"ERROR:\n{message}")
        self.message_label.setStyleSheet(f"font-size: 14px; color: {theme.error()}; font-weight: bold;")
        self.ack_btn.setVisible(False)
        self.resume_btn.setVisible(True)
        self.abort_btn.setVisible(True)

    def _resume(self):
        if self._engine is not None:
            self._engine.resume()
        self.resume_btn.setVisible(False)
        self.abort_btn.setVisible(False)
        self._next_prompt()

    def _abort(self):
        if self._engine is not None:
            self._engine.abort_current_subprocess()
        self.resume_btn.setVisible(False)
        self.abort_btn.setVisible(False)
        self.message_label.setText("Sub-process aborted.")
        self.message_label.setStyleSheet(f"font-size: 14px; color: {theme.error()};")
