"""MainWindow: assembles the automated 2L chamber GUI as a 4-tab layout.

  - Control Center:     the live-experiment cockpit, in three locked columns.
                        LEFT: Job Queue (with condensed timing at its foot)
                        above the compact Pressure Monitoring deck. CENTRE: the
                        Manual Control Panel, drawn as the rig's P&ID, with the
                        ignition controls pinned top-left. RIGHT: Message
                        Window and Terminal. Column proportions are fixed by
                        stretch factor, so nothing reflows as content updates.
  - Equivalence Sweep:  configure the experiment. The (phi x total pressure)
                        grid generator plus the timing overrides that apply to
                        the jobs it queues. Setting steps=1 on both ranges makes
                        this a single-recipe form.
  - Procedures:         start-of-session and end-of-session sequences, the
                        individual appendices grouped by when you'd use them,
                        and the Relay Map (collapsed) for rig wiring.
  - Fill Testing:       tune and compare GCV fill-control schemes against a
                        live SPT trace; see gui/fill_test_panel.py.
  - Manual Ignition:    the ignition group of the Manual Control Panel (HVPS,
                        DPT, IGT_IGB) plus charge-voltage control -- set a
                        target, flick HVPS, flick IGT_IGB to fire. See
                        gui/ignition_voltage_panel.py and
                        hardware/hvps_ignition_stub.py.
  - Ignition Energy:    the condition -> ignition-energy map the sweep reads
                        from, plus a lookup query and manual MIE entry.
  - Lab Notes:          persistent freeform notebook.
  - Mixing Volume:      measure the mixing line's dead volume relative to the
                        chamber (fill, mix, compare) and persist the overfill
                        factor a future fill scheme will use; see
                        gui/mixing_volume_panel.py.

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
    QLabel,
    QMainWindow,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from gui.engine_bridge import EngineBridge
from gui.fill_test_chart import FillTestChart
from gui.fill_test_panel import FillTestPanel
from gui import actuation
from gui.gcv_manual_control_panel import GcvManualControlPanel
from gui.ignition_energy_panel import IgnitionEnergyPanel
from gui.ignition_voltage_panel import IgnitionVoltagePanel
from gui.job_queue_panel import JobQueuePanel
from gui.lab_notes_panel import LabNotesPanel
from gui.main_window_support import build_engine_stack
from gui.manual_control_panel import ManualControlPanel
from gui.schematic_control_panel import SchematicControlPanel
from gui.message_window import MessageWindow
from gui.mixing_volume_chart import MixingVolumeChart
from gui.mixing_volume_panel import MixingVolumePanel
from gui.procedures_panel import ProceduresPanel
from gui.relay_map_panel import RelayMapPanel
from gui.sensor_deck import SensorDeck
from gui.sweep_builder_panel import SweepBuilderPanel
from gui.terminal_panel import TerminalPanel
from gui.timing_overrides_panel import TimingOverridesPanel
from gui.timing_panel import CompactTimingPanel
from gui import theme

_TAB_CONTROL_CENTER = 0
_TAB_SWEEP = 1
_TAB_PROCEDURES = 2
_TAB_FILL_TESTING = 3
_TAB_MANUAL_IGNITION = 4
_TAB_IGNITION_ENERGY = 5
_TAB_LAB_NOTES = 6
_TAB_MIXING_VOLUME = 7

_ROOT = Path(__file__).resolve().parent.parent
_LAB_NOTES_PATH = _ROOT / "lab_notes.md"


class MainWindow(QMainWindow):
    def __init__(self, *, simulate=False):
        super().__init__()
        self.simulate = simulate
        self.setWindowTitle("2L Chamber — Automated Control"
                            + ("  [SIMULATE]" if simulate else ""))
        self.resize(1600, 950)

        stack = build_engine_stack(simulate=simulate)
        self.hw = stack.hardware
        self.hub = stack.sensor_hub
        self.engine = stack.engine
        self.watchdog = stack.watchdog
        self.ignition = stack.ignition
        self._backend = stack.relay_backend

        self.bridge = EngineBridge(self.engine)

        # ONE actuation state machine for every manual surface in the window.
        #
        # The four manual panels below are four VIEWS of one rig, and the thing
        # they show -- "what is this valve doing, and how sure are we" -- is a
        # property of the rig, not of the tab you happen to be looking at. Each
        # panel used to build its own controller, so each kept a private
        # _busy/_unreachable set: a valve whose write went unacknowledged
        # latched solid-yellow "position unconfirmed" on the schematic while
        # the Fill Testing grid, having never issued that write, went on
        # showing it plain green. Two surfaces disagreeing about whether a
        # valve's position is known is precisely the misreading the UNREACHABLE
        # state exists to prevent (see gui/actuation.py), and it is worse than
        # either answer alone, because whichever tab the operator happens to be
        # on reads as authoritative.
        #
        # Sharing it also makes the lock honest: _refresh_hw_lock_ui locks all
        # four, and with one controller that is one flag rather than four that
        # could drift apart.
        self.actuation = actuation.ActuationController(
            self.hw, log_fn=self._log, parent=self, ignition=self.ignition)

        # -- panels --
        # The Control Center's manual surface is the P&ID itself. It covers the
        # 23 relay-backed PLUMBING components and nothing else, because the
        # drawing is plumbing -- so the ignition strip (HVPS / IGT_IGB, which
        # have no symbol on a P&ID and would otherwise stop being reachable
        # from this tab) is handed to it as a corner widget and pinned to its
        # top-left. Built first because the schematic takes it as an argument.
        # Both are locked together in _refresh_hw_lock_ui. The Fill Testing and
        # Manual Ignition tabs keep their own grouped-button instances.
        self.manual_panel_cc_ignition = ManualControlPanel(
            self.hw, log_fn=self._log, ignition=self.ignition, groups=["ignition"],
            chrome=False, controller=self.actuation)
        self.manual_panel = SchematicControlPanel(
            self.hw, log_fn=self._log, ignition=self.ignition,
            controller=self.actuation,
            corner_widget=self.manual_panel_cc_ignition)
        self.terminal = TerminalPanel(self.hw)
        self.timing_panel = CompactTimingPanel(self.engine)
        self.message_window = MessageWindow(self.engine)
        self.sensor_deck = SensorDeck(self.hub, dpt=stack.dpt,
                                      dpt_recorder=stack.dpt_recorder, compact=True)
        # Timing lives at the foot of the queue: what is queued and how long
        # it has been running are one question, not two panels.
        self.job_queue = JobQueuePanel(self.engine, stack.timings,
                                      footer_widget=self.timing_panel)
        self.gcv_duty = GcvManualControlPanel(self.hw, self.engine, log_fn=self._log)
        self.gcv_duty.running_changed.connect(self._on_gcv_duty_running_changed)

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

        # A second Manual Control Panel instance for the Fill Testing tab --
        # NOT a reparent of self.manual_panel. A Qt widget can only live in one
        # layout, which is exactly why Job Queue/Terminal used to be shared
        # with a reparenting dance and no longer are (see the module
        # docstring); a second instance sidesteps that entirely. This is safe
        # to duplicate where SensorDeck would NOT be: its 250ms poll only
        # re-reads already-loaded Python attributes (is_elevated/state_label),
        # never touches the relay backend, so two instances cost nothing beyond
        # a second small QTimer -- unlike SensorDeck, which does real serial/
        # camera I/O per gauge and was deliberately made single-instance for
        # that reason.
        self.manual_panel_fill = ManualControlPanel(self.hw, log_fn=self._log,
                                                    ignition=self.ignition,
                                                    controller=self.actuation)

        # A third instance, scoped to just the "ignition" group, for the
        # Manual Ignition tab -- same reasoning as manual_panel_fill above.
        self.manual_panel_ignition = ManualControlPanel(
            self.hw, log_fn=self._log, ignition=self.ignition, groups=["ignition"],
            controller=self.actuation)
        self.ignition_voltage_panel = IgnitionVoltagePanel(self.ignition, log_fn=self._log)

        self.fill_test = FillTestPanel(self.hw, self.engine, simulate=self.simulate,
                                       log_fn=self._log)
        self.fill_test_chart = FillTestChart()
        self.fill_test.run_started.connect(
            lambda target, tol: self.fill_test_chart.start_run(
                target_torr=target, tolerance_torr=tol))
        self.fill_test.sample_ready.connect(
            lambda s: self.fill_test_chart.add_sample(s.t, s.pressure, s.duty))
        self.fill_test.gcv_state_changed.connect(self.fill_test_chart.add_gcv_event)
        # Fires between control-period samples on real hardware (see
        # FillTestRunner's pressure_sample_fn), so the SPT trace updates at
        # the sensor's own re-read cadence instead of only when the
        # controller recomputes duty.
        self.fill_test.pressure_sample_ready.connect(self.fill_test_chart.add_pressure_reading)
        self.fill_test.run_finished.connect(lambda _r: self.fill_test_chart.flush_now())
        # The panel needs the chart to SAVE it alongside the run's
        # parameters -- a trace is uninterpretable without the settings
        # that produced it. The chart stays owned here; the panel only
        # borrows its figure at save time.
        self.fill_test.attach_chart(self.fill_test_chart)
        self.fill_test.running_changed.connect(self._on_fill_test_running_changed)

        self.lab_notes = LabNotesPanel(_LAB_NOTES_PATH, log_fn=self._log)

        # Its result summary goes into the same lab notebook a human would
        # write it in, THROUGH the panel (see LabNotesPanel.append_entry -- the
        # panel rewrites the whole file on save, so appending to the file
        # directly would be overwritten).
        self.mixing_volume = MixingVolumePanel(self.hw, self.engine,
                                               simulate=self.simulate,
                                               log_fn=self._log)
        self.mixing_volume_chart = MixingVolumeChart()
        # Same arrangement as the Fill Testing tab: the chart is owned here and
        # the panel borrows its figure to save the run alongside its settings.
        self.mixing_volume.attach_chart(self.mixing_volume_chart)
        self.mixing_volume.note_ready.connect(self.lab_notes.append_entry)
        self.mixing_volume.running_changed.connect(self._on_mixing_volume_running_changed)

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
        self.tabs.addTab(self._build_fill_test_tab(), "Fill Testing")
        self.tabs.addTab(self._build_manual_ignition_tab(), "Manual Ignition")
        # NOT wrapped in a scroll area: inside one, the panel is sized to its
        # minimum rather than to the viewport, so the plot's stretch factor
        # stops meaning anything and the figure ends up tiny. This tab manages
        # its own vertical space instead.
        self.tabs.addTab(self.ignition_energy, "Ignition Energy")
        self.tabs.addTab(self.lab_notes, "Lab Notes")
        mixing_tab = QWidget()
        mixing_row = QHBoxLayout(mixing_tab)
        mixing_row.addWidget(self._scroll(self.mixing_volume), stretch=3)
        mixing_row.addWidget(self.mixing_volume_chart, stretch=2)
        self.tabs.addTab(mixing_tab, "Mixing Volume")

        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _build_control_center_tab(self):
        """What's running | what you touch | what it's telling you.

        The schematic sits in the CENTRE because it is what the operator looks
        at and reaches for; the queue and the gauges flank it on the left, and
        the two text surfaces (messages, terminal) on the right.

        EVERY PROPORTION HERE IS LOCKED. Each column is sized purely by its
        stretch factor -- see _lock_size -- so nothing shifts when the queue
        gains a row, a gauge reading changes width, or the terminal logs a long
        line. On a live rig a panel that reflows under you is a panel you can
        misclick, and the schematic in particular must not resize while an
        operator is reaching for a valve. The layout still scales with the
        window, so a different monitor just makes everything proportionally
        bigger.
        """
        page = QWidget()
        root = QHBoxLayout(page)

        left = self._column([(self.job_queue, 3), (self.sensor_deck, 2)])
        # NOT wrapped in self._scroll(): the schematic is a QGraphicsView that
        # fits itself to its viewport. Inside a scroll area it would be sized
        # to its minimum instead and end up a sliver.
        centre = self._column([(self.manual_panel, 1)])
        right = self._column([(self.message_window, 2), (self.terminal, 3)])

        root.addWidget(left, stretch=3)
        root.addWidget(centre, stretch=6)
        root.addWidget(right, stretch=3)
        return page

    @staticmethod
    def _lock_size(widget):
        """Make a widget's size depend on its layout share ALONE, never on what
        is inside it.

        QSizePolicy.Ignored tells Qt to disregard the widget's sizeHint, so a
        QTreeWidget that just gained rows, or a label whose text got longer,
        cannot push its neighbours around. Without this, stretch factors only
        divide the space LEFT OVER after every sizeHint is honoured, which is
        why panels drift as their contents update.
        """
        widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        return widget

    def _column(self, weighted_widgets):
        """A vertical column whose split is fixed by stretch factors only."""
        holder = QWidget()
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        for widget, stretch in weighted_widgets:
            layout.addWidget(self._lock_size(widget), stretch=stretch)
        return self._lock_size(holder)

    def _build_manual_ignition_tab(self):
        """Manual Control (ignition group only) + charge-voltage control.

        Flicking IGT_IGB here goes through IgnitionSystem.energize_relay()/
        de_energize_relay() (see gui/manual_control_panel.py), exactly like an
        automated trigger() -- if a DPT recorder is available (Pressure
        Monitoring deck, Control Center tab), energizing it arms the capture
        and waits the same 15 ms head start before the relay actually
        energizes. See hardware/hvps_ignition_stub.py."""
        page = QWidget()
        root = QHBoxLayout(page)

        left = QVBoxLayout()
        left.addWidget(self._scroll(self.manual_panel_ignition))
        root.addLayout(left, stretch=3)

        right = QVBoxLayout()
        right.addWidget(self.ignition_voltage_panel)
        note = QLabel(
            "Energizing IGT_IGB discharges the capacitor bank (the spark). If "
            "a DPT recorder is available, sampling begins 15 ms before the "
            "relay energizes -- same as an automated shot. Watch the DPT tile "
            "on the Pressure Monitoring deck (Control Center tab) for the "
            "live trace/capture status.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {theme.hint()}; font-style: italic;")
        right.addWidget(note)
        right.addStretch(1)
        root.addLayout(right, stretch=2)

        return page

    def _build_fill_test_tab(self):
        """Manual Control | fill-test config | live SPT-vs-target chart.

        No Job Queue and no Sensor Deck here: this tab's whole point is a
        single closed-loop test, and the chart already shows the one gauge
        that matters (SPT) at full resolution -- a second, independently
        polling gauge panel would just contend with the same physical gauge
        for no benefit."""
        page = QWidget()
        root = QHBoxLayout(page)

        left = QVBoxLayout()
        left.addWidget(self._scroll(self.manual_panel_fill), stretch=3)
        # GCV Manual Control lives here rather than in the Control Center: it
        # is a closed-loop GCV tool, which is what this whole tab is for, and
        # it belongs with the other direct-actuation controls.
        left.addWidget(self.gcv_duty, stretch=2)
        root.addLayout(left, stretch=3)

        middle = QVBoxLayout()
        middle.addWidget(self._scroll(self.fill_test))
        root.addLayout(middle, stretch=3)

        right = QVBoxLayout()
        right.addWidget(self.fill_test_chart)
        root.addLayout(right, stretch=4)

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
        self.bridge.automation_running_changed.connect(self.fill_test.on_engine_running_changed)
        self.bridge.automation_running_changed.connect(
            self.mixing_volume.on_engine_running_changed)
        self.bridge.automation_running_changed.connect(self.gcv_duty.on_engine_running_changed)
        self.bridge.step_started.connect(self.job_queue.on_step_started)
        # All three are readouts for their own queued job: step_started lets
        # each one show live progress without the operator having to watch
        # the Job Queue panel instead.
        self.bridge.step_started.connect(self.fill_test.on_engine_step_started)
        self.bridge.step_started.connect(
            self.mixing_volume.on_engine_step_started)
        self.bridge.step_started.connect(self.gcv_duty.on_engine_step_started)
        self.bridge.step_finished.connect(self.job_queue.on_step_finished)
        self.bridge.queue_changed.connect(self.job_queue.refresh_queue)
        self.bridge.queue_halted_changed.connect(self.job_queue.on_queue_halted_changed)

    def _on_running_changed(self, running):
        self._refresh_hw_lock_ui()
        self.job_queue.on_running_changed(running)

    def _on_fill_test_running_changed(self, _running):
        self._refresh_hw_lock_ui()

    def _on_mixing_volume_running_changed(self, _running):
        self._refresh_hw_lock_ui()

    def _on_gcv_duty_running_changed(self, _running):
        self._refresh_hw_lock_ui()

    def _refresh_hw_lock_ui(self):
        """Single source of truth for who currently holds the hardware:
        queued automation (self.engine), the Fill Testing tab and the GCV
        Manual Control panel all actuate the same relays from their own
        thread (see hardware.registry.Hardware.actuation_lock), and any one
        of them running must lock the same UI -- recomputing from all three
        flags every time any of them changes means they can never race each
        other into disagreeing about the lock state."""
        automation_busy = (self.engine.is_running or self.fill_test.is_running
                           or self.mixing_volume.is_running)
        busy = automation_busy or self.gcv_duty.is_running
        reason = ("GCV manual pulse test running" if self.gcv_duty.pulse_test_running else
                  "automation running" if self.engine.is_running else
                  "fill test running" if self.fill_test.is_running else
                  "mixing volume test running" if self.mixing_volume.is_running else
                  "GCV manual control running")
        for panel in (self.manual_panel, self.manual_panel_cc_ignition,
                     self.manual_panel_fill, self.manual_panel_ignition,
                     self.ignition_voltage_panel):
            panel.lock(reason=reason) if busy else panel.unlock()
        self.terminal.set_commands_enabled(not busy)
        # Never let a relay be reassigned out from under a running step.
        self.relay_map.set_locked(busy)
        # Only automation/fill-test lock GCV Duty out -- if it's the one
        # currently running, its own Start/Stop already reflect that.
        self.gcv_duty.set_start_enabled(not automation_busy)

    def _on_relay_map_changed(self):
        """Roles drive which valves the Equivalence Sweep offers, so rebuild its
        fuel rows. The Manual Control Panel needs nothing: it renders component
        labels and states, not relay numbers, and actuation goes through the
        component object whose relay_num was just updated in place."""
        self.sweep_builder.refresh_valves()
        self.procedures.refresh()
        self.fill_test.refresh_gas_valves()
        self.mixing_volume.refresh_gas_valves()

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
        actuators otherwise -- this is what made the window appear to hang).

        Also forces skip_waits on the shared engine ctx for the duration: AC.
        default()/elevate() block on the motor-ball travel-time sleep
        (motor_valve_close_sec, 15s each), and with ~16 such valves on the rig
        that's minutes of the GUI thread sleeping on shutdown for a wait whose
        whole purpose -- not moving on to the next step before the valve has
        physically settled -- doesn't matter once there is no next step."""
        prior_skip_waits = self.engine.ctx.skip_waits
        self.engine.ctx.skip_waits = True
        failed_modules = set()
        try:
            self._deenergize_all_relays(failed_modules)
        finally:
            self.engine.ctx.skip_waits = prior_skip_waits

    def _deenergize_all_relays(self, failed_modules):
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
