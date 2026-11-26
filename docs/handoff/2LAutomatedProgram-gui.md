# `2LAutomatedProgram/gui/` — Technical Handoff

Audience: a future coding session with zero prior context on this repo. Ground
truth was verified by reading every file in `gui/` (30 files, ~11,600 lines)
plus `procedures/engine.py`, `core/context.py`, `hardware/components.py`,
`hardware/registry.py`, `procedures/jobs.py`, and `config/Automated2L.pnid.json`.
Read `2LAutomatedProgram/README.md` first — it is long, accurate, and this doc
assumes it as background; it is not repeated here except where needed to point
at code.

---

## 1. What this layer is for

`gui/` is a PySide6 desktop GUI on top of a Qt-free procedure engine
(`procedures/engine.py::ProcedureEngine`) and a Qt-free hardware/config layer
(`hardware/`, `core/`, `config/`). The engine and hardware code run identically
headless (`run_headless.py`, `tests_manual/`) or under Qt; `gui/` is purely the
operator-facing skin. The **only** bridge between the engine's worker thread and
Qt is `gui/engine_bridge.py::EngineBridge`.

**Construction order** (`gui/main_window.py::MainWindow.__init__`):
1. `gui/main_window_support.py::build_engine_stack(simulate=)` builds one
   `EngineStack` dataclass: `Hardware`, `SensorHub`, `ProcedureEngine`,
   `WatchdogPulser`, `IgnitionSystem`, the relay backend, `timings` dict +
   path, `fuels_gamma.csv` path, and the shared `IgnitionEnergyTable`. This
   factory is reused by nothing else in `gui/` but is deliberately kept
   separate from `MainWindow` so headless runners/tests can build the same
   stack without Qt.
2. `EngineBridge(self.engine)` wraps the engine's plain-callback lists as Qt
   `Signal`s.
3. **One** `gui/actuation.py::ActuationController` is built
   (`self.actuation`) and threaded through every manual-control-surface
   constructor as `controller=`. This is the single most important
   architectural fact about this layer — see §4.
4. Every panel/tab is constructed (many take `self.hw`, `self.engine`,
   `log_fn=self._log`, and sometimes `controller=self.actuation`).
5. `_build_tabs()` assembles the `QTabWidget` (7 tabs; the module docstring's
   comment about "4-tab layout" is stale — there are 7, see §2).
6. `_wire_bridge()` connects every `EngineBridge` signal to the panel that
   cares about it.
7. Background services start: `sensor_deck.start()`, `watchdog.start()`,
   `engine.start()`, `job_queue.refresh_queue()`.

**Tab count / order** (`_TAB_*` constants, `main_window.py:83-89`): Control
Center(0), Equivalence Sweep(1), Procedures(2), Fill Testing(3), Manual
Ignition(4), Ignition Energy(5), Mixing Volume(6) — 7 tabs, not the 6 the
README's prose count suggests at a glance (README's own tab list matches this;
only the module docstring in `main_window.py` says "4-tab").

**Layout discipline**: the Control Center tab uses `MainWindow._lock_size()` to
set `QSizePolicy.Ignored` on every column widget, so `QHBoxLayout` stretch
factors alone determine sizing — no widget's `sizeHint()` (e.g. a `QTreeWidget`
gaining rows) can push neighbours around. This is deliberate: "a panel that
reflows under you is a panel you can misclick" on a live rig
(`main_window.py:266-281`).

---

## 2. File-by-file breakdown

### Main window & bridge

**`main_window.py`** (520 lines) — `MainWindow(QMainWindow)`. Owns the whole
widget tree, builds the `EngineStack`, owns the single `ActuationController`,
assembles all 7 tabs, wires `EngineBridge` signals to panels, and owns
`_refresh_hw_lock_ui()` — the single place that computes whether **any** of
engine/fill-test/mixing-volume/MFGV-duty is running and locks all four manual
surfaces + Terminal + Relay Map together (`main_window.py:429-454`). Also owns
graceful shutdown (`closeEvent` → `_deenergize_all()`, which de-energizes
every relay-backed actuator with per-module failure isolation so one dead
Modbus module costs one timeout, not one per relay).

**`main_window_support.py`** (133 lines) — `build_engine_stack()` and the
`EngineStack` dataclass. The one place hardware, sensors, DPT, ignition,
watchdog, and the engine are wired together; binds the engine's `RunContext`
into `dpt`/`dpt_recorder`, and loads the shared `IgnitionEnergyTable` from
`config/ignition_energy.json`, attaching a `core.combustion.GammaTable` to it
for reference/derived-fuel classification.

**`engine_bridge.py`** (44 lines) — `EngineBridge(QObject)`. See §3.

### The 8 tabs and their panels

#### Control Center (tab 0) — three-column cockpit, all Control-Center-only widgets

- **`manual_control_panel.py`** (245 lines) — `ManualControlPanel(QGroupBox)`.
  Button-grid view of relay components, one of two *views* on the shared
  `ActuationController` (the other is the schematic). Constructor:
  `__init__(self, hardware, log_fn=None, parent=None, ignition=None,
  groups=None, chrome=True, controller=None)`. `groups=` restricts which
  `components.yaml` groups render (used for `["ignition"]`-only views);
  `chrome=False` strips the outer `QGroupBox` frame/title (used when embedded
  as a corner overlay); `controller=` shares one `ActuationController` across
  instances — if omitted it builds its own. Instantiated **four times** across
  the app (see §4). Talks only to `hardware` + `gui/actuation.py`; imports
  `gui/schematic_layout.py` for `ordered_groups`/`GROUP_TITLES`.
- **`schematic_control_panel.py`** (725 lines) — `SchematicControlPanel`, the
  P&ID-based primary manual surface for Control Center. See §6.
- **`job_queue_panel.py`** (175 lines) — `JobQueuePanel(QGroupBox)`.
  Constructor `__init__(self, engine, timings, parent=None,
  footer_widget=None)`. `main_window.py` passes `footer_widget=self.timing_panel`
  (a `CompactTimingPanel`) so the queue and the elapsed/remaining time read as
  one block. Slots: `refresh_queue()`, `on_step_started(job_name, step_name)`,
  `on_step_finished(job_name, step_name, ok)`, `on_running_changed(running)`,
  `on_queue_halted_changed(halted)`. "Abort Sub-process" calls
  `engine.abort_current_subprocess()` and deliberately does **not** close any
  valve first (ABORT MEANS STOP — see `core/context.py`'s
  `pause_for_actuation` docstring, §9). "Remove selected" maps every selected
  tree row up to its job id and calls `engine.remove_job(job_id)`.
- **`timing_panel.py`** (161 lines) — two classes: `TimingPanel(QGroupBox)`
  (standalone, unused by `main_window.py`) and `CompactTimingPanel(QWidget)`
  (the one actually used, two-line elided text, fixed height so it can't push
  the Job Queue tree). Both poll `engine.get_timing_snapshot()` on a 1 s
  `QTimer` from the GUI thread — deliberately, so fast-changing timer reads
  never touch the worker thread.
