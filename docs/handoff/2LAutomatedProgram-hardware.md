# `2LAutomatedProgram/hardware/` — Handoff Reference

Audience: a future AI coding session with no prior context on this repo. This
covers only the `hardware/` package (device-driver layer) of the automated 2L
combustion-chamber control program. Read `2LAutomatedProgram/README.md` first
for system-level context (Relay Map, DPT, ignition-energy lookup, GUI tabs) —
this doc does not repeat that narrative, only what's needed to work safely in
`hardware/`.

Files in this directory: `components.py`, `dpt.py`, `hvps_ignition_stub.py`,
`instance_lock.py`, `registry.py`, `relay_link.py`, `sensors.py`,
`watchdog.py`, and an empty `__init__.py`.

---

## 1. What this layer is for

`hardware/` is the **only** place in the codebase that touches relays, serial
ports, cameras, or the NI cDAQ. Everything above it — `core/` (business logic:
combustion math, ignition-energy lookup, fill control, mixing-volume math),
`procedures/` (the appendix/master-phase state machines that implement
ProcedureV3), and `gui/` (PySide6 panels) — operates on the abstractions this
layer exposes: named components (`hw["V1"]`, `hw["SPT"]`, `hw["DPT"]`) with
`.open()/.close()/.elevate()/.default()/.read()`, never a relay number or a
COM port directly.

The decoupling point is the **backend object**. `hardware/registry.py`'s
`Hardware` class is handed a relay backend (`RelayBackend` — real Modbus, or
`SimulatedRelayBackend` — in-memory dict) and a `SensorHub` (real gauges or
`simulate=True` static values) at construction time, and builds the same
component tree either way. This is what makes `--simulate` mode work with zero
changes to `core/`, `procedures/`, or `gui/` — swapping two objects at the
bottom of the stack is enough. `procedures/` and `gui/` code that calls
`hw["MFGV"].open()` cannot tell, and does not need to know, whether that call
goes out over Modbus TCP or just updates a dict.

Two devices don't fit the clean valve/sensor split and get their own modules:
the **DPT** (`dpt.py`) is a high-rate NI-cDAQ analog input with its own
capture/settle logic, and **ignition** (`hvps_ignition_stub.py`) mixes a real
Modbus relay (HVPS on/off) with NI-cDAQ digital/analog lines for the spark
circuit, part of which is still `NotImplementedError`. `instance_lock.py` and
`watchdog.py` are cross-cutting safety/plumbing infrastructure rather than
device drivers per se.

---

## 2. File-by-file breakdown

### `components.py`
Defines the two base component shapes procedure code actually touches:

- **`AC`** (Action Component) — any relay-actuated device with a `default()`
  (relay OFF / safe state) and `elevate()` (relay ON / active state).
  Subclasses add semantic aliases: `Valve.open()/close()`, `Pump.on()/off()`,
  `ThreeWayValve` (no alias — both states are named plumbing configurations,
  callers use `elevate()/default()` explicitly), `PlaceholderActuator`
  (relay-real but richer behavior stubbed elsewhere — used for `HVPS`; raises
  `NotImplementedError` if `relay_num is None`, which is how `IGT_IGB` — no
  relay at all — is guarded from being actuated directly instead of through
  `IgnitionSystem`), and `ManualAC` (no relay — V2's `MV1/MV2/MEV`, all
  dropped in V3 — `elevate()/default()` emit an operator prompt via
  `ctx.prompt()` and block until acknowledged; `is_default_state()` returns
  `None`, "unknown, no feedback").
- **`SC`** (Sensor Component) — read-only wrapper around a callable or an
  object with `.read()`. `SPT` and `DPT` are both `SC`s (DPT's variant,
  `DptSensor`, subclasses `SC` — see `dpt.py`).

Key state-tracking caveat, stated in the module docstring: relay modules are
**write-only** — there is no coil-status readback in the Modbus code — so
`AC.is_default_state()` reflects **the last state we commanded**, not
verified hardware state. Same assumption `2LManualProgram/GUI/control_gui.py`'s
`RelayPanel` already makes.

**`is_elevated` vs. flow position** — this is the subtlest piece of logic in
the file and worth understanding before touching valve-timing code:
- `AC.is_elevated` flips the instant the relay write returns — correct for
  "what did we command," wrong for "is gas moving," because a motor-ball
  valve takes ~15 s (`config/timings.yaml global.motor_valve_open_sec` /
  `_close_sec`) to physically finish traveling.
- `AC.flow_position` / `AC.passes_flow` answer the safety-relevant question
  instead. They're computed pessimistically from a travel schedule
  (`_flow_before`, `_flow_after`, `_flow_at`) recorded in `_note_write()`,
  called from `_send()` **before** `_elevated` is reassigned (so a reversal
  mid-travel is handled correctly — see the long comment on `_note_write` for
  the open-then-close-early / close-then-reopen-early cases).
- `flow_position` returns `None` — "genuinely unknown, don't guess a side" —
  whenever the last relay write returned an unacknowledged `False`
  (`write_acknowledged` property). A write that **raises** never updates any
  of this state at all; the caller sees the exception and every field
  (including `_elevated`) is left exactly as it was.
- Consumer: `gui/actuation.py`'s schematic panel paints valves from
  `flow_position`/`passes_flow`, not `is_elevated` — see section 8.

