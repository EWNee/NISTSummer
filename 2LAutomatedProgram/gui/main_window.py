"""MainWindow: assembles the automated 2L chamber GUI.

Layout mirrors the GUI design doc:
  - left column: Manual Control Panel (schematic placeholder) + Terminal
  - middle column: Job Queue + Recipe Builder
  - right column: Timing, Message Window, Pressure Sensors

The engine runs on its own worker thread; EngineBridge marshals its callbacks
onto the GUI thread. When automation is running, the Manual Control Panel and
Terminal lock; aborting a sub-process unlocks them.
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from gui.engine_bridge import EngineBridge
from gui.job_queue_panel import JobQueuePanel
from gui.main_window_support import build_engine_stack
from gui.manual_control_panel import ManualControlPanel
from gui.message_window import MessageWindow
from gui.recipe_builder_panel import RecipeBuilderPanel
from gui.sensor_panels import SensorGroup
from gui.subprocess_library_panel import SubprocessLibraryPanel
from gui.terminal_panel import TerminalPanel
from gui.timing_panel import TimingPanel


class MainWindow(QMainWindow):
    def __init__(self, *, simulate=False):
        super().__init__()
        self.setWindowTitle("2L Chamber — Automated Control"
                            + ("  [SIMULATE]" if simulate else ""))
        self.resize(1600, 950)

        stack = build_engine_stack(simulate=simulate)
        self.hw = stack.hardware
        self.hub = stack.sensor_hub
        self.engine = stack.engine
        self.watchdog = stack.watchdog
        self._backend = stack.relay_backend

        self.bridge = EngineBridge(self.engine)

        # -- panels --
        self.manual_panel = ManualControlPanel(self.hw, log_fn=self._log)
        self.terminal = TerminalPanel(self.hw)
        self.timing_panel = TimingPanel(self.engine)
        self.message_window = MessageWindow(self.engine)
        self.sensor_group = SensorGroup(self.hub)
        self.job_queue = JobQueuePanel(self.engine, stack.timings)
        self.recipe_builder = RecipeBuilderPanel(self.engine, self.hw, log_fn=self._log)
        self.subprocess_library = SubprocessLibraryPanel(
            self.engine, self.recipe_builder, log_fn=self._log)

        self._build_layout()
        self._wire_bridge()

        # start background services
        self.sensor_group.start()
        self.watchdog.start()
        self.engine.start()
        self.job_queue.refresh_queue()

    # -- layout --------------------------------------------------------------
    def _build_layout(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)

        left = QVBoxLayout()
        left.addWidget(self._scroll(self.manual_panel), stretch=3)
        left.addWidget(self.terminal, stretch=2)
        root.addLayout(left, stretch=3)

        middle = QVBoxLayout()
        middle.addWidget(self.job_queue, stretch=2)
        middle.addWidget(self._scroll(self.recipe_builder), stretch=3)
        middle.addWidget(self._scroll(self.subprocess_library), stretch=3)
        root.addLayout(middle, stretch=2)

        right = QVBoxLayout()
        right.addWidget(self.timing_panel)
        right.addWidget(self.message_window)
        right.addWidget(self.sensor_group, stretch=1)
        root.addLayout(right, stretch=2)

    @staticmethod
    def _scroll(widget):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setWidget(widget)
        return area

    # -- engine bridge wiring ------------------------------------------------
    def _wire_bridge(self):
        self.bridge.progress.connect(self.terminal.log)
        self.bridge.error.connect(self.message_window.show_error)
        self.bridge.prompt_user.connect(self.message_window.show_prompt)
        self.bridge.automation_running_changed.connect(self._on_running_changed)
        self.bridge.step_started.connect(self.job_queue.on_step_started)
        self.bridge.step_finished.connect(self.job_queue.on_step_finished)
        self.bridge.queue_changed.connect(self.job_queue.refresh_queue)

    def _on_running_changed(self, running):
        if running:
            self.manual_panel.lock()
            self.terminal.set_commands_enabled(False)
        else:
            self.manual_panel.unlock()
            self.terminal.set_commands_enabled(True)
        self.job_queue.on_running_changed(running)

    def _log(self, message):
        self.terminal.log(message)

    # -- shutdown ------------------------------------------------------------
    def closeEvent(self, event):
        try:
            self.engine.shutdown()
        except Exception:
            pass
        self.sensor_group.stop()
        self.watchdog.stop()
        self._deenergize_all()
        try:
            self._backend.close()
        except Exception:
            pass
        try:
            self.hub.release()
        except Exception:
            pass
        event.accept()

    def _deenergize_all(self):
        """Mirrors control_gui.py's _deenergize_all_relays_sync: skip the rest
        of a relay module once one call to it fails, so an unreachable module
        costs one ~5s socket timeout, not one per relay (up to ~100s for ~20
        actuators otherwise -- this is what made the window appear to hang)."""
        failed_modules = set()
        for c in self.hw.actuators():
            relay_num = getattr(c, "relay_num", None)
            if relay_num is None:
                continue
            module = 1 if relay_num <= 16 else 2
            if module in failed_modules:
                continue
            try:
                c.default()
            except Exception as e:
                self._log(f"{c.label} OFF FAILED on shutdown: {e}")
                failed_modules.add(module)