- **`message_window.py`** (127 lines) — `MessageWindow(QGroupBox)`. Receives
  engine prompts/errors via two internal signals (`_prompt_signal`,
  `_error_signal`) that any thread may emit into
  (`show_prompt(message, ack_event)`, `show_error(message)`); actual widget
  mutation happens only in `@Slot`-decorated handlers on the GUI thread.
  Prompts queue (a `deque`) one-active-at-a-time. Ack button sets the
  `threading.Event` the engine's worker thread is blocked on
  (`RunContext.prompt`). Error path shows Resume/Abort, wired to
  `engine.resume()` / `engine.abort_current_subprocess()`.
- **`terminal_panel.py`** (145 lines) — `TerminalPanel(QGroupBox)`. Typed
  relay commands (`e<N>`/`d<N>`/`t<N>`/`clr`, regex
  `r"([edt])(\d{1,2})"`), each spawning its own daemon `threading.Thread` and
  reporting back via `_result` signal — actuates hardware components
  **directly** (`.elevate()`/`.default()`), *not* through
  `ActuationController`. `clr` calls `hw.close_many(labels, ...)` so an
  emergency all-off doesn't serialize N motor-ball travel waits.
  `set_commands_enabled(enabled)` is locked in lockstep with the manual
  panels by `main_window._refresh_hw_lock_ui`.
- **`sensor_deck.py`** (484 lines) — `SensorDeck(QGroupBox)` (+ internal
  `_SensorTile`). Constructor `__init__(self, hub, dpt=None,
  dpt_recorder=None, parent=None, compact=False)`. `compact=True` (used in
  Control Center) shrinks tile fonts rather than dropping tiles. **Only
  selected gauges are polled** — `_poll_loop()` (daemon thread, 1 Hz) reads
  only `self.selected()` keys; `_relayout()` destroys (not hides) tiles for
  deselected gauges so a stale value can't reappear. The DPT tile is styled
  differently on purpose: `Δ Torr`, signed value, "relative to zero point"
  subtitle, "zeroed"/"not zeroed — drift-relative" status. **Zero** button
  calls `dpt.zero()` synchronously; **Trigger** button runs
  `recorder.arm()` → `recorder.read_capture()` → `recorder.save_trace(tag="manual")`
  on a background thread (blocks up to `max_capture_sec`) and reports via
  `trigger_done` signal. The poll loop skips DPT entirely while a capture is
  armed (emits `("dpt", "busy")`) since the capture and the slow poll share
  one DAQ channel. Single-instance by design (contrast with
  `ManualControlPanel`, which is cheap to duplicate — SensorDeck does real
  serial/camera I/O per gauge).

#### Equivalence Sweep (tab 1)