`open_delay_sec`/`close_delay_sec` (set by `registry.py` from `valve_type` +
`timings.yaml`) drive `_actuation_wait()`, which sleeps for real unless a bound
`RunContext` has `skip_waits=True` (soft-test / `--simulate` mode), in which
case it returns immediately — but see `_flow_travel_sec()`: the **flow model**
mirrors that same skip so a schematic doesn't sit "closed" through an entire
simulated run waiting out a travel time nobody is actually waiting for.

### `registry.py`
`Hardware` — loads `config/components.yaml` (+ `config/relay_map.yaml`
overrides) and builds the full component tree, keyed by procedure label
(`hw["V1"]`, `hw["MP"]`, `hw["SPT"]`, …). Constructor signature:
`Hardware(relay_backend, sensor_hub=None, *, config_path=None,
dpt_sensor=None, overrides_path=None, apply_overrides=True, timings=None,
spt_gauge_path=None)`. See section 3 for the override/role mechanics in
detail. Also owns:

- **`actuation_lock`** (`threading.Lock`) — the single lock that keeps the
  `ProcedureEngine`'s job worker and the Fill Testing tab's `FillTestRunner`
  from actuating the shared `Hardware` object concurrently. Both threads
  acquire it non-blocking and refuse to start (rather than blocking) if they
  can't get it. **This is not the cross-process `instance_lock.py` lock** —
  it's in-process, protecting two threads inside one running instance of
  `main.py`/`run_headless.py`.
- **`close_many(labels, log_fn=None)`** — closes several `AC`s **concurrently**
  on separate daemon threads instead of sequentially, specifically so aborting
  a job doesn't stack N motor-ball travel waits back to back (the documented
  root cause of "Abort took 30+ seconds to get manual control back").
- **`bind_context(ctx)`** — called once by the engine before a job runs; wires
  every `AC`'s `_ctx` (for `skip_waits`/`pause_for_actuation`) and, via
  `ctx.bind_actuation_lock`, hands the `RunContext` this `Hardware`'s
  `actuation_lock` so `RunContext.pause_for_actuation` can distinguish an
  automated travel wait from an operator's manual click.
- **role queries**: `by_role(role)`, `role_holder(role)` (singleton roles —
  logs a warning and picks the first if more than one component claims a
  singleton role) — see section 3.
- **live reconfiguration**: `relay_assignments()`, `configurable()`,
  `apply_map(relays, roles, valve_types=None)` — used by the Relay Map GUI
  tab's Save & Apply, which mutates the live registry with no restart.

### `components.py` — see above (merged into item 1, listed separately per
the file list for completeness).

### `relay_link.py`
Two relay backends implementing `.set(relay_num_1_32: int, on: bool) -> bool`:

- **`RelayBackend`** — the real one. Delegates to
  `2LManualProgram/GUI/control_gui.py`'s `control_relay()` over Modbus TCP;
  deliberately does **not** reimplement the Modbus protocol. `control_gui` is
  imported lazily inside `_import_control_gui()` (adds
  `2LManualProgram/GUI` to `sys.path`) so `SimulatedRelayBackend` — and
  therefore the whole procedure layer in `--simulate` — needs no PySide6/no
  hardware installed. Relay numbering conversion happens in exactly one place:
  `components.yaml`/`control_gui.RELAY_LABELS` number relays **1–32**;
  `control_relay()` uses **0–31** (`channel_in = relay_num_1_32 - 1`).
  `.set()`'s docstring is emphatic about what its `bool` return means: the
  **only** legitimate falsy reason is "the module was asked to confirm and did
  not" (`len(response) > 0` in `control_gui.py`); a raise means unreachable.
  `bool()` around the return is a type guard, not a repair — this program does
  not own `control_gui.py`.
- **`SimulatedRelayBackend`** — in-memory `dict[int, bool]` behind a lock, for
  `--simulate`/soft tests; `.get(relay_num)` lets tests assert on commanded
  state.

### `sensors.py`
`SensorHub` — lazily constructs and reads the three real gauge classes
(Baratron, Mensor, Omega) from the sibling repo. See section 4 for the full
cross-repo mechanics.

### `dpt.py`
Dynamic pressure transducer — PCB piezo → PCB signal conditioner → NI-cDAQ
analog voltage input. See section 5.

### `hvps_ignition_stub.py`
Ignition system: real HVPS on/off relay + real charge-voltage/discharge-relay
control on the cDAQ, with voltage/current **readback** stubbed. See section 6.

### `instance_lock.py`
Cross-**process** OS-level advisory lock shared with `2LManualProgram`. See
section 7.

### `watchdog.py`
Pulses relay 32 so the relay controller doesn't lock out all commands. See
section 7.

### `__init__.py`
Empty. `hardware` is a plain namespace package — nothing is re-exported at
the package level; every importer does `from hardware.dpt import ...` /
`from hardware.registry import Hardware` etc. directly.

---

## 3. The relay/component registry — resolution chain

```
config/components.yaml   (procedure default, tracked in git; mirrors
                           ProcedureV3.docx Table 1: relay #, roles,
                           valve_type, default/elevated state & labels)
        |
        v
config/relay_map.yaml    (local override file; ABSENT by default; written
                           only by the GUI's Relay Map tab, or by hand)
        |  loaded/merged by core/relay_map.py::load()
        v
hardware/registry.py::Hardware
        |
        v
hw["V1"], hw["MFGV"], hw["SPT"], ...   (what procedures/ and gui/ touch)
```

