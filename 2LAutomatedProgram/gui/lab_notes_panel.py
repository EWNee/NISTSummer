"""Lab Notes: a persistent freeform notebook tab -- recipes, minimum-ignition
test findings, anything worth writing down. Plain text, saved to
2LAutomatedProgram/lab_notes.md so it survives across app runs/restarts.

Autosaves a couple seconds after the last edit (debounced, so it isn't
hammering disk on every keystroke), and MainWindow also flushes it
unconditionally on tab-switch-away and app close -- lab data shouldn't be lost
to a forgotten save button.
"""

from __future__ import annotations

import datetime
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from gui import theme

_AUTOSAVE_DELAY_MS = 2000


class LabNotesPanel(QGroupBox):
    def __init__(self, notes_path: Path, log_fn=None, parent=None):
        super().__init__("Lab Notes", parent)
        self._path = notes_path
        self._log = log_fn or (lambda m: None)
        self._dirty = False

        root = QVBoxLayout(self)

        header = QHBoxLayout()
        hint = QLabel("Freeform notes -- recipes, minimum-ignition findings, anything "
                      f"worth recording. Autosaves to {notes_path.name}.")
        hint.setStyleSheet(f"color: {theme.hint()};")
        hint.setWordWrap(True)
        header.addWidget(hint, stretch=1)

        self.timestamp_btn = QPushButton("Insert Timestamp")
        self.timestamp_btn.clicked.connect(self._insert_timestamp)
        header.addWidget(self.timestamp_btn)

        self.save_btn = QPushButton("Save Now")
        self.save_btn.clicked.connect(self.save)
        header.addWidget(self.save_btn)
        root.addLayout(header)

        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText(
            "e.g.\n## 2026-07-22 14:35\nMinimum ignition energy trial: 8 kV / 2 uF sparked "
            "reliably (3/3); 6 kV / 2 uF failed to ignite (0/3)...")
        root.addWidget(self.editor)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet(f"color: {theme.hint()};")
        root.addWidget(self.status_label)

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.timeout.connect(self.save)

        self._load()
        self.editor.textChanged.connect(self._on_text_changed)

    # -- load / insert ---------------------------------------------------------
    def _load(self):
        if self._path.exists():
            try:
                text = self._path.read_text(encoding="utf-8")
            except OSError as e:
                self._log(f"Could not load lab notes: {e}")
                text = None
            if text is not None:
                self.editor.setPlainText(text)
                self.status_label.setText(f"Loaded from {self._path.name}")
        self._dirty = False

    def _insert_timestamp(self):
        stamp = datetime.datetime.now().strftime("## %Y-%m-%d %H:%M")
        cursor = self.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.editor.setTextCursor(cursor)
        prefix = "\n" if self.editor.toPlainText() else ""
        self.editor.insertPlainText(f"{prefix}\n{stamp}\n")

    def append_entry(self, text: str):
        """Append a block another tab produced (e.g. a Mixing Volume result) to
        the end of the notes, and save it immediately.

        It goes through the EDITOR rather than straight to lab_notes.md on
        purpose: this panel holds the file's contents in memory and rewrites
        the whole file on save, so anything appended behind its back would be
        silently overwritten by the next autosave. Immediate flush (rather than
        waiting out the debounce) because a measurement summary is exactly the
        kind of data that shouldn't depend on the app closing cleanly."""
        if not text:
            return
        cursor = self.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.editor.setTextCursor(cursor)
        prefix = "\n\n" if self.editor.toPlainText().strip() else ""
        self.editor.insertPlainText(f"{prefix}{text}\n")
        self.flush()

    # -- save --------------------------------------------------------------
    def _on_text_changed(self):
        self._dirty = True
        self.status_label.setText("Unsaved changes...")
        self.status_label.setStyleSheet(f"color: {theme.warning()};")
        self._autosave_timer.start(_AUTOSAVE_DELAY_MS)

    def save(self):
        if not self._dirty:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(self.editor.toPlainText(), encoding="utf-8")
        except OSError as e:
            self.status_label.setText(f"Save FAILED: {e}")
            self.status_label.setStyleSheet(f"color: {theme.error()};")
            self._log(f"Lab notes save failed: {e}")
            return
        self._dirty = False
        now = datetime.datetime.now().strftime("%H:%M:%S")
        self.status_label.setText(f"Saved at {now}")
        self.status_label.setStyleSheet(f"color: {theme.success()};")

    def flush(self):
        """Cancel any pending debounced autosave and save immediately."""
        self._autosave_timer.stop()
        self.save()
