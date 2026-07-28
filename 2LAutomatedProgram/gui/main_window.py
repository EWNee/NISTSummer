"""MainWindow: assembles the automated 2L chamber GUI as a 4-tab layout.

  - Control Center:     the live-experiment cockpit. Manual Control, Job Queue,
                        Timing, Message Window, Terminal, and the selectable
                        Pressure Monitoring deck -- everything you watch or
                        touch while a run is going, on one screen.
  - Equivalence Sweep:  configure the experiment. The (phi x total pressure)
                        grid generator plus the timing overrides that apply to
                        the jobs it queues. Setting steps=1 on both ranges makes
                        this a single-recipe form.
  - Procedures:         start-of-session and end-of-session sequences, the
                        individual appendices grouped by when you'd use them,
                        and the Relay Map (collapsed) for rig wiring.
  - Ignition Energy:    the condition -> ignition-energy map the sweep reads
                        from, plus a lookup query and manual MIE entry.
  - Lab Notes:          persistent freeform notebook.

WHAT HAPPENED TO THE RECIPE CONFIGURATOR: it's gone. Every experiment now comes
from the Equivalence Sweep (a single condition is just a 1x1 grid), so a second,
manual recipe form was a duplicate entry path that could silently disagree with
the sweep. Its two genuinely useful parts were rehomed rather than deleted --
the timing overrides moved to the Sweep tab (gui/timing_overrides_panel.py) and
the Subprocess Library became the Procedures tab (gui/procedures_panel.py).

Job Queue and Terminal used to be shared between two tabs each, with a
reparenting dance on tab switch. Both now live in Control Center only, so that
machinery is gone too.

The engine runs on its own worker thread; EngineBridge marshals its callbacks
onto the GUI thread. When automation is running, the Manual Control Panel,
Terminal and Relay Map lock; aborting a sub-process unlocks them.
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
from gui.ignition_energy_panel import IgnitionEnergyPanel
from gui.job_queue_panel import JobQueuePanel
from gui.lab_notes_panel import LabNotesPanel
from gui.main_window_support import build_engine_stack
from gui.manual_control_panel import ManualControlPanel
from gui.message_window import MessageWindow
from gui.procedures_panel import ProceduresPanel
from gui.relay_map_panel import RelayMapPanel
from gui.sensor_deck import SensorDeck
from gui.sweep_builder_panel import SweepBuilderPanel
from gui.terminal_panel import TerminalPanel
from gui.timing_overrides_panel import TimingOverridesPanel
from gui.timing_panel import TimingPanel

_TAB_CONTROL_CENTER = 0
_TAB_SWEEP = 1
_TAB_PROCEDURES = 2
_TAB_IGNITION_ENERGY = 3
_TAB_LAB_NOTES = 4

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

        # -- panels --
        self.manual_panel = ManualControlPanel(self.hw, log_fn=self._log)
        self.terminal = TerminalPanel(self.hw)
        self.timing_panel = TimingPanel(self.engine)
        self.message_window = MessageWindow(self.engine)
        self.sensor_deck = SensorDeck(self.hub, dpt=stack.dpt,
                                      dpt_recorder=stack.dpt_recorder)
        self.job_queue = JobQueuePanel(self.engine, stack.timings)

        # One shared TimingOverridesPanel: lives in the Sweep tab, also read by
        # the Procedures tab so Startup/End honour the same overrides.
        self.timing_overrides = TimingOverridesPanel(
            stack.timings, stack.timings_path, log_fn=self._log)

        self.sweep_builder = SweepBuilderPanel(
            self.engine, self.hw, gamma_path=stack.fuels_gamma_path,
            ignition_table=stack.ignition_table,
            timing_panel=self.timing_overrides, log_fn=self._log)

        self.relay_map = RelayMapPanel(self.hw, log_fn=self._log)
        self.relay_map.map_changed.connect(self._on_relay_map_changed)

        self.procedures = ProceduresPanel(
            self.engine, sweep_builder=self.sweep_builder,
            timing_panel=self.timing_overrides, relay_map_panel=self.relay_map,
            log_fn=self._log)

        self.ignition_energy = IgnitionEnergyPanel(
            stack.ignition_table, gamma_table=self.sweep_builder._gamma,
            sweep_builder=self.sweep_builder, engine=self.engine, log_fn=self._log)

        self.lab_notes = LabNotesPanel(_LAB_NOTES_PATH, log_fn=self._log)

        self._build_tabs()
        self._wire_bridge()

        # start background services
        self.sensor_deck.start()
        self.watchdog.start()
        self.engine.start()
        self.job_queue.refresh_queue()

    # -- tabs ------------------------------------------------------------------
    def _build_tabs(self):
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)

        self.tabs.addTab(self._build_control_center_tab(), "Control Center")
        self.tabs.addTab(self._scroll(self.sweep_builder), "Equivalence Sweep")
        self.tabs.addTab(self._scroll(self.procedures), "Procedures")
        self.tabs.addTab(self._scroll(self.ignition_energy), "Ignition Energy")
        self.tabs.addTab(self.lab_notes, "Lab Notes")

        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _build_control_center_tab(self):
        """Three columns: what you touch | what's running | what you watch."""
        page = QWidget()
        root = QHBoxLayout(page)

        left = QVBoxLayout()
        left.addWidget(self._scroll(self.manual_panel))
        root.addLayout(left, stretch=3)

        middle = QVBoxLayout()
        middle.addWidget(self.job_queue, stretch=2)
        middle.addWidget(self.timing_panel)
        middle.addWidget(self.message_window)
        root.addLayout(middle, stretch=2)

        right = QVBoxLayout()
        right.addWidget(self.sensor_deck, stretch=3)
        right.addWidget(self.terminal, stretch=2)
        root.addLayout(right, stretch=2)

        return page

    def _on_tab_changed(self, index):
        # Flush lab notes on every tab switch (no-op if nothing's unsaved) --
        # don't rely solely on the debounce timer for data as easy to lose as
        # handwritten lab findings.
        self.lab_notes.flush()
        if index == _TAB_PROCEDURES:
            # Startup's line-bleed list comes from the sweep; re-read it so the
            # label can't show a valve set the sweep has since moved off.
            self.procedures.refresh()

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
        self.procedures.refresh()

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
        self.sensor_deck.stop()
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
