"""MainWindow: assembles the automated 2L chamber GUI as a 7-tab layout.

Tabs (per the GUI design doc):
  - Control Center:      Manual Control Panel, Job Queue, Timing, Message
                          Window, Terminal, a single selectable pressure readout.
  - Recipe Configurator:  Job Queue, Subprocess Library, Recipe Builder.
  - Equivalence Sweep:    2D (phi x total pressure) test-condition generator
                          (see gui/sweep_builder_panel.py).
  - Sensors:              every live sensor readout.
  - Relay Map:            component -> relay / role assignment, defaulting to
                          ProcedureV3 Table 1 (see gui/relay_map_panel.py).
  - Terminal:             a large view of the Terminal.
  - Lab Notes:            persistent freeform notebook (see gui/lab_notes_panel.py).

Job Queue and Terminal each appear on two tabs. Since a Qt widget can only
live in one layout at a time, they're not duplicated -- each tab page has a
placeholder layout ("slot"), and _activate_tab() reparents the single shared
widget into whichever slot the newly-selected tab needs it in. Their internal
state (log text, tree contents, background timers) is untouched by this move.

The engine runs on its own worker thread; EngineBridge marshals its callbacks
onto the GUI thread. When automation is running, the Manual Control Panel and
Terminal lock; aborting a sub-process unlocks them.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gui.engine_bridge import EngineBridge
from gui.job_queue_panel import JobQueuePanel
from gui.lab_notes_panel import LabNotesPanel
from gui.main_window_support import build_engine_stack
from gui.manual_control_panel import ManualControlPanel
from gui.message_window import MessageWindow
from gui.recipe_builder_panel import RecipeBuilderPanel
from gui.relay_map_panel import RelayMapPanel
from gui.sensor_panels import SensorGroup, SingleSensorReadout
from gui.subprocess_library_panel import SubprocessLibraryPanel
from gui.sweep_builder_panel import SweepBuilderPanel
from gui.terminal_panel import TerminalPanel
from gui.timing_panel import TimingPanel

_TAB_CONTROL_CENTER = 0
_TAB_RECIPE_CONFIGURATOR = 1
_TAB_SWEEP = 2
_TAB_SENSORS = 3
_TAB_RELAY_MAP = 4
_TAB_TERMINAL = 5
_TAB_LAB_NOTES = 6

_ROOT = Path(__file__).resolve().parent.parent
_LAB_NOTES_PATH = _ROOT / "lab_notes.md"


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

        # -- shared singleton panels (each lives in exactly one tab at a time) --
        self.manual_panel = ManualControlPanel(self.hw, log_fn=self._log)
        self.terminal = TerminalPanel(self.hw)
        self.timing_panel = TimingPanel(self.engine)
        self.message_window = MessageWindow(self.engine)
        self.sensor_group = SensorGroup(self.hub, dpt=stack.dpt,
                                        dpt_recorder=stack.dpt_recorder)
        self.single_sensor = SingleSensorReadout(self.hub)
        self.job_queue = JobQueuePanel(self.engine, stack.timings)
        self.recipe_builder = RecipeBuilderPanel(self.engine, self.hw, stack.timings,
                                                 stack.timings_path, log_fn=self._log)
        self.subprocess_library = SubprocessLibraryPanel(
            self.engine, self.recipe_builder, log_fn=self._log)
        self.sweep_builder = SweepBuilderPanel(
            self.engine, self.hw, gamma_path=stack.fuels_gamma_path,
            ignition_table=stack.ignition_table, log_fn=self._log)
        self.lab_notes = LabNotesPanel(_LAB_NOTES_PATH, log_fn=self._log)
        self.relay_map = RelayMapPanel(self.hw, log_fn=self._log)
        # Remapping roles changes which valves the recipe/sweep panels offer.
        self.relay_map.map_changed.connect(self._on_relay_map_changed)

        self._build_tabs()
        self._wire_bridge()

        # start background services
        self.sensor_group.start()
        self.single_sensor.start()
        self.watchdog.start()
        self.engine.start()
        self.job_queue.refresh_queue()

    # -- tabs ------------------------------------------------------------------
    def _build_tabs(self):
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        # Placeholder layouts that Job Queue / Terminal get moved into on
        # activation -- see _activate_tab().
        self._cc_job_queue_slot = QVBoxLayout()
        self._cc_terminal_slot = QVBoxLayout()
        self._rc_job_queue_slot = QVBoxLayout()
        self._term_terminal_slot = QVBoxLayout()

        self.tabs.addTab(self._build_control_center_tab(), "Control Center")
        self.tabs.addTab(self._build_recipe_configurator_tab(), "Recipe Configurator")
        self.tabs.addTab(self._scroll(self.sweep_builder), "Equivalence Sweep")
        self.tabs.addTab(self._build_sensors_tab(), "Sensors")
        self.tabs.addTab(self._scroll(self.relay_map), "Relay Map")
        self.tabs.addTab(self._build_terminal_tab(), "Terminal")
        self.tabs.addTab(self.lab_notes, "Lab Notes")

        self.tabs.currentChanged.connect(self._activate_tab)
        self._activate_tab(self.tabs.currentIndex())

    def _build_control_center_tab(self):
        page = QWidget()
        root = QHBoxLayout(page)

        left = QVBoxLayout()
        left.addWidget(self._scroll(self.manual_panel))
        root.addLayout(left, stretch=3)

        middle = QVBoxLayout()
        middle.addLayout(self._cc_job_queue_slot, stretch=2)
        middle.addWidget(self.timing_panel)
        middle.addWidget(self.message_window)
        root.addLayout(middle, stretch=2)

        right = QVBoxLayout()
        right.addLayout(self._cc_terminal_slot, stretch=2)
        right.addWidget(self.single_sensor)
        root.addLayout(right, stretch=2)

        return page

    def _build_recipe_configurator_tab(self):
        page = QWidget()
        root = QHBoxLayout(page)

        left = QVBoxLayout()
        left.addLayout(self._rc_job_queue_slot)
        root.addLayout(left, stretch=2)

        middle = QVBoxLayout()
        middle.addWidget(self._scroll(self.subprocess_library))
        root.addLayout(middle, stretch=2)

        right = QVBoxLayout()
        right.addWidget(self._scroll(self.recipe_builder))
        root.addLayout(right, stretch=2)

        return page

    def _build_sensors_tab(self):
        return self._scroll(self.sensor_group)

    def _build_terminal_tab(self):
        page = QWidget()
        root = QVBoxLayout(page)
        root.addLayout(self._term_terminal_slot)
        return page

    def _activate_tab(self, index):
        """Reparent Job Queue / Terminal into whichever tab needs them.
        Defaults both to their Control Center slot, since that's their home
        tab whenever the newly-active tab doesn't specifically need them."""
        # Flush lab notes on every tab switch (no-op if nothing's unsaved) --
        # don't rely solely on the debounce timer for data as easy to lose as
        # handwritten lab findings.
        self.lab_notes.flush()

        job_queue_target = (self._rc_job_queue_slot if index == _TAB_RECIPE_CONFIGURATOR
                            else self._cc_job_queue_slot)
        self._move_widget(self.job_queue, job_queue_target)

        terminal_target = (self._term_terminal_slot if index == _TAB_TERMINAL
                           else self._cc_terminal_slot)
        self._move_widget(self.terminal, terminal_target)

    @staticmethod
    def _move_widget(widget, target_layout):
        old_parent = widget.parentWidget()
        if old_parent is not None:
            old_layout = old_parent.layout()
            if old_layout is not None:
                old_layout.removeWidget(widget)
        target_layout.addWidget(widget)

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
        # Never let a relay be reassigned out from under a running step.
        self.relay_map.set_locked(running)

    def _on_relay_map_changed(self):
        """Roles drive which valves the Equivalence Sweep offers, so rebuild its
        fuel rows. The Manual Control Panel needs nothing: it renders component
        labels and states, not relay numbers, and actuation goes through the
        component object whose relay_num was just updated in place."""
        self.sweep_builder.refresh_valves()

    def _log(self, message):
        self.terminal.log(message)

    # -- shutdown ------------------------------------------------------------
    def closeEvent(self, event):
        try:
            self.lab_notes.flush()
        except Exception:
            pass
        try:
            self.engine.shutdown()
        except Exception:
            pass
        self.sensor_group.stop()
        self.single_sensor.stop()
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