**Load (`Hardware.__init__` → `_load()`):** for every entry under
`components:` in `components.yaml`, `_build(label, spec, kind)` dispatches on
`kind` to the right `components.py` class (`valve`→`Valve`,
`three_way_valve`→`ThreeWayValve`, `pump`→`Pump`,
`placeholder_actuator`→`PlaceholderActuator`, `manual_valve`→`ManualAC`,
`sensor`→`_build_sensor()` (wraps `SensorHub` reads in an `SC`, see below),
`daq_sensor`→ returns the injected `dpt_sensor` verbatim (constructed by the
caller, e.g. `gui/main_window_support.py::build_engine_stack`, because it needs
`simulate` and `timings.yaml` DPT tuning that `components.yaml` alone doesn't
carry), `reserved`→ skipped entirely (only `WD`, the watchdog relay — owned
solely by `watchdog.py`, excluded from the component model and default-state
checks). Every component keeps **both** `procedure_relay` (from the YAML,
never mutated) and a live `relay_num` (what's actually used) — that split is
what lets the Relay Map tab's "Reset to Procedure Defaults" work by simply
discarding the override file.

**Overrides (`_apply_overrides()`, gated by `apply_overrides=True`):** iterates
`relay_map.load(overrides_path)`'s three dicts — `relays`, `roles`,
`valve_types` — and, for each, looks up the named component and mutates it in
place (`component.relay_num = relay`, etc.), logging a warning (not raising)
if the override names an unknown component. `valve_types` overrides also
re-run `_apply_valve_delay()` so motor-ball vs. solenoid travel timing never
drifts from the override. `apply_overrides=False` is used by
`tests_manual/smoke_check_components_yaml.py` specifically so relay_map.yaml
can never affect that config-mirror validation.

**Roles** (`supply`, `fuel`, `oxidizer_o2`, `oxidizer_n2`, plus
`oxidizer_air` used by `V4`) are how the GUI decides which valves to offer for
which job, replacing what used to be hardcoded valve lists
(`FUEL_VALVES`/`O2_VALVE`/`N2_VALVE`/`_SUPPLY_VALVES`) in `core/combustion.py`
and the sweep/recipe panels. `Hardware.by_role(role)` returns every label
carrying that role (components.yaml order); `role_holder(role)` is for the
three singleton roles in `core/relay_map.py::SINGLETON_ROLES =
("oxidizer_o2", "oxidizer_n2", "oxidizer_air")` and logs (doesn't raise) if
more than one component claims one.

**`core/relay_map.py`** (not in `hardware/`, but the override layer's other
half) owns: `default_path()`, `load()`/`save()`/`clear()` for the YAML file
itself, and **validation** — `validate(assignments)` (range 1–32, no
duplicate relay across the whole assignment) and `validate_valve_types()`
(must be one of `VALVE_TYPES = ("motor_ball", "solenoid")`) — both raise
`RelayMapError` listing every problem at once. The Relay Map GUI tab calls
`relay_map.validate(...)` + `.validate_valve_types(...)` **before** calling
`Hardware.apply_map(relays, roles, valve_types)`, which is what makes
Save & Apply take effect on the live registry with no restart — components
are only ever reassigned while automation is idle (the tab locks during a
run), so nothing changes relay mid-actuation.

**Valve-type-driven timing** (`_apply_valve_delay`, called at load, at
override-apply, and again from `apply_map` if valve_types changed): motor-ball
valves get `open_delay_sec`/`close_delay_sec` from
`timings.yaml: global.motor_valve_open_sec` /
`_close_sec` (fallback constants `_DEFAULT_MOTOR_OPEN_SEC` /
`_DEFAULT_MOTOR_CLOSE_SEC = 15` if `timings.yaml` doesn't define the keys);
everything else (solenoids MFGV/LCV, non-valve kinds) gets `0.0`. This is *why*
MFGV/LCV are the ones the PID dosing loop modulates in Appendix F/G — they're
the only valves with no travel-time wait.

**SPT gauge selection** is a small parallel mechanism: `Hardware._spt_gauge`
(loaded from `config/spt_gauge.yaml` via `core/sensor_prefs.py`) picks which
physical gauge `hw["SPT"].read()` actually calls, live-swappable via
`set_spt_gauge()` with no component rebuild (the `_build_sensor()` closure
reads `self._spt_gauge` fresh every call).

---

## 4. Sensor architecture (`sensors.py`)

`SensorHub` wraps the three real gauge classes and exposes them by name
(`"baritron"`, `"mensor"`, `"omega"`). The procedure doc only ever says "SPT"
(static pressure transducer) without pinning down which physical gauge is
authoritative, so the hub exposes all three and callers pick — `hw["SPT"]`'s
reader (built in `registry.py::_build_sensor`) calls
`hub.read(spt_gauge)` if the operator has selected one of this sensor's valid
`sensor_backends`, else `hub.read_primary(backends)`, which returns the first
successful reading in `_DEFAULT_PREFERENCE = ["mensor", "baritron", "omega"]`
order (or a caller-narrowed subset, preference order preserved,
`_ordered()`).

**Construction is lazy per-gauge** (`_get_gauge(name)`, cached in
`self._gauges`): a gauge object (and therefore its serial port / camera) is
only opened the first time it's actually read, not at `SensorHub.__init__`.
Each gauge has its own `threading.Lock` (`self._locks[name]`) since the
underlying serial/camera I/O is not reentrant.

**`simulate=True`** short-circuits `read()` entirely — returns
`self._sim_values.get(gauge_name)` (default `760.0` Torr for every gauge,
settable via `set_simulated_value()`) and never calls `_import_gauges()` at
all.

### The cross-repo import

`_import_gauges()` (lines 28–32) is the deliberate architectural seam:

```python
_PRESSURE_SENSORS_DIR = (
    Path(__file__).resolve().parent.parent.parent / "2LManualProgram" / "Pressure Sensors"
)

def _import_gauges():
    if str(_PRESSURE_SENSORS_DIR) not in sys.path:
        sys.path.insert(0, str(_PRESSURE_SENSORS_DIR))
    import baritronMensorClasses as g
    return g
```

It reaches sideways out of `2LAutomatedProgram` into
`2LManualProgram/Pressure Sensors/baritronMensorClasses.py` — a file owned by
the other collaborator on this repo (`2LManualProgram` is Michael's,
`2LAutomatedProgram` is Ben's, per the repo-split memory) — via a `sys.path`
insert, the same convention `control_gui.py` itself uses to reach the same
file, and the same convention `hardware/relay_link.py` uses to reach
`control_gui.py`. What's imported: three classes —

- **`BaratronGauge(port_input: int)`** — MKS Baratron over serial
  (`?AV1\r` query, 9600 baud, 7E1); `read_pressure() -> float | None` in Torr.
- **`MensorCPT6100Gauge(port="COM1", address="*", native_unit="kpa")`** —
  Mensor CPT6100 over serial; `read_pressure_torr()` (note: different method
  name than the other two — `SensorHub.read()` special-cases `mensor` for
  this) converts via `TO_TORR_MULTIPLIERS`.
  `MensorCPT6100Gauge.TO_TORR_MULTIPLIERS["psi"] = 51.714932572` — cf. the DPT's
  own `PSI_TO_TORR = 51.71493` constant (`dpt.py`); the two are independently
  defined and agree to 6 significant figures but are **not the same constant
  object** — a future refactor could unify them, but note they currently
  live in two different files with two different owners.
- **`OmegaGauge(camera_index=1)`** — camera-OCR gauge (OpenCV +
  numpy); `read_pressure() -> float | None` in Torr.

**Why the import is lazy** (per this file's and the README's stated
reasoning): `pyserial` (Baratron/Mensor), `opencv-python` + `numpy` (Omega
camera OCR) are **never imported by name anywhere in `2LAutomatedProgram`**
— the only path to them is this lazy import, gated behind `SensorHub`
actually constructing a real (non-simulated) gauge on first read. That means
`--simulate` runs, and `tests_manual/smoke_check_components_yaml.py` (which
loads the full component tree), work on a machine with **none** of
`pyserial`/`opencv-python`/`numpy`/`nidaqmx` installed — only `PySide6`,
`pyyaml`, `matplotlib` are needed for those. Real-hardware runs additionally
need `pyserial`, `opencv-python`, `numpy` (gauges) and `nidaqmx` (DPT +
ignition, lazy-imported separately in `dpt.py`/`hvps_ignition_stub.py`, see
section 5/6).

`release()` calls `.release()` on every constructed gauge if it defines one
(swallows exceptions) and clears the cache — used at shutdown to free
serial/camera handles.

---

## 5. The DPT (`dpt.py`)

**Signal path:** PCB piezo → PCB signal conditioner → NI-cDAQ analog voltage
input (`DEFAULT_CHANNEL = "cDAQ1Mod1/ai0"`). This is a plain AI **voltage**
channel, not IEPE — the conditioner has already done charge-to-voltage —
matching `2LManualProgram/DAQ/dynOverTime.py`, from which the calibration
constants are copied: `DEFAULT_SENSITIVITY_MV_PER_PSI = 10.22` (mV/psi),
`PSI_TO_TORR = 51.71493`. `torr_per_volt(sensitivity_mv_per_psi)` computes
`(1000.0 / sensitivity_mv_per_psi) * PSI_TO_TORR` ≈ 5060 Torr/V, exposed as
`DptConfig.multiplier`. Wiring facts (`channel`, `sensitivity_mv_per_psi`)
load from `components.yaml`'s `DPT` entry; sampling/tuning
(`sample_rate_hz`, adaptive-stop thresholds) load from `timings.yaml`'s `dpt:`
section — both via `load_config(timings, components_path)`, which tolerates
a partial/missing config by falling back to `DptConfig`'s dataclass defaults.

**`nidaqmx` is lazy-imported** (`_import_nidaqmx()`, raises
`DptUnavailableError` on `ImportError`), exactly like the gauge imports in
`sensors.py`, so `--simulate` and the config smoke tests run with no NI driver
installed.

**AC-coupling and the two baselining strategies.** The sensor measures
pressure *change*, not absolute pressure (that's SPT's job) — it drifts, and
0 V is wherever it happened to be last zeroed, not vacuum or atmosphere. Two
consumers, two different baselines:

1. **`DptSensor`** (live tile / `hw["DPT"].read()`) — an `SC` subclass.
   `zero()` averages `zero_samples` (default 100) raw-voltage reads into
   `self._offset_v` and sets `self._zeroed = True`; `_read_impl()` (the
   `SC` reader) returns `(volts - offset_v) * multiplier`, or `None` (never
   raises — the GUI polls on a timer) if the DAQ can't be reached, logging the
   failure only once (`self._warned`) until a subsequent read succeeds.
   `read_or_raise()` is the raising variant for callers that structurally
   need a value. This baseline is a **live zero point** — stale unless
   re-zeroed, and shown in the GUI as "not zeroed — drift-relative" until the
   operator presses Zero.
2. **`DptRecorder`** (ignition shot, or the manual Trigger button) — derives
   its baseline from the **pre-trigger samples of the capture itself**
   (`_to_trace()`: `baseline = fmean(volts[:pretrigger_samples])`). This is
   what ProcedureV3's "triggers DAQ with a 15 ms head start" is for
   (`head_start_ms`, sourced from `timings.yaml`'s
   `ignition_post_ignition.daq_head_start_ms` — a shot property, not a
   transducer property, hence read from a different section than the rest of
   `DptConfig`). Those pre-event milliseconds are the only baseline
   contemporaneous with the event, so a stale live-zero or wherever the piezo
   happened to be resting can't throw off the trace. Needs no `zero()` call
   and can't go stale.

**Adaptive capture length** (`DptRecorder._collect_adaptive`, called from
`read_capture()`): not a fixed window — a combustion event's duration isn't
known ahead of time. Streams samples in `poll_chunk_ms` (5 ms) chunks. State
machine: (1) fill the pretrigger baseline window (`pretrigger_samples`) before
judging anything; (2) `rise_started` flips true once
`|window_pressures[-1]| > rise_threshold` (`noise * rise_threshold_sigma`,
same 3×-noise idea the ignition phase uses to call a shot a dud); (3) once
started, compute the **least-squares slope** (`_lstsq_slope`, deliberately a
regression over the whole `settle_window_ms` trailing window rather than a
two-point difference, which would be dominated by single-sample noise) scaled
to Torr/s; when `|slope| < settle_slope_torr_per_s` for a sustained
`settle_hold_ms` (`flat_run` counter, reset whenever the slope isn't flat —
this is what keeps a momentary lull mid-rise, e.g. a two-stage burn, from
ending the capture early), stop with `stop_reason = "settled"`. A
`max_capture_sec` safety cap (dataclass default 3.0 s; the README's DPT
section quotes "2 s" as a rough figure — the live `config/timings.yaml`
currently sets `dpt.max_capture_sec: 3.0`, matching the dataclass, so treat
3.0 s as current truth) stops it regardless if the signal never settles,
`stop_reason = "max_duration"`. Similarly `sample_rate_hz`: the dataclass
default and README both say 4 kHz, but the live `config/timings.yaml` has
`dpt.sample_rate_hz: 10000` (10 kHz) — **always check `timings.yaml` directly
rather than trusting the code/README defaults**, since both are just
fallbacks for a key that's absent.
`cancel()` (settable from another thread, e.g. a GUI Stop button) sets
`stop_reason = "cancelled"` at the next chunk boundary.

`arm()`/`read_capture()` are split so the DAQ can be running **before** the
triggering event — `arm()` starts a `CONTINUOUS` (not `FINITE`) nidaqmx task
(capture length is decided at read time, not fixed up front —
`samps_per_chan=cfg.max_samples` only sizes the driver's circular buffer);
`read_capture()` blocks until settled/capped/cancelled, always releases the
task in a `finally` (`_close_locked()`) even on error — an un-closed task
holds the channel reserved and breaks every subsequent trial. `arm()` itself
also guarantees no half-built task leaks on a construction failure. `abort()`
releases without reading (shot abandoned).

Each `DptTrace` (`peak_torr`, `time_to_peak_ms`, `baseline_noise_torr`,
`summary()`) is written to **`data/dpt/<tag>_<timestamp>.csv`**
(`save_trace()` / `DptTrace.save_csv()`) as `time_s, voltage_v, pressure_torr`
with `t=0` at the trigger instant (pretrigger samples carry negative times).
`tag` is `"trialN"` for an ignition shot, `"manual"` for the GUI Trigger
button, `"manual_ignite"` for a manual IGT_IGB energize, `"discharge"` for
Appendix I's capacitor dump — see `hvps_ignition_stub.py::_discharge`.

`_simulate=True` fakes both the live read (`0.002 * sin(phase)`, a slowly
wandering millivolt-scale rest signal) and the capture
(`_simulated_chunk()` — a fast-rise/slow-decay closed-vessel-burn shape, ~300
Torr peak) so simulate runs exercise the same conversion/summary/settle code
paths as real hardware, just with synthetic samples.

---

## 6. The ignition stub (`hvps_ignition_stub.py`)

Two physically separate circuits, both driven from `IgnitionSystem`:

1. **HVPS on/off** — an ordinary Modbus relay (relay 29, `components.yaml`'s
   `HVPS` entry, `kind: placeholder_actuator`), actuated through the normal
   component layer exactly like a valve: `IgnitionSystem.hvps_on()` /
   `hvps_off()` just call `hvps_component.elevate()`/`.default()`.
   **This part is fully real.**
2. **Charge voltage + discharge relay** — two NI-cDAQ lines, *not* among the
   32 Modbus relays:
   - `set_charge_voltage(voltage_kv)` writes an analog voltage
     (`voltage_kv * (lv_max_v / hv_max_kv)`, default scale 5.1 V ↔ 15 kV) to
     `DEFAULT_VOLTAGE_CHANNEL = "cDAQ1Mod5/ao0"`, ported from
     `2LManualProgram/DAQ/voltageOut.py`. **Real**, raises `ValueError` if
     `voltage_kv` is outside `[0, hv_max_kv]`.
   - the internal discharge relay, `DEFAULT_RELAY_CHANNEL =
     "cDAQ1Mod4/port0/line0"`, ported from
     `2LManualProgram/DAQ/digitalOutput.py`: **de-energized (False) = capacitors
     charging**, **energized (True) = capacitors discharge = spark**.
     `_set_relay()` is real; `trigger()` (pulses `discharge_pulse_ms`, default
     100 ms), `discharge_capacitor()` (Appendix I — holds
     `discharge_hold_sec`, default 3.0 s, to fully dump the bank before a
     capacitor swap — same relay action as `trigger()`, just held longer for a
     different reason), and `energize_relay()`/`de_energize_relay()` (manual
     control, `gui/manual_control_panel.py`'s IGT_IGB button — holds
     indefinitely until explicitly de-energized) are all **real**, all
     routed through `_discharge()`.

**Still stubbed:** `read_voltage()` and `read_current_draw()` both
unconditionally `raise NotImplementedError` — quoting the module docstring,
*"Neither 2LManualProgram/DAQ script reads anything back — there is no
readback hardware or calibration to port yet. When that sensor exists, this
is the file to fill in."* There is currently **no HVPS voltage/current
readback sensor wired to anything** — a future session adding it needs to (a)
determine the actual readback channel/calibration (none exists to port from,
unlike everything else in this file), (b) implement the two methods, and (c)
update whatever calls currently catch `NotImplementedError` around them (see
`procedures/master_phases/ignition_post_ignition.py` and
`procedures/appendix/change_capacitor_bank.py`, both of which import
`IgnitionUnavailableError` specifically and are written to catch the ignition
phase's failure rather than crash the run — check whether they also need to
special-case `NotImplementedError` from a future readback call, or whether
that's left to whoever fills the methods in).

**DPT integration is the single choke point for arming a capture around
*every* discharge**, not just the automated ignition shot: `_discharge()`
(private, called by all four public discharge-triggering methods above) calls
`_arm_dpt()` before energizing the relay (waiting `daq_head_start_ms`, same
key `dpt.py` reads, so the two share one "how long before the spark" fact),
and `_read_dpt(tag)` after, unconditionally in a `finally`. A DPT failure
never blocks the discharge — logged and treated as "no trace this shot," per
the same philosophy as everywhere else in this codebase: refusing to fire an
already-charged capacitor bank is worse than losing a measurement. This means
**a manual flick of the IGT_IGB button from the GUI now also records a DPT
trace** (`tag="manual_ignite"`), which previously recorded nothing.

`IgnitionSystem` is constructed once in `gui/main_window_support.py`'s
`build_engine_stack()` with the recorder bound at construction (not only via
`ctx.dpt_recorder`) specifically so a manual energize gets the same head start
as an automated shot.

**What a future session needs before wiring up the real spark circuit's
readback:** the relay/voltage-channel wiring itself (`components.yaml`'s
`IGT_IGB` entry: `daq_relay_channel`, `daq_voltage_channel`, `lv_max_v`,
`hv_max_kv`) is already correct and live — nothing to redo there. Only the
readback sensor is missing.

---

## 7. Locking / safety infrastructure

### `instance_lock.py` — cross-process hardware lock

`HardwareLock` — an OS-level advisory lock on a **shared, well-known file**:
`2LManualProgram/.hardware.lock` (note: lives in the *sibling* repo tree, not
under `2LAutomatedProgram/`). Purpose (module docstring): the automated GUI
and `2LManualProgram/control_gui.py` must never drive the relay hardware at
the same time — both pulse the watchdog and open sockets to the same two relay
modules, which would corrupt relay state. `acquire()` opens the file (`"a+"`)
and takes an OS byte-range lock — `msvcrt.locking(..., LK_NBLCK, 1)` on
Windows, `fcntl.flock(..., LOCK_EX | LOCK_NB)` on POSIX — raising
`HardwareBusyError` if another process already holds it. **No stale-lockfile
problem**: the OS releases the lock automatically on process exit *or crash*,
so there's nothing to clean up by hand. Usable as a context manager
(`with HardwareLock(): ...`). `main.py` acquires it only when **not**
`--simulate` (simulate mode never touches real hardware, so contention is
moot) and releases it in a `finally` around `app.exec()`.

### `watchdog.py` — relay-controller keepalive

`WatchdogPulser` — the relay controller **locks out all relay commands**
unless relay 32 is toggled at least once a minute. This class runs that pulse
on its own daemon thread: ON for `on_sec` (default 0.25 s), OFF for `off_sec`
(default 44.75 s), forever, until `stop()`. Same logic
`control_gui.py::MainWindow._watchdog_loop` implements, extracted so it runs
identically whether launched from the GUI or `run_headless.py`. Timings come
from `timings.yaml`'s `global` section (`watchdog_on_sec`/`watchdog_off_sec`),
falling back to the hardcoded defaults matching `control_gui.py`'s own. Relay
32 (`WATCHDOG_RELAY_NUM`) is the same relay `components.yaml`'s `WD` entry
documents and explicitly excludes from the component tree (`kind: reserved`)
— **the watchdog relay is never touched through the `Hardware` registry, only
through this dedicated pulser**, so it can never accidentally be closed by an
abort/close_many sweep or shown on the manual control panel.

---

## 8. Cross-component connections

**Importers of `hardware.*`** (grep across the whole `2LAutomatedProgram`
tree):

- `main.py` — `hardware.instance_lock` only (acquire/release around the Qt
  event loop).
- `run_headless.py` — same, `hardware.instance_lock`.
- `gui/main_window_support.py::build_engine_stack()` — the **one place**
  that constructs the whole hardware stack: `SensorHub`, `DptSensor`,
  `DptRecorder`, `Hardware`, `IgnitionSystem`, `WatchdogPulser`, and picks
  `RelayBackend` vs. `SimulatedRelayBackend` based on `simulate`. Both
  `main.py`'s GUI path and `run_headless.py` go through this one factory, so
  there is exactly one wiring to keep correct.
- `gui/actuation.py` — imports `ManualAC`, `PlaceholderActuator` from
  `hardware.components` directly, to special-case how the schematic panel
  paints those component kinds (manual valves: blue, operator-only position;
  a `PlaceholderActuator` with `relay_num is None`, i.e. `IGT_IGB`: routed
  through the bound `IgnitionSystem` instead of a relay write). This is the
  main consumer of the `AC.flow_position`/`passes_flow` distinction described
  in section 2.
- `procedures/master_phases/ignition_post_ignition.py` and
  `procedures/appendix/change_capacitor_bank.py` — both import
  `IgnitionUnavailableError` from `hardware.hvps_ignition_stub` specifically
  to catch and surface a DAQ failure rather than crash the run (per the
  README: "the ignition phase catches and surfaces \[the stub's
  `NotImplementedError`\] rather than crashing the run" — note the catch
  target as written in code is the *unavailable* error, i.e. DAQ
  unreachability; a call to the still-stubbed `read_voltage()`/
  `read_current_draw()` would raise plain `NotImplementedError`, which is a
  different exception type — verify at these two call sites before assuming
  both are already handled if a future change starts calling those methods).
- `tests_manual/*` — several checks import `hardware.registry.Hardware`,
  `hardware.dpt`, `hardware.relay_link` directly to test the layer in
  isolation (`check_dpt.py`, `check_relay_map.py`,
  `smoke_check_components_yaml.py`, `check_close_many.py`,
  `check_manual_actuation.py`, `check_fill_control.py`,
  `check_flow_animation.py`, `check_mixing_volume.py`,
  `check_schematic_panel.py`, `run_appendix_simulated.py`,
  `run_master_phase_simulated.py`) — see section 10.

**What `core/` calls into here:** not directly by import — `core/` modules
(`core/relay_map.py`, `core/sensor_prefs.py`, `core/combustion.py`, etc.)
generally take a `Hardware` instance or its `by_role()`/`role_holder()` output
as a parameter rather than importing `hardware.*` themselves.
`core/relay_map.py` is the other half of the override mechanism described in
section 3, but it never imports anything from `hardware/` — the dependency
runs the other direction (`hardware/registry.py` imports `core.relay_map` and
`core.sensor_prefs`).

**What `procedures/` calls into here:** procedure/appendix code operates
exclusively on `hw[label]` objects obtained through `RunContext`/`ctx.hw` (not
shown in this directory — see `procedures/`), plus the two exception-type
imports noted above. Appendix bodies never construct `hardware.*` objects
themselves.

**What `gui/` calls into here:** `gui/main_window_support.py` (construction,
above) and `gui/actuation.py` (schematic-panel rendering, above) are the two
direct importers; other `gui/*.py` panels (manual control, sensor deck, relay
map tab) reach hardware only through the `Hardware`/`IgnitionSystem`/
`DptSensor`/`DptRecorder` instances handed to them by `MainWindow`, which got
them from `build_engine_stack()`.

**The one confirmed cross-repo dependency:** `hardware/sensors.py` →
`2LManualProgram/Pressure Sensors/baritronMensorClasses.py` (section 4). A
second, closely related sideways reach exists in `hardware/relay_link.py` →
`2LManualProgram/GUI/control_gui.py` (for `control_relay()`/
`close_relay_connections()`), and `hardware/instance_lock.py` points at a file
(`.hardware.lock`) that physically lives under `2LManualProgram/`. All three
use the identical `sys.path.insert` + lazy-import convention. Per the repo
memory: Ben owns `2LAutomatedProgram`, Michael owns `2LManualProgram`; a
`git pull` once clobbered the automated-GUI subtree, so treat anything under
`2LManualProgram/` as read-only from this side unless the user explicitly
asks otherwise.

---

## 9. Gotchas / invariants / known-incomplete pieces

- **Pressure ceilings are enforced in `core/`/`procedures/`, not in
  `hardware/`.** `hardware/` has no notion of `ABSOLUTE_PRESSURE_CEILING_TORR`
  — that check lives in `core/fill_test_runner.py` and is applied by callers
  (`core.sensing.dose_to_pressure`, `FillTestRunner.dose_only()`,
  `core/mixing_volume_runner.py`) against the **raw** SPT reading. If you add
  a new code path that actuates a gas valve directly through `hw[...]`,
  it does **not** get ceiling protection for free — that has to be added at
  the call site, not assumed to live in this layer.
- **Relay writes are write-only / no coil readback.** Every "is this
  open/closed" answer anywhere in the program (`is_elevated`,
  `is_default_state()`, `flow_position`) is a model of the *last commanded
  state*, never a hardware-confirmed one. A bug that silently drops a relay
  write (e.g. `RelayBackend.set()` swallowing an exception incorrectly) would
  be invisible to every consumer of these properties. Don't add caching or
  logic anywhere in `components.py`/`relay_link.py` that could make a
  commanded-but-unacknowledged write look acknowledged — the `relay_link.py`
  docstring is explicit that this must never happen even by accident.
- **The ignition circuit is only half real.** HVPS relay, charge-voltage set,
  and both discharge paths (`trigger()`, `discharge_capacitor()`,
  `energize_relay()`) are live; `read_voltage()`/`read_current_draw()` are
  `NotImplementedError` placeholders with **no readback hardware yet** — there
  is nothing to port from `2LManualProgram/DAQ/` for these two, unlike
  everything else in the file (which quotes exact source scripts:
  `voltageOut.py`, `digitalOutput.py`). Do not assume a calibration constant
  exists for this readback; none has been characterized.
- **V3/V7/V8 relays (19–21) are placeholders**, not real wiring — ProcedureV3
  Table 1 lists them "N/A" (unwired); `components.yaml` assigns the next free
  relay numbers purely so the procedure is runnable end to end. A future
  session must not assume relays 19–21 correspond to anything physical until
  the Relay Map tab (or a `components.yaml` edit) reflects real wiring.
- **`2LManualProgram/GUI/control_gui.py`'s `RELAY_LABELS` is stale relative to
  ProcedureV3** — it still shows relay 3 as `"V3 (R3)"` (V3 in this repo now
  wants relay 19; relay 3 belongs to `LCV`) and has no entries for relays
  17–21 at all. `tests_manual/smoke_check_components_yaml.py` reports this as
  **warnings, not failures**, because `control_gui.py` belongs to Michael's
  side of the split — do not "fix" it from this side without asking.
  `sensitivity_mv_per_psi`/`PSI_TO_TORR` constants living independently in
  `dpt.py` and `baritronMensorClasses.py`'s Mensor multiplier table are a
  similar (smaller) instance of duplicated cross-repo constants — see section
  4.
- **Simulate/real mode assumptions that would misbehave if violated:**
  - `SensorHub(simulate=True)` never calls `_import_gauges()`; if a future
    change makes `read()` call `_get_gauge()` even in simulate mode (e.g. by
    refactoring the `if self._simulate: return ...` early-return away), it
    would import `pyserial`/`opencv-python`/`numpy` at simulate time, breaking
    the "runs anywhere" promise the whole layer is built on.
  - Same for `DptSensor`/`DptRecorder`'s `self._simulate` checks in
    `_read_voltage()`/`arm()`/`_collect_adaptive()` — they must stay ahead of
    any `_import_nidaqmx()` call.
  - `Hardware(apply_overrides=False)` (used only by
    `smoke_check_components_yaml.py`) must keep meaning "ProcedureV3 mirror,
    untouched by any local relay_map.yaml" — that test's entire premise
    depends on it.
  - `close_many()`'s concurrency assumes closing valve A never depends on
    valve B's travel completing first — true for this rig's plumbing today
    (independent motors on independent relays); would need reconsideration if
    a future valve addition has a real physical interlock.
  - `AC.bind_context(ctx)` not being called (e.g. a test stub without a
    `bind_actuation_lock`) is treated as "no automation" — the *conservative*
    default (full travel wait, not skipped) — never silently assume the
    opposite.

---

## 10. Where to look to verify a change

Three `tests_manual/` scripts are the most direct check on `hardware/` itself
(a separate handoff doc covers `tests_manual/` in full):

- `python -m tests_manual.check_dpt` — DPT calibration (volts→Torr against
  `dynOverTime.py`'s constants) and capture behavior (pretrigger-window
  baselining, peak/time-to-peak from the trigger instant, task always
  released including on failure, missing-driver degrades to `None` not a
  raise). Runs with no DAQ attached.
- `python -m tests_manual.check_relay_map` — the relay/role override layer
  end to end: missing override file ⇒ exactly ProcedureV3 Table 1; overrides
  win but `procedure_relay` survives for reset; actuation goes to the
  *overridden* relay; collisions/out-of-range rejected before save; a corrupt
  override file falls back to defaults rather than failing startup. No
  hardware, no Qt, a fake backend and a temp override file.
- `python -m tests_manual.smoke_check_components_yaml` — validates
  `config/components.yaml` in isolation (`apply_overrides=False`): unique/
  in-range relay numbers, `default_state`/`elevated_state` presence, role
  legality and singleton-role uniqueness, registry loads cleanly against a
  fake backend, and the relay/label cross-check against
  `2LManualProgram/GUI/control_gui.py`'s `RELAY_LABELS` (warnings only, see
  section 9).

Also relevant when changing this layer: `check_close_many.py` (concurrent
close on abort), `check_manual_actuation.py` (one state machine per window,
no unconfirmed-position claims — exercises `flow_position`/`passes_flow`),
`check_fill_control.py` (exercises `Hardware.actuation_lock` contention
directly), `check_schematic_panel.py`/`check_flow_animation.py` (exercise
`gui/actuation.py`'s consumption of `AC` state, offscreen Qt),
`run_appendix_simulated.py <name> --simulate` and
`run_master_phase_simulated.py` (full engine runs against
`SimulatedRelayBackend`, the broadest end-to-end check that this layer's
simulate path still matches what `procedures/` expects).