- **`sweep_builder_panel.py`** (546 lines) — `SweepBuilderPanel(QGroupBox)`
  (+ internal `_FuelRow`). Constructor `__init__(self, engine, hardware,
  gamma_path=None, ignition_table=None, timing_panel=None, log_fn=None,
  parent=None)`. This is where a (φ × total-pressure) grid becomes queued
  jobs. See §8 for the math call chain. Key methods: `refresh_valves()`
  (rebuild fuel rows after a Relay Map role change, discarding stale
  selections), `configured_valves()` (every supply valve the sweep will dose,
  read live — used by Procedures tab to compute Startup's line-bleed list),
  `first_recipe()` (first previewed grid point as a `RecipeParams`, used by
  Procedures tab's Filling Chamber / Ignition master-phase buttons). Embeds
  the **one shared** `TimingOverridesPanel` instance directly in its layout.
  "Edit Gamma Table…" opens `gamma_table_dialog.GammaTableDialog`.
- **`gamma_table_dialog.py`** (164 lines) — `GammaTableDialog(QDialog)`.
  Constructor `__init__(self, gamma_table, gamma_path, log_fn=None,
  parent=None)`. Editable grid over `config/fuels_gamma.csv`; Save validates
  (unique names, numeric fields, `gamma` required) and writes via
  `core.combustion.write_gamma_csv`.
- **`timing_overrides_panel.py`** (142 lines) — see "shared utilities" below;
  physically lives inside this tab but is instantiated once in
  `main_window.py` and also read by the Procedures tab.

#### Procedures (tab 2)

- **`procedures_panel.py`** (295 lines) — `ProceduresPanel(QWidget)`.
  Constructor `__init__(self, engine, sweep_builder=None, timing_panel=None,
  relay_map_panel=None, log_fn=None, parent=None)`. Groups appendices as
  Start-of-session (`_STARTUP_LETTERS = ["O","N","L","M","A","B"]`),
  End-of-session (`_END_LETTERS = ["P","Q","C","R"]`), and a collapsible
  "Other subprocesses" (remaining appendices + Filling Chamber / Ignition
  master-phase buttons, which borrow `sweep_builder.first_recipe()`). Method
  `refresh()` re-reads the sweep's valve list for the Startup label — called
  on tab switch and from `main_window._on_relay_map_changed`. Per-appendix
  `key=value,key=value` param fields parsed with `gui/kv_parse.py::parse_kv`.
  Embeds `relay_map_panel` inside a collapsible box at the bottom.
- **`relay_map_panel.py`** (410 lines) — `RelayMapPanel(QGroupBox)` (+
  `_RoleCell`). Constructor `__init__(self, hardware, log_fn=None,
  parent=None)`. Signal `map_changed = Signal()`, emitted after a successful
  Save or Reset. Method `set_locked(locked)` disables editing while
  automation runs. "Save & Apply" diffs against `component.procedure_relay` /
  `procedure_roles` / `procedure_valve_type` and writes only the deltas to
  `config/relay_map.yaml` via `core.relay_map.save()`, then applies the
  **full** assignment to the live `hardware` registry (`hw.apply_map(...)`) so
  no restart is needed. "Reset to Procedure Defaults" calls
  `core.relay_map.clear()` (deletes the override file) and reapplies
  `procedure_relay`/`procedure_roles`/`procedure_valve_type` verbatim.
  Duplicate-relay rows turn red (`theme.error()`) and disable Save; an
  overridden-but-valid row turns amber (`theme.warning()`). Role editing
  (`supply`/`fuel`/`oxidizer_o2`/`oxidizer_n2`/`oxidizer_air`) uses
  `core.relay_map.ALL_ROLES`/`SINGLETON_ROLES`. Also owns SPT-gauge selection
  (which physical gauge `hw["SPT"]` reads) via `core.sensor_prefs`, which is
  deliberately **not** reset by "Reset to Procedure Defaults" (that button
  only concerns the ProcedureV3 Table 1 mirror).

#### Fill Testing (tab 3)

- **`fill_test_panel.py`** (729 lines) — `FillTestPanel(QWidget)`.
  Constructor `__init__(self, hw, engine, *, simulate=False, log_fn=None,
  parent=None)`. Signals: `sample_ready(object)` (a `FillSample`),
  `valve_state_changed(float, bool)`, `pressure_sample_ready(float, object)`,
  `run_started(float, float, str)` (target, tolerance, flow valve), `run_finished(object)`
  (`FillTestResult`), `running_changed(bool)`. Methods: `attach_chart(chart)`,
  `on_engine_running_changed(running)`, `on_engine_step_started(job, step)`,
  `refresh_gas_valves()`, `refresh_flow_valves()`, property `is_running`.
  Select HFGV, MFGV or LFGV per test. The **Active fill scheme** box uses
  MFGV tuning; this selection does not change the valve used in Appendix G.
  Runs as a **queued job**, not its own thread — see
  §8.
- **`fill_test_chart.py`** (192 lines) — `FillTestChart(QWidget)`. See §5.
- **`gas_flow_manual_control_panel.py`** (608 lines) — `GasFlowManualControlPanel(QGroupBox)`.
  Constructor `__init__(self, hw, engine, log_fn=None, parent=None)`. Two
  modes: **Duty** (live PWM jog of the selected branch on its own daemon thread, taking
  `hw.actuation_lock` non-blocking) and **Pulse** (an automated
  pulse-characterization sweep, queued through `engine.enqueue_job` via
  `procedures/pulse_characterization_job.py` so it shares the actuation lock
  and abort path with everything else instead of duplicating that logic).
  Signal `running_changed(bool)`; properties `is_running`,
  `pulse_test_running` (distinguishes "our queued pulse job is the one
  running" from "engine running for some other reason"). Method
  `set_start_enabled(enabled)` used by `main_window._refresh_hw_lock_ui`.
  Enforces `core.fill_test_runner.ABSOLUTE_PRESSURE_CEILING_TORR`
  independently inside its own duty-mode worker loop.

#### Manual Ignition (tab 4)

- **`ignition_voltage_panel.py`** (110 lines) — `IgnitionVoltagePanel(QGroupBox)`.
  Constructor `__init__(self, ignition, log_fn=None, parent=None)`. Spinbox
  range `0..ignition.config.hv_max_kv`; "Set" spawns a daemon thread calling
  `ignition.set_charge_voltage(kv)` (nidaqmx write can block briefly),
  reporting back via internal `_result` signal. `lock()`/`unlock()` match the
  manual-panel contract.
- Uses `manual_panel_ignition` (a third `ManualControlPanel` instance, scoped
  to `groups=["ignition"]`) for the HVPS/IGT_IGB buttons.

#### Ignition Energy (tab 5) — not wrapped in `QScrollArea` (see §5/§9)

- **`ignition_energy_panel.py`** (692 lines) — `IgnitionEnergyPanel(QWidget)`.
  Constructor `__init__(self, ignition_table, gamma_table=None,
  sweep_builder=None, engine=None, log_fn=None, parent=None)`. Signal
  `table_changed = Signal()` (wired to `ignition_table.add_listener(...)`, so
  a measurement written from the engine thread mid-run appears live). Three
  collapsible zones in a `QSplitter` (10:1 stretch): **Query** (always
  expanded — target energy, factor breakdown, provenance, capacitor/voltage
  setpoint), **Surface view / Coverage** (embeds `MieSurfaceView`; "Test
  Plan…", "Record Measurement…" → `RecordMeasurementDialog`, "Run MIE
  Test…" — a stub that says it's not implemented), **Records** (read-only
  `QTableWidget`, filtered by scope/source; **Edit Note…** / **View Shots…**
  / **Delete Selected**, plus **Capacitor Bank…** / **View Raw Data** /
  **Export CSV…** / **Export Shots CSV…**). Every mutation (`_edit_note`,
  `_delete_selected`) captures `table.revision` first and calls
  `table.replace_all(..., expect_revision=rev)`, catching
  `core.ignition.StaleTableError`.
- **`mie_surface_view.py`** (602 lines) — `MieSurfaceView(QWidget)`. See §5.
- **`capacitor_bank_dialog.py`** (164 lines) — `CapacitorBankDialog(QDialog)`.
  Constructor `__init__(self, table, log_fn=None, parent=None)`. Editable
  grid of `core.ignition.Capacitor(id, capacitance_uf, note)`; live-recomputes
  the reachable energy span via `core.ignition.energy_mj(capacitance_uf,
  voltage_kv)` at `table.voltage_max_kv`; saves via
  `table.replace_all(capacitors=..., expect_revision=...)`.
- **`record_measurement_dialog.py`** (252 lines) — `RecordMeasurementDialog(QDialog)`.
  Constructor `__init__(self, table, fuel_names=None, prefill=None,
  log_fn=None, parent=None)`. Condition fields + measured energy + optional
  shot-log grid (`core.ignition.Shot`); "Use lowest ignited as the
  measurement" sets the energy field to `min(ignited shot energies)`; warns
  if the entered value is below every ignited shot. Commits via
  `table.record_measurement(conditions, energy_mj, note=..., shots=...)` —
  the exact call path the future automated MIE test will also use.

#### Mixing Volume (tab 6)

- **`mixing_volume_panel.py`** (609 lines) — `MixingVolumePanel(QWidget)`.
  Constructor `__init__(self, hw, engine, *, simulate=False, log_fn=None,
  parent=None)`. Signals: `cycle_ready(object)` (a `MixingCycle`, per
  completed cycle — this tab's analogue of `sample_ready`), `run_started()`,
  `run_finished(object)` (`MixingVolumeResult`), `running_changed(bool)`.
  Methods mirror `FillTestPanel`: `attach_chart()`, `on_engine_running_changed()`,
  `on_engine_step_started()`, `refresh_gas_valves()`, `is_running` property,
  plus `refresh_stored_factor()` (re-reads `core.mixing_volume.load_factor()`).
  Also queued through `engine.enqueue_job` — see §8.
- **`mixing_volume_chart.py`** (100 lines) — `MixingVolumeChart(QWidget)`. See §5.

### Dialogs (recap — already covered above under their tab)
`capacitor_bank_dialog.py`, `gamma_table_dialog.py`, `record_measurement_dialog.py`,
`timing_config_dialog.py` (below).

### Charts / visualization (recap — see §5)
`fill_test_chart.py`, `mixing_volume_chart.py`, `mie_surface_view.py`.

### Schematic / P&ID (recap — see §6)
`pnid_flow.py`, `pnid_scene.py`, `schematic_control_panel.py`, `schematic_layout.py`.

### Shared utilities

- **`theme.py`** (64 lines) — see §7.
- **`actuation.py`** (362 lines) — see §4.
- **`kv_parse.py`** (29 lines) — `parse_kv(text) -> dict` /
  `coerce(v)` (tries `int` then `float` then falls back to `str`). Used by
  `procedures_panel.py` for appendix param fields (originally shared with the
  now-removed Recipe Configurator, per its docstring).
- **`timing_labels.py`** (54 lines) — `humanize_key(key)` (e.g.
  `flush_duration_sec` → `Flush Duration (sec)`, via `_UNIT_SUFFIXES` and an
  acronym table `_ACRONYMS`) and `section_titles()` /
  `section_title(section)`, which builds `"Appendix {letter}: {name}"` titles
  by reading `procedures/appendix_map.py::APPENDIX_MAP` live — so a future
  appendix add/rename/reletter needs **no** change here. Used by both
  `timing_overrides_panel.py` and `timing_config_dialog.py`.
- **`timing_overrides_panel.py`** (142 lines) — `TimingOverridesPanel(QGroupBox)`.
  Constructor `__init__(self, timings, timings_path, log_fn=None,
  parent=None)`. One `QLineEdit` per `timings.yaml` leaf value, grouped by
  `section_title()`. `collect_overrides() -> dict` returns flat
  `"section.key": value` pairs for `Job.timing_overrides` (a field that fails
  to parse falls back silently to the default, with a logged warning — this
  is fed from free-typed input, so it must never block queuing).
  `refresh_defaults()` re-syncs every field from the shared `timings` dict
  (called after "Edit Default Timings…" saves, so stale override text can't
  silently undo a permanent change). **There is exactly one instance**,
  constructed once in `main_window.py` and passed by reference into both
  `SweepBuilderPanel` and `ProceduresPanel` — see §9 for why this must never
  become two instances.
- **`timing_config_dialog.py`** (123 lines) — `TimingConfigDialog(QDialog)`.
  Constructor `__init__(self, timings, timings_path, log_fn=None,
  parent=None)`. "Edit Default Timings…" target. `_save()` computes only the
  changed fields, calls `core.timings_file.update_timings_file(path,
  changes)` (patches only changed lines, preserving comments/formatting), and
  **also mutates the same shared `timings` dict in place** so the change is
  live immediately — explicitly noted as safe without a lock because dict
  item assignment is GIL-atomic and these are plain numbers.

---

## 3. The engine bridge (`engine_bridge.py`)

`ProcedureEngine` (`procedures/engine.py`) is deliberately framework-agnostic:
it exposes plain Python callback lists (`on_step_started`, `on_step_finished`,
`on_progress`, `on_prompt`, `on_error`, `on_default_state_violation`,
`on_automation_running_changed`, `on_queue_changed`,
`on_queue_halted_changed`) that any subscriber appends a callable to. **All of
these fire on the engine's own worker thread**
(`ProcedureEngine._worker_loop`, one daemon thread named
`"procedure-engine"`, started once by `MainWindow.__init__` via
`self.engine.start()`).

`EngineBridge(QObject)` is the sole adapter: its `__init__` appends one lambda
per callback list that calls `self.<signal>.emit(...)`. Because
`EngineBridge` is itself a `QObject` living on the GUI thread, **Qt's own
cross-thread signal-delivery machinery does the thread marshalling** — calling
`.emit()` from a foreign thread automatically queues the connected slot to run
on the GUI thread event loop (the same mechanism `2LManualProgram/control_gui.py`
already relies on for its relay/sensor panels, per the module docstring).
`gui/` never uses raw `QMetaObject.invokeMethod` or manual queues for this
path — Qt's signal/slot queued-connection default handles it.

Signal shapes (`engine_bridge.py:16-24`):
```
step_started(job_name: str, step_name: str)
step_finished(job_name: str, step_name: str, ok: bool)
progress(text: str)
prompt_user(message: str, ack_event: object)   # a threading.Event
error(message: str)
default_state_violation(labels: list)
automation_running_changed(running: bool)
queue_changed()
queue_halted_changed(halted: bool)
```

`MainWindow._wire_bridge()` (`main_window.py:395-414`) fans these out:
`progress` → `terminal.log`; `error` → `message_window.show_error`;
`prompt_user` → `message_window.show_prompt`; `automation_running_changed` →
`_on_running_changed` **and** `fill_test.on_engine_running_changed` **and**
`mixing_volume.on_engine_running_changed` **and**
`gas_flow_duty.on_engine_running_changed` (all four subscribers, since Fill Test /
Mixing Volume / MFGV Duty are themselves queued jobs on this same engine —
see §8); `step_started`/`step_finished` → `job_queue` plus the same
fill-test/mixing-volume/mfgv-duty panels (so each shows live progress for its
own job without the operator watching the Job Queue panel); `queue_changed` →
`job_queue.refresh_queue`; `queue_halted_changed` → `job_queue.on_queue_halted_changed`.

Panels that talk directly to hardware on their own thread (Terminal's typed
commands, `ActuationController.toggle`, `SensorDeck`'s poll loop,
`IgnitionVoltagePanel`'s voltage set) use the **same pattern independently** —
a small `QObject`/internal signal owned by that panel, emitted from a plain
`threading.Thread`, connected to a `@Slot`-decorated handler — rather than
going through `EngineBridge`, because they are not engine callbacks. See §9
for the full inventory of cross-thread hops.

---

## 4. The `ActuationController` pattern (`actuation.py`)

**Why it exists** (from the module docstring and `main_window.py:110-129`):
the button grid (`manual_control_panel.py`) and the schematic
(`schematic_control_panel.py`) are two *views* of one rig. Each used to build
its own controller and keep a private `_busy`/`_unreachable` set; a valve
whose relay write went unacknowledged latched solid-yellow "position
unconfirmed" on one view while another view — which never issued that write —
kept showing plain green. Whichever tab the operator happened to be looking at
read as authoritative, which is exactly backwards. The fix: **one**
`ActuationController` instance (`self.actuation` on `MainWindow`), shared by
**every** manual-control-surface constructor via `controller=`. `tests_manual/check_manual_actuation.py`'s
docstring calls this "ONE STATE MACHINE PER WINDOW" and states its purpose
directly: check that no manual surface reports a valve position it hasn't
earned.

**The four surfaces sharing it** (all constructed in `main_window.py`,
`self.actuation` passed to each):
1. `manual_panel_cc_ignition` — `ManualControlPanel(groups=["ignition"],
   chrome=False)`, pinned as the schematic's corner overlay.
2. `manual_panel` — `SchematicControlPanel`, the Control Center's primary
   P&ID surface (takes `manual_panel_cc_ignition` as `corner_widget=`).
3. `manual_panel_fill` — `ManualControlPanel`, full component set, Fill
   Testing tab.
4. `manual_panel_ignition` — `ManualControlPanel(groups=["ignition"])`,
   Manual Ignition tab.

**State machine** (`State` enum, `actuation.py:89-98`): `ON`/`OFF` (solid
green/grey, confirmed), `MANUAL` (blue, a `ManualAC` the operator moves by
hand and the GUI only tracks), `BUSY` (solid yellow — write in flight, not yet
acked), `UNREACHABLE` (solid yellow — last write failed or came back unacked;
clears only on a later successful write to the *same* label),
`OPENING`/`CLOSING` (flashing yellow/green and yellow/grey — acked and
still travelling). **Solid yellow always means "unconfirmed"; flashing
yellow always means "confirmed, and moving."** This distinction is
safety-relevant and is why `_actuate()` (the worker-thread method) writes the
relay first and starts the travel-time wait *only after* the write is known
to have been acked (`_busy_connected[label] = connected`, set from
`component._send(elevate)`'s return value) — the flash cannot begin before
connectivity is known.

**Why IGT_IGB (the ignition trigger) never flashes**: it has no relay (driven
via `hardware/hvps_ignition_stub.py::IgnitionSystem.energize_relay()` /
`de_energize_relay()`, one indivisible call with no ack channel and no travel
afterward) — `_needs_ignition_system()` detects a `PlaceholderActuator` with
`relay_num is None` and routes through `ignition=` instead of the guarded
`elevate()`/`default()` on the component. It stays solid yellow until the
call returns, then settles — this is correct, not a bug to fix by flashing.

**Toggling mid-travel is deliberately allowed** (`toggle()` never refuses a
busy label). A relay responds immediately even while a prior click's thread
is still sleeping out its travel-time wait; each actuation carries a
generation number (`_gen_seq`/`_busy_gen[label]`), and `_on_result()` only
lets the **current** generation settle the label — an abandoned move's
(earlier-started, earlier-finishing) thread cannot paint a resting colour
over a reversal still in flight (`actuation.py:293-346`, heavily commented).

**Ticking**: a `QTimer` at `TICK_MS = 250` calls `_tick()`, flipping
`_flash_on` and emitting `changed`. Every view repaints from `changed` by
calling `state_of(label)` and `actuation.colors_for(state, flash_on)` —
views own pixels, the controller owns truth.

**Lock/unlock**: `lock(reason=...)`/`unlock()` set `_locked`; `toggle()`
becomes a no-op while locked. `MainWindow._refresh_hw_lock_ui` locks all
four surfaces (plus Terminal, Relay Map, MFGV Duty's Start button) from one
place whenever engine/fill-test/mixing-volume/MFGV-duty is running, so the
lock state cannot drift between surfaces (`main_window.py:429-454`).

---

## 5. Charts and visualization

All three use the same matplotlib-in-Qt pattern: `matplotlib.use("QtAgg")`
before importing the backend, `from matplotlib.backends.backend_qtagg import
FigureCanvasQTAgg as FigureCanvas`, a `matplotlib.figure.Figure`, and a
`QSizePolicy.Expanding` (not the default `Preferred`) on both the containing
widget and the canvas — `FigureCanvasQTAgg` ships with a **Preferred**
vertical size policy, so left alone it takes only its size hint and never
grows regardless of layout stretch factors; this is one of the two Qt
gotchas the README and `mie_surface_view.py`'s docstring call out explicitly.
The second gotcha — never wrap a matplotlib-hosting tab in `QScrollArea`,
because inside one a widget is sized to its minimum rather than to the
viewport and stretch factors stop meaning anything — is why
`main_window.py:_build_tabs()` adds the Ignition Energy tab
(`self.ignition_energy`) **directly**, with an explicit comment, unlike every
other tab which goes through `self._scroll(...)`.

- **`fill_test_chart.py`** (192 lines) — `FillTestChart(QWidget)`, no
  hw/engine args (pure display, wired entirely by signals from
  `FillTestPanel`). Three stacked subplots (`figure.subplots(3, 1,
  sharex=True, height_ratios=[3,1,1])`): SPT pressure (solid line, dashed
  target `axhline`, shaded tolerance `axhspan`) over commanded duty and
  on/off state for the selected branch (`step(where="post")`). A previous run's
  trace fades to grey (`line_prev`) rather than being discarded, for
  before/after comparison. Redraw is throttled: a 100 ms (`_FLUSH_MS`)
  `QTimer` batches appended samples and calls `draw_idle()` — data is
  appended to plain Python lists incrementally, never redrawn from scratch,
  so short control periods don't bottleneck. Public API:
  `start_run(target_torr=, tolerance_torr=, flow_valve=)`, `add_sample(t, pressure,
  duty)`, `add_pressure_reading(t, pressure)` (denser than `add_sample`, fed
  from `pressure_sample_ready` between control periods on real hardware),
  `add_valve_event(t, is_on)` (every actual relay transition, including PWM
  chops), `clear()`, `flush_now()` (forces an immediate redraw — called when
  a run ends so final samples aren't left unpainted).
- **`mixing_volume_chart.py`** (100 lines) — `MixingVolumeChart(QWidget)`.
  One subplot; plots one point per **cycle** (measured `volume_ratio`),
  grouped/coloured by fill target, with a dashed running-mean `axhline`. No
  `QTimer` — a full `ax.clear()` + replot happens synchronously on every
  `add_cycle()` call, since cycles arrive far less often than fill-test
  samples. Public API: `start_run()` (= `clear()`), `add_cycle(cycle)`,
  `clear()`, `flush_now()` (a blocking `canvas.draw()`, no batching timer to
  flush).
- **`mie_surface_view.py`** (602 lines) — `MieSurfaceView(QWidget)`.
  Constructor `__init__(self, table, log_fn=None, parent=None)`. Signal
  `record_clicked = Signal(object)` (a matplotlib pick event → nearest
  `IgnitionRecord`, consumed by `IgnitionEnergyPanel._on_map_point` to
  select the matching records-table row). Primary view is **small
  multiples**: φ (x) and total pressure (y) get real position, XO₂/XH₂O get
  one facet panel per level, energy gets colour on a `LogNorm` scale (falls
  back to linear `Normalize` if any value ≤ 0) — this is a deliberate
  rejection of a rotatable 3-D scatter as the *primary* view (occlusion,
  unreliable depth), kept only as a secondary mode. Each panel draws the
  fitted model as a `pcolormesh(shading="gouraud")` background with real
  records as markers on top (filled circle = measured, hollow square =
  seeded) so "measured vs. inferred" reads without a legend. **Colour mode**
  dropdown: "Ignition energy" (viridis, log) vs. "Test coverage
  (green/red)" (`RdYlGn_r`, green rings for measured points, red X's for
  `missing_conditions()` against the reference full-factorial plan or the
  16-anchor plan for derived fuels). Mouse wheel zooms about the cursor in
  facet mode (panels share axes, so all facets zoom together); in 3-D it
  shrinks the data box about its centre. `IgnitionEnergyTable.make_evaluator`
  (in `core/ignition.py`, called via `table.surface()`) hoists per-fuel setup
  (fetching reference points, fitting the ratio field) out of the per-pixel
  evaluation loop — this is what keeps a facet redraw at ~0.6 s / ~1.4 s in
  compare mode at 1005 records. The draggable 10:1 splitter between the plot
  and the records list is implemented in `ignition_energy_panel.py`
  (`split.setStretchFactor(0, 10)` / `(1, 1)`), not in this file.

---

## 6. Schematic/P&ID rendering

**Config file, confirmed**: `config/Automated2L.pnid.json`
(`gui/pnid_scene.py::DEFAULT_PNID_PATH`). Top-level JSON shape: `{"app":,
"version":, "componentScale": 3, "scene": {"points": [...164], "lines":
[...101], "arcs": [...4], "components": [...59], "texts": []}}`. It is an
export straight from the operator's own OpnPnID editor — nothing in `gui/` is
hand-traced; a re-export after a real plumbing change updates the panel with
zero code changes.

**Decode pipeline** (`pnid_scene.py`, Qt-free by design so
`tests_manual/check_schematic_panel.py` can validate it without a
`QApplication`):
- `load(path=None, split=True) -> PnidScene` → `decode(doc, ...)`.
- `scene.points` → `{id: (x, y)}`; y increases **downward** (screen
  convention — no axis flip anywhere).
- `scene.lines` (`{startId, endId, axisLock}`) → straight `Pipe`s;
  `axisLock` is editor chrome and ignored.
- `scene.arcs` (`{startId/a, endId/b, bulge}`) → flattened to polyline
  `Pipe(is_arc=True)` via `flatten_arc`/`arc_geometry` (DXF bulge convention,
  `bulge = tan(theta/4)`; every arc in this drawing is bulge 1 = a 180°
  semicircle, and two opposing bulge-1 arcs between the same two points draw
  a full circle — how gas-inlet, check-valve, SPT and pump bubbles are
  built). Arcs are flattened here rather than handed to Qt as `arcTo()`
  primitives specifically because Qt's angle convention interacts badly with
  the y-down axis, and a flattened arc is directly usable as a flow-graph
  edge.
- `scene.components` → `_decode_component(raw, scale)`: symbol-local points
  are multiplied by top-level `componentScale` (3) **before** rotate
  (`rotation` is **radians**, not degrees — a documented trap) and translate.
  Component text (M/S actuator glyphs, MP/VP/SPT bubble labels) is **not
  stored in the JSON at all** (`scene.texts` is empty) — it's derived from
  `snapshot.categoryName` via the `GLYPH` table in `pnid_scene.py`.
- **Pipe splitting**: `split_at_junctions()` cuts any drawn run that passes
  *through* a T-junction into separate pieces, because a run can only be
  oriented from one of its own endpoints to the other and a junction it
  merely crosses can never turn it around — this is the one place decoding
  departs from "if it isn't in the JSON, it isn't drawn" (the ink is
  identical; only the pipe-list granularity changes). `decode(split=False)`
  gets the pipes exactly as drawn, used by tests to prove connectivity is
  unchanged.
- **Tag binding trap**: components are matched to `hardware` (i.e.
  `config/components.yaml` keys) by **exact string equality only**. The
  drawing has both `"V6 (N2)"` (a passive gas-inlet symbol) and `"V6"` (the
  relay-backed motor valve); a substring match would bind the inlet to the
  V6 relay and actuate a valve the operator never clicked. Guarded in
  `bind_actuators(scene, hardware, log_fn=None) -> dict[tag, Component]`,
  which also loudly logs any relay-backed component with no matching symbol.

**Tag → relay → state, end to end**: `SchematicControlPanel.__init__` calls
`pnid_scene.load()` then `pnid_scene.bind_actuators(scene, hardware,
log_fn=)`. For each bound component, `_add_actuator()` draws a
state-coloured, clickable "chip" (a labelled button, **not** the P&ID valve
glyph) plus `_valve_mark()` (a heavy stroke through the component's ports and
origin, standing in for the omitted symbol and drawing 3-way Y-junctions for
free). Click → `_on_chip_clicked(label)` → `self._controller.toggle(label)` on
the **same shared** `ActuationController` every other manual surface uses.
Repaint is driven by `controller.changed` → `_repaint_states()` →
`controller.state_of(label)` / `actuation.colors_for()`, applied to both the
chip and its `_valve_mark`.

**Flow-direction animation** (`pnid_flow.py`, 1808 lines, also Qt-free —
`FlowNetwork(scene)` builds static topology once; `solve(hardware)` is the
per-repaint entry point). Core model, from the module docstring:

- **Pressure is ranked, not binary.** `RANK_SUPPLY` (100, the 8 gas inlets +
  H2O) > `RANK_ATMOSPHERE` (50, the room — found at the vacuum-relief bare
  leg, the HF scrubber vent, and the vacuum pump's exhaust, all treated as
  one terminal) > `RANK_VACUUM` (0, a **running** vacuum pump's suction — the
  lowest rank there is; a stopped pump is not a terminal at all). Gas flows
  high-rank → low-rank; two open supplies plumbed together are correctly
  shown as **not** flowing (equal rank). Every segment gets `hi(s)`/`lo(s)`;
  it carries flow iff `hi(s) > lo(s)`.
- **Absorption**: a walk carrying rank `r` stops at any segment holding a
  *real* sink below `r` (and symmetrically for sources), so a source can't
  "reach through" a running pump to whatever's on its far side. The chamber
  and any dead volume have no rank of their own; they derive one
  (`lo+1` as a source, `hi-1` as a sink) from real terminals only, never
  from another derived rank, so a filling pocket can't seed a second pocket.
- **Never asks `is_elevated`.** That flag is the commanded latch, flipping
  the instant a relay write returns — ~15 s before a motor-ball valve
  physically finishes. The flow model instead asks `passes_flow` /
  `flow_position` (`hardware/components.py`), which are pessimistic on both
  edges (opening: carries nothing until open-travel elapses; closing: keeps
  carrying until close-travel elapses) and return `None` — contributing no
  edge at all — when the last write went unacknowledged. This is the exact
  same travel/ack bookkeeping `AC._send`/`_flow_travel_sec` maintains for
  `ActuationController` to consume, so the pipe colour and the button colour
  can never contradict each other.
- **Direction** (`FlowState.pipe_directions: dict[pipe_id, bool]`) — `True`
  means flow runs from the pipe's own `start_id` toward `end_id`. Computed in
  two steps: `_oriented_edges` tests each device with itself removed from the
  graph (an edge passable in both directions with itself removed is a
  genuine loop, and gets no direction); `_pipe_directions`/`_pipe_carries`
  then tests, per pipe, whether gas can reach one endpoint and escape the
  other **without using that pipe** (a cut/detour test on `point_links`, not
  hop-counting — an earlier hop-count approach is documented as retired for
  being wrong at converging tees). **A pipe whose direction is not
  determinable this way is omitted from `pipe_directions` entirely** — never
  guessed — this covers a recirculating mixing loop and SPT's sensing leg
  (which carries no gas at all and is highlighted separately as
  "sensing," not flow).
- **Sign convention actually consumed by rendering**
  (`schematic_control_panel.py::_flow_pen`): `forward=True` needs a
  **decreasing/negative** `QPainterPath.setDashOffset` to make dashes travel
  from `start_id` toward `end_id`, because Qt's dash offset moves the
  pattern toward the path's *start* as the value **rises** — the opposite of
  what intuition suggests. `tests_manual/check_flow_animation.py` verifies
  this by painting a real `QImage` at two phases and locating the ink,
  rather than trusting the constant's sign by inspection, specifically
  because a one-character sign error would invert every arrow on the panel
  silently.
- Two independent timers drive the visual: `controller.changed` (every 250
  ms, or on any actuation) triggers `_repaint_flow()` → `FlowNetwork.solve()`
  → re-derives *which* pipes flow and their direction; a separate 50 ms
  `QTimer` (`_advance_pulses`) only advances the dash-offset phase for
  already-flowing pipes — it never re-solves the graph, and stops entirely
  (`_sync_pulse_timer`) when nothing is pulsing or the panel isn't visible,
  because an idle rig repainting 20×/s forever is a real cost on the rig's
  mini PC.

**`schematic_layout.py`** (46 lines) is a red herring worth flagging
explicitly: despite the name, it has **nothing to do with the P&ID**. Its own
docstring says so — it predates the real schematic and was meant to hold
per-component overlay coordinates, but the real schematic reads every
coordinate from the JSON instead. What's left is only `GROUP_ORDER` /
`GROUP_TITLES` / `ordered_groups()`, consumed exclusively by the
button-grid `manual_control_panel.py` for its subsystem headings.

---

## 7. Theming (`theme.py`)

64 lines. `hint()`, `success()`, `warning()`, `error()`, `accent()` each
return a hex string resolved from a `(light, dark)` pair based on
`is_dark()` — `QApplication.instance().palette().color(QPalette.Window
).lightness() < 128`. **Why it exists**: every status colour used to be a
single hardcoded hex tuned for a white background; under a dark Qt palette
those same colours are dark-on-dark and unreadable. Separately,
`manual_control_panel.py`'s valve buttons used to set a fixed
`background-color` with **no paired `color:`**, so text inherited the
palette's default text colour — invisible (light-on-light) under dark mode.
The fix pairs every fixed background with an explicit, matching ink colour
instead of leaving it to inherit anything (see `actuation.py`'s `_INK`
constant and `COLORS` table, which are deliberately **not** palette-aware —
they're fixed semantic state colours meant to look the same regardless of
OS theme).

Colours resolve **once**, at widget-construction time — there is no live
theme-switching anywhere in this app, matching the rest of the GUI's
behaviour. Two things `theme.py` deliberately does **not** touch: the
matplotlib canvases (`mie_surface_view.py`, `fill_test_chart.py`,
`mixing_volume_chart.py`) always render on their own white figure
background regardless of the Qt palette (a different surface, no mismatch to
fix), and `actuation.py`'s state colours (green/grey/blue/yellow) are
intentionally theme-independent for the reason above.

`tests_manual/check_theme.py` (1) checks `theme.py`'s own resolution logic
under a synthetic dark `QPalette`, and (2) scans every `gui/*.py` file's
source text for the two regression patterns that caused the original bug —
a bare hardcoded colour literal, and a `background-color:` with no paired
`color:` — so neither can silently return.

---

## 8. Cross-component connections

| `gui/` file | Calls into | What for |
|---|---|---|
| `main_window_support.py` | `core.ignition.IgnitionEnergyTable`, `core.logging_setup`, `hardware.dpt`, `hardware.hvps_ignition_stub`, `hardware.registry.Hardware`, `hardware.sensors.SensorHub`, `hardware.watchdog`, `procedures.engine.ProcedureEngine`, `core.combustion.GammaTable` | builds the whole stack |
| `sweep_builder_panel.py` | `core.combustion` (`AIR_O2_FRACTION`, `FuelChoice`, `GammaTable`, `air_valve/fuel_valves/n2_valve/o2_valve`, `build_grid`), `core.ignition.canonical_fuel_key`, `procedures.jobs` (`RecipeParams`, `build_experiment_job`) | Preview Grid math + queuing |
| `procedures_panel.py` | `procedures.appendix_map.APPENDIX_MAP`, `procedures.jobs` (`Job`, `RecipeParams`, `appendix_step`), `procedures.master_phases.{startup_sequence,end_sequence,filling_chamber,ignition_post_ignition}.build_steps` | building Job objects from buttons |
| `relay_map_panel.py` | `core.relay_map` (`ALL_ROLES`, `VALVE_TYPES`, `MAX_RELAY`, `SINGLETON_ROLES`, `validate`, `validate_valve_types`, `save`, `clear`), `core.sensor_prefs` | `config/relay_map.yaml`, `config/spt_gauge.yaml` |
| `timing_overrides_panel.py` / `timing_config_dialog.py` | `core.timings_file.update_timings_file` | `config/timings.yaml` |
| `fill_test_panel.py` | `core.fill_scheme_prefs`, `core.fill_control` (`CONTROLLERS`, `build_controller`), `core.fill_plant_sim.SimulatedFillPlant`, `core.run_artifacts`, `core.fill_test_runner.FillTestConfig`, `procedures.fill_test_job` (`FillTestJobRunner`, `build_fill_test_job`) | scheme tuning, `config/fill_scheme.yaml`, queued job |
| `gas_flow_manual_control_panel.py` | `core.fill_test_runner.ABSOLUTE_PRESSURE_CEILING_TORR`, `core.fill_test_runner.PulseCharacterizationConfig`, `procedures.pulse_characterization_job` | manual gas-flow duty + pulse sweep |
| `mixing_volume_panel.py` | `core.mixing_volume`, `core.run_artifacts`, `core.mixing_volume_runner.MixingVolumeConfig`, `procedures.mixing_volume_job` (`MixingVolumeRecorder`, `build_mixing_volume_job`) | dead-volume measurement, queued job |
| `ignition_energy_panel.py` | `core.ignition` (`StaleTableError`, `canonical_fuel_key`, `parse_fuel_key`, plus the shared `IgnitionEnergyTable`'s methods) | query/records/coverage |
| `mie_surface_view.py` | `core.ignition.IgnitionEnergyTable.surface()`/`make_evaluator()` → `core.mie_model` (quadrilinear + IDW, reference/derived/blend paths) | surface fitting |
| `capacitor_bank_dialog.py` | `core.ignition` (`Capacitor`, `StaleTableError`, `energy_mj`) | `config/ignition_energy.json` capacitor list |
| `record_measurement_dialog.py` | `core.ignition.Shot`, `table.record_measurement()` | writes measurements |
| `ignition_voltage_panel.py` | `hardware.hvps_ignition_stub.IgnitionSystem.set_charge_voltage` | HVPS charge control |
| `schematic_control_panel.py` | `gui.pnid_scene`, `gui.pnid_flow`, `gui.actuation` | P&ID rendering (see §6) |
| `actuation.py` | `hardware.components` (`ManualAC`, `PlaceholderActuator`) | actuation state machine |
| `terminal_panel.py` / `manual_control_panel.py` | `hardware.registry.Hardware` component API directly (`elevate()`, `default()`, `is_elevated`, `close_many()`) | direct actuation |
| `sensor_deck.py` | injected `hub` (`hardware.sensors.SensorHub`), `dpt`/`dpt_recorder` (`hardware.dpt`) | gauge polling, DPT capture |
| `gamma_table_dialog.py` | `core.combustion.GammaTable`, `write_gamma_csv` | `config/fuels_gamma.csv` |

**Fill Testing and Mixing Volume run as queued Jobs, not their own thread**
(the README's "Both tabs run as queued jobs" section, confirmed in code).
`FillTestPanel._start()` builds a `core.fill_test_runner.FillTestConfig`, a
`FillController` (`core.fill_control.build_controller`), optionally a
`core.fill_plant_sim.SimulatedFillPlant`, wraps them in
`procedures.fill_test_job.FillTestJobRunner` (whose callbacks are wired
**directly** to the panel's Qt signals — `sample_fn=self.sample_ready.emit`,
etc.), builds a `Job` via `procedures.fill_test_job.build_fill_test_job`, and
calls `self._engine.enqueue_job(job)` — the panel owns no thread of its own.
`MixingVolumePanel._start()` is the same pattern via
`procedures.mixing_volume_job.MixingVolumeRecorder` /
`build_mixing_volume_job`. Both therefore share `Hardware.actuation_lock`
and the abort path with ordinary automation "for free" — see
`ProcedureEngine._run_job()` (`procedures/engine.py:210-228`), which acquires
`hw.actuation_lock` **non-blocking** and defers (retries every 0.5 s,
logging once) if a fill test or mixing-volume run already holds it, and the
converse is true when a `FillTestRunner`/mixing-volume runner tries to start
while `engine.is_running`.

---

## 9. Gotchas / invariants / known-incomplete pieces

**Thread-marshalling inventory** — every worker-thread → GUI-thread hop in
`gui/` goes through a Qt signal connected to a `@Slot`-decorated (or at least
signal-triggered) method, never a raw callback into a widget:
- `EngineBridge` (§3) — the engine's own callback lists.
- `ActuationController._result` (str, int, bool, bool, str) — from each
  `_actuate()` worker thread.
- `IgnitionEnergyTable`'s listener → `IgnitionEnergyPanel.table_changed`.
- `SensorDeck.value_ready` / `trigger_done` — from `_poll_loop` and the DPT
  trigger thread.
- `TerminalPanel._result` — from each per-command actuation thread.
- `IgnitionVoltagePanel._result` — from `_set_voltage`'s thread.
- `MessageWindow._prompt_signal` / `_error_signal` — callable from any
  thread by contract (`show_prompt`/`show_error`), emitted straight through.
- `GasFlowManualControlPanel._status` / `_finished` / `_pulse_point` — Duty
  worker thread and (for `_pulse_point`) the **engine's** worker thread,
  since the pulse sweep runs as a queued job.

**"There is no Recipe Configurator."** It was removed entirely; every
experiment now originates from the Equivalence Sweep (a single condition is
just a 1×1 grid). Its two useful parts were rehomed, not deleted: the timing
overrides became `timing_overrides_panel.py` (now living in the Sweep tab),
and the Subprocess Library became `procedures_panel.py`. A consequence
that's easy to miss: Startup Sequence's line-bleed list (Appendix L) is
**not** independently configurable anymore — it's derived live from
`sweep_builder.configured_valves()`, so configuring the sweep *before*
queuing Startup is load-bearing, not just convention. `ProceduresPanel.refresh()`
exists specifically to keep that label honest across tab switches and Relay
Map role changes.

**Exactly one `TimingOverridesPanel` instance.** Constructed once in
`main_window.py` (`self.timing_overrides`) and passed by *reference* into
both `SweepBuilderPanel(timing_panel=...)` and
`ProceduresPanel(timing_panel=...)`. If a future change ever constructs a
second instance (e.g. to embed overrides somewhere else), Startup/End jobs
queued from the Procedures tab and experiment jobs queued from the Sweep tab
would silently read *different* "current overrides" — the exact class of bug
`core.context.merge_timings` and this single-instance design exist to
prevent. Do not duplicate this panel.

**Hardware-lock single source of truth.** `MainWindow._refresh_hw_lock_ui()`
is the *only* place that should ever lock/unlock the four manual surfaces +
Terminal + Relay Map + MFGV Duty's Start button. It recomputes from three
independent flags (`engine.is_running`, `fill_test.is_running`,
`mixing_volume.is_running`) plus `gas_flow_duty.is_running`/`pulse_test_running`
every time *any* of the four `*_running_changed` signals fires — so the four
UI locks can never individually drift out of sync. Adding a fifth
hardware-touching background activity in the future must be wired through
this same function, not a parallel lock check.

**A manual click must consult `Hardware.actuation_lock`, not just the abort
flag.** `RunContext.pause_for_actuation` (used by
`hardware/components.py::AC._actuation_wait` for motor-ball travel waits) is
shared between automated procedure code and the manual panels/Terminal (they
all bind through the same `Hardware.bind_context`). The abort flag is only
cleared when the *next* job starts, so "abort requested, flag still set,
nothing running" is the *normal* state of the rig for as long as an operator
is standing there using the manual panel afterward — a naive
`if aborted: return early` there would let a manual valve click report a
resting colour ~15 s before the physical ball actually stopped. The fix
checks whether `Hardware.actuation_lock` is actually held (i.e., automation,
not a human, owns the rig) before honouring the abort flag at all. This
logic lives in `core/context.py`, not `gui/`, but every manual-panel author
needs to know it's there — see `pause_for_actuation`'s docstring for the
full reasoning.

**`gui/schematic_layout.py` is not schematic code** — see §6's closing
paragraph. A future session searching for P&ID logic by filename will likely
open this file first and find only button-grid grouping constants; the real
answer is `pnid_scene.py`/`pnid_flow.py`/`schematic_control_panel.py`.

**Ignition circuit is still a stub.** `hardware/hvps_ignition_stub.py`'s
firing and voltage/current readback raise `NotImplementedError`, caught and
surfaced by the ignition phase rather than crashing a run. `gui/`'s ignition
UI (voltage panel, IGT_IGB button, "Run MIE Test…" in
`ignition_energy_panel.py`) is fully wired end-to-end against this stub
already, so nothing in `gui/` changes when a real HVPS circuit lands — only
`hardware/hvps_ignition_stub.py`'s internals do.

**Ignition Energy tab's records grid is read-only by design** (not a bug to
"fix" with inline editing) — see `ignition_energy_panel.py`'s docstring
reasoning in §2: a stray keystroke on a thousand-row grid could silently
corrupt a measurement, and rebuilding an editable grid on every mutation
stalled the UI. Mutation only happens through `Edit Note…` / `Delete
Selected` / `record_measurement()`, all revision-checked
(`StaleTableError`).

**`--simulate` mode's fill-test plant is display-only.**
`core.fill_plant_sim.SimulatedFillPlant` substitutes a synthetic pressure
*reading*; every valve is still actuated for real against
`SimulatedRelayBackend`. This box only appears in the Fill Testing tab under
`--simulate` and never on real hardware — don't expect it to show up in a
production run's UI.

---

## 10. Where to look to verify a change

All under `tests_manual/` (a separate handoff doc covers this directory in
depth — this is a pointer, not the full picture):

- `check_manual_actuation.py` — the shared `ActuationController` invariant
  itself: no manual surface may report a confirmed position it hasn't
  earned. Directly exercises `gui/actuation.py` and
  `gui/manual_control_panel.py` against `core/context.py`'s
  `pause_for_actuation`.
- `check_schematic_panel.py` — P&ID decode correctness (`gui/pnid_scene.py`)
  and the schematic panel built on it (`gui/schematic_control_panel.py`),
  offscreen Qt, including the "both views read one state machine"
  regression guard and the pressure/flow model on the real exported
  drawing.
- `check_flow_animation.py` — the direction-of-flow dash animation
  specifically: the `setDashOffset` sign convention (measured from rendered
  pixels, not asserted), opposite-direction pipes actually animating
  opposite, the no-direction fallback staying solid/static, and the
  animation timer starting/stopping correctly.
- `check_theme.py` — `gui/theme.py`'s palette-awareness plus a source-level
  regression scan across every `gui/*.py` file for the two hardcoded-colour
  patterns that caused the original dark-mode bug.
- `check_queued_tests.py` — Fill Test / Mixing Volume tabs as jobs on
  `ProcedureEngine`'s queue: job construction (unique step names, real
  appendix steps with ETAs), running to completion with correct
  measurements, hardware ending closed on every normal stop path but
  untouched on operator abort, sequential execution when two are queued,
  and run-artifact writing. Explicitly does **not** cover the GUI wiring
  itself (no headless GUI suite exists) — that was verified manually by
  driving `MainWindow` offscreen and stays a manual check.
- `run_master_phase_simulated` / `run_appendix_simulated` — full headless
  engine runs; useful to confirm a `gui/` change to job-building code
  (`sweep_builder_panel.py`, `procedures_panel.py`, `fill_test_panel.py`,
  `mixing_volume_panel.py`) still produces a `Job` the engine can actually
  execute, independent of any GUI rendering concern.
