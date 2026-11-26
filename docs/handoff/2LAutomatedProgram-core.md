# Handoff: `2LAutomatedProgram/core/`

Audience: a future AI coding session with no prior context on this repo.
Ground yourself first in `2LAutomatedProgram/README.md` (long, narrative,
verified-accurate) for how the whole automated 2L combustion-chamber control
program fits together — relay map override layering, fill schemes, mixing
volume physics, ignition energy lookup, MIE model, DPT. This doc covers only
`2LAutomatedProgram/core/`, the domain-logic layer, in the kind of file-by-file
and invariant-by-invariant detail a session needs before touching this code.

## 1. What this layer is for

`core/` sits between `hardware/` (device I/O — relays, sensors, DAQ) below it
and `procedures/`/`gui/` (orchestration and UI) above it. Nothing in `core/`
talks to Qt, and nothing in `core/` talks to a real relay or serial port
directly — it is handed `Hardware`/component objects and sensor objects by
callers and operates on them through their public interface (`.open()`,
`.read()`, `.elevate()`, `.default()`, `hw["LABEL"]`, `hw.by_role(...)`).
`core/` is where the actual physics, math, control theory and business rules
of the experiment live: stoichiometry (`combustion.py`), closed-loop valve
control (`fill_control.py`, `fill_test_runner.py`), MIE interpolation
(`mie_model.py`, `ignition.py`), dead-volume calibration (`mixing_volume.py`,
`mixing_volume_runner.py`), and the safety invariants that must hold no matter
which appendix or GUI tab is driving (`safety.py`, the pressure ceiling in
`fill_test_runner.py`).

`procedures/` (appendix functions, master phases, `ProcedureEngine`, job
queue) is the orchestration layer that sequences calls into `core/` and
`hardware/` according to ProcedureV3. `gui/` is presentation: it builds forms
from `core/` data structures (e.g. `ControllerParam` → spinboxes), displays
`core/` state (the ignition table, fill scheme), and drives long operations on
background threads that ultimately call into `core/` runners. The three-layer
rule that keeps a procedure revision from touching Python: **timings/thresholds
→ `config/timings.yaml`**, **wiring/roles → `config/components.yaml`` +
`config/relay_map.yaml`**, **appendix identity/order →
`procedures/appendix_map.py``**, and **device behavior → `hardware/`**. `core/`
is what those config seams and the appendix bodies actually call through.

## 2. File-by-file breakdown

### `context.py` — `RunContext`, the object every procedure function receives

`RunContext(timings, *, simulate=False, log_fn=None, narrate_fn=None,
prompt_fn=None, error_fn=None, skip_waits=False, ignition=None,
dpt_recorder=None, ignition_table=None)`. Carries:
- `ctx.timings` — this run's (possibly overridden, see `merge_timings` below)
  copy of `timings.yaml`; `ctx.t(section)` is a KeyError-with-context shorthand.
- `ctx.log/narrate/error/prompt` — output/interaction callbacks that decouple
  procedure code from GUI vs. CLI. `prompt()` blocks the **worker thread**
  until acknowledged (`threading.Event`), polling `ctx._abort` every 0.1s so
  an abort during a prompt raises `AbortedProcedure`.
- `ctx.sleep(seconds)` — interruptible; short-circuits instantly if
  `skip_waits` or `seconds<=0`; raises `AbortedProcedure` if aborted mid-wait.
- `ctx.check_abort()` / `ctx.request_abort()` / `ctx.clear_abort()` /
  `ctx.aborted` — the abort flag (a `threading.Event`), checked cooperatively
  everywhere in `core/` and `procedures/`.
- `ctx.step_results` / `ctx.last_step_result` — populated by
  `ProcedureEngine._run_job_locked`/`_run_job` (see `procedures/engine.py`
  line ~237, ~316), keyed by `StepSpec.id`, cleared per job. This is how a
  measurement job (e.g. mixing-volume) reads what an *appendix step actually
  measured* (Appendix D's achieved vacuum, G's settled fill, E's settled
  post-mix pressure) instead of re-reading the sensor later and getting a
  different, later-settled number.
- `ctx.ignition` / `ctx.dpt_recorder` / `ctx.ignition_table` — optional
  references to the `IgnitionSystem`, `DptRecorder` (`hardware/dpt.py`), and
  the shared `IgnitionEnergyTable` (`core/ignition.py`), so procedure steps
  can reach them without build-time coupling. `ctx.ignition_table` is the
  **write path** a future MIE-bracketing test will use
  (`ctx.ignition_table.record_measurement(...)`).
- `ctx.bind_actuation_lock(lock)` / `ctx.pause_for_actuation(seconds)` — see
  §5 (Gotchas) for the non-obvious logic here; this is what lets a motor-ball
  valve's travel-time wait tell an automated wait apart from a manual click,
  from inside `hardware/components.py`.

Module-level `merge_timings(base, overrides)` — flat `"section.key"` string
keys → merged **copy** of a nested timings dict; never mutates `base`; used by
`gui/timing_overrides_panel.py`-sourced per-job overrides and by
`mixing_volume_runner.py` to override `run_mixing_line.mix_duration_sec` for
one measurement run only.

`AbortedProcedure(Exception)` — the one exception every sleep/prompt/dose loop
in this codebase raises on abort; caught at the boundaries (`ProcedureEngine`,
`FillTestRunner`, `MixingVolumeRunner`) and treated as a clean stop, not an
error.

**Consumers**: `hardware/registry.py::Hardware.bind_context` calls
`ctx.bind_actuation_lock(self.actuation_lock)` and propagates the context to
every component's own `bind_context`. `procedures/engine.py::ProcedureEngine`
constructs and owns the long-lived `RunContext` for automated runs, swaps
`ctx.timings` in/out per job via `merge_timings`, and clears/sets
`ctx.step_results` per job. Every `procedures/appendix/*.py` function takes
`(hw, ctx, **kwargs)`. `core/mixing_volume_runner.py::MixingVolumeRunner`
builds its own bare `RunContext` (no `ignition`/`dpt_recorder` needed).

### `relay_map.py` — user overrides for relay numbers and valve roles

Three-layer override stack:
```
config/components.yaml   (procedure default, tracked in git, mirrors Table 1)
        |
config/relay_map.yaml    (local overrides, GUI-written; ONLY differing rows)
        |
Hardware registry (live)
```
`load(path=None) -> {"relays": {label: int|None}, "roles": {label: [str]},
"valve_types": {label: str}}` — always returns the full shape; a missing,
empty, or unparseable file all mean "no overrides" (parse errors are logged,
never raised — a corrupt local file must not block startup).
`save(relays, roles, path=None, valve_types=None)` writes only non-empty
sections, with a header explaining the file's provenance and how to reset.
`clear(path=None)` deletes the override file outright (this is deliberate: a
future procedure revision that moves a valve then takes effect immediately
instead of being masked by a stale override — see `save()`'s "only rows that
differ" rule for the same reasoning).
`validate(assignments)` / `validate_valve_types(valve_types)` raise
`RelayMapError` (a `ValueError` subclass) listing **every** problem at once
(range violations, duplicate relay assignment across labels, unknown valve
type) so the GUI can show them all rather than one save-attempt at a time.

Constants: `SINGLETON_ROLES = ("oxidizer_o2", "oxidizer_n2", "oxidizer_air")`,
`ALL_ROLES = ("supply", "fuel") + SINGLETON_ROLES`, `VALVE_TYPES =
("motor_ball", "solenoid")`, `MIN_RELAY=1`, `MAX_RELAY=32`. Note:
`oxidizer_air` is defined here and consumed by `combustion.py::air_valve()` /
`hw.role_holder("oxidizer_air")` for a single-valve "straight air" oxidizer
mode — README's role table only documents `supply`/`fuel`/`oxidizer_o2`/
`oxidizer_n2`, so `oxidizer_air` is a real but under-documented fourth role;
verify against `hardware/registry.py::Hardware.role_holder`/`by_role` if you
touch oxidizer role logic.

**Consumers**: `hardware/registry.py` imports `relay_map` (and
`sensor_prefs`) to build the live component registry at startup and to apply
a "Save & Apply" from the Relay Map tab with no restart.
`gui/relay_map_panel.py` is the GUI surface. `tests_manual/check_relay_map.py`
and `tests_manual/smoke_check_components_yaml.py` cover this layer.

### `combustion.py` — stoichiometry for the equivalence-ratio × pressure sweep

Turns a fuel blend + oxidizer O2 fraction + water fraction + (φ, P_total) into
per-valve partial pressures. Formula (see module docstring for full
derivation): `gammaXsum = Σ X[j]·γ[j]`; fuel j amount ∝ `X[j]·φ`; O2 amount =
`gammaXsum`; N2 amount = `(1/XO2ox − 1)·gammaXsum`; H2O amount =
`gammaXsum·(1/XO2ox)·XH2Oox/(1−XH2Oox)`; every amount scaled so the sum equals
`total_pressure_torr`.

Key pieces:
- `GammaTable` — loads `config/fuels_gamma.csv` (`GammaTable.load(path)`),
  keyed by fuel `name`; `FuelEntry(name, chemical_name, numH, numF, gamma,
  mw)`. `write_gamma_csv(path, rows)` is the GUI editor's save path.
- `fuel_valves(hw=None)` / `o2_valve(hw=None)` / `n2_valve(hw=None)` /
  `air_valve(hw=None)` — resolve valve assignment from `hw.by_role("fuel")`
  / `hw.role_holder("oxidizer_o2"/"oxidizer_n2"/"oxidizer_air")` when a
  `Hardware` registry is given, else fall back to
  `DEFAULT_FUEL_VALVES = ["V2","V3","V7","V8"]`,
  `DEFAULT_O2_VALVE="V5"`, `DEFAULT_N2_VALVE="V6"`, `DEFAULT_AIR_VALVE="V4"`
  (these fallbacks exist only for headless math checks/doctests with no
  registry; the real answer always comes from roles so a Relay Map edit
  changes the sweep too).
- `compute_grid_point(*, phi, total_pressure_torr, fuels, x_o2_ox, x_h2o_ox,
  gamma_table, o2_valve=None, n2_valve=None, air_valve=None) -> GridPoint` —
  one sweep point's math; validates ranges and that active fuel mole
  fractions sum to 1.0 (±1e-6). `GridPoint.gas_targets()` returns
  `RecipeParams.gas_targets`-shaped list, sorted smallest→largest partial
  pressure (ProcedureV3 fills gases smallest first).
- `linspace(lo, hi, steps)` / `build_grid(...)` — the 2-D sweep generator
  behind the Equivalence Sweep tab's Preview Grid.

**Consumers**: `gui/sweep_builder_panel.py` (the Equivalence Sweep tab) is the
main caller of `build_grid`/`compute_grid_point`. `gui/gamma_table_dialog.py`
edits the CSV through `GammaTable`/`write_gamma_csv`.
`tests_manual/check_combustion.py` checks the formula against the raw math and
the textbook methane–air value (φ=1 → 9.5% fuel).

### `sensing.py` — sensor waits + `dose_to_pressure`, the metering hook

Generic interruptible/simulate-aware wait helpers, all taking `ctx` first so
they poll `ctx.check_abort()` and short-circuit under `ctx.simulate`:
`wait_until_below/above/near(ctx, sensor, threshold_or_target, ...)`,
`wait_until_steady(ctx, sensor, rate_threshold_per_min, log_interval,
timeout=None)` (logs every `log_interval`s, as ProcedureV3 requires during
stabilization), `measure_leak_rate(ctx, sensor, duration_sec)`.

`dose_to_pressure(ctx, valve, sensor, target_pressure, *, tolerance=0.5,
timeout=None, scheme_path=None)` is **the** metering primitive every appendix
that fills to a pressure calls (Appendix F Add Liquid Reactants via LCV,
Appendix G Add Gas Reactants via MFGV). It does **not** implement a fill loop
itself: it loads the operator's saved active fill scheme
(`fill_scheme_prefs.load()`), builds the corresponding `FillController`
(`active.build()`), wraps it in a `FillTestConfig`, and drives
`FillTestRunner(None, cfg, controller, ...).dose_only(valve, sensor)` — the
exact same control loop, PWM and pulse realization the Fill Testing tab tunes
against. `tolerance`/`timeout` are **appendix-owned** (`timings.yaml`'s
`dose_tolerance_torr`/`dose_timeout_sec`) and always override whatever the
saved scheme file says. Raises `TimeoutError`, `FillTestCeilingBreach`,
`RuntimeError`, or `AbortedProcedure` depending on `result.stopped_reason`;
returns the final pressure for a `"settled"` or `"plateaued"` (out-of-tolerance
overshoot, valve already shut, nothing more this call can do) result.
`ctx.simulate` short-circuits the whole thing to a single `sensor.read()`.

**Consumers**: `procedures/appendix/add_gas_reactants.py`,
`procedures/appendix/add_liquid_reactants.py` call `dose_to_pressure`
directly; nothing else does (by design — see README's "PID fill control").

### `fill_control.py` — the 8 solenoid control schemes + `ControllerParam`

`ControllerParam(key, label, default, minimum=0.0, maximum=1000.0,
decimals=4, step=0.01, suffix="", tooltip="")` — a frozen dataclass; every
tunable knob on every scheme is declared once this way, and the GUI builds a
form from `cls.PARAMS` with no per-scheme UI code (`gui/fill_test_panel.py`).

`FillController` base: `.values` dict seeded from `PARAMS` defaults +
constructor overrides; `.reset()` (clears integrator/history, called once per
run); `.compute(*, pressure, target, dt, elapsed) -> duty[0,1]` (duty-mode
schemes); `.output_mode` is `"duty"` or `"pulse"`.

**Duty (PWM) schemes** — assume duty meters flow (false on the real valve, see
below, but still useful/comparable in simulation and as a baseline):
- `BangBangController` (`"bang_bang"`) — full-open until `band_torr` from
  target then shut. The naive baseline and `fill_scheme_prefs.FALLBACK_SCHEME`.
- `OverdampedPIDController` (`"overdamped_pid"`) — Kp/Ki/Kd → duty, `duty_max`
  cap, anti-windup clamp; integral **frozen and duty forced 0** once past
  target — no gain combination can reopen the valve.
- `StagedApproachController` (`"staged"`) — coarse duty above
  `coarse_threshold_torr`, tapering `fine_duty` below; no gains to tune.
- `HysteresisBandController` (`"hysteresis"`) — bang-bang whose band shrinks
  linearly from `base_band_torr` to `min_band_torr` over `full_scale_torr`;
  still floor-bound by `fill_rate × period_sec` since it only ever outputs 0/1.
- `SmithPredictorController` (`"smith_predictor"`) — PID driven by a
  dead-time-compensated estimate `p_hat = p_model + (pressure_measured −
  p_model_delayed)` rather than the raw reading (see its docstring for the
  full derivation). Keeps an internal plant model
  (`model_gain_torr_per_sec`/`model_tau_sec`/`model_dead_time_sec`, mirroring
  `fill_plant_sim.py`'s `fill_gain`/`lag_tau`) driven by its own past
  commanded duties.
- `PredictiveSmithController` (`"predictive_smith"`) — subclasses
  SmithPredictor, adds `_apply_flow_cap`: a closed-form solve for the duty
  that would NOT push the eventual settled pressure (this period's admission
  plus the effective-duty decay tail after the valve shuts) past
  `target − safety_margin_torr`; `closing_fraction` further scales the solved
  cap down as a model-mismatch hedge.

**Pulse-dose schemes** (`output_mode="pulse"`, `PulseFillController` base) —
exist because measurement on the real valve showed **fill rate is
essentially constant regardless of commanded duty** (the valve is on/off, not
proportional), which collapses every duty scheme above into bang-bang. Each
cycle: open MFGV wide for `open_sec` (one contiguous hold, never chopped into
PWM), shut, wait `settle_sec`, THEN read. `compute_pulse(*, pressure, target,
elapsed) -> (open_sec, settle_sec)` is the entry point the runner calls;
subclasses implement `compute_open_sec(*, error, dt, elapsed)`.
`PulseFillController.COMMON_PARAMS` = `settle_sec`, `min_open_sec` (pulses
shorter suppressed to 0 — unpredictable below the valve's own actuation
time), `max_open_sec` (the main overshoot guard), `deadband_torr` (errors
smaller command no pulse — MFGV cannot remove gas, so ties go to underfill).
`PulsePIDController` (`"pulse_pid"`, Kp in **s/Torr**, start from `Kp ≈
0.3/R`). `AdaptivePulseController` (`"adaptive_pulse"`, `open_sec =
approach_fraction × error / R` where `R` is **measured from the scheme's own
pulses** via an EMA (`rate_learn_rate`) — no gains to tune at all;
`estimated_rate_torr_per_sec` property exposes the learned rate for
diagnostics; `_observe()` learns R only from pulses ≥ `min_open_sec`, and
rejects `observed <= 0` as a bad/leak reading rather than poisoning the
estimate).

`CONTROLLERS: dict[str, type[FillController]]` — name → class, keys are the
`name` class attrs above. `build_controller(name, **overrides) -> FillController`.

**Consumers**: `core/fill_scheme_prefs.py` (`CONTROLLERS`, `build_controller`),
`core/fill_test_runner.py` (drives `.compute`/`.compute_pulse`),
`gui/fill_test_panel.py` (builds the tuning form from `PARAMS`).
`tests_manual/check_fill_control.py` is the primary test, including a
`DutyBlindPlant` that proves pulse schemes beat PWM schemes on a
duty-insensitive valve.

### `fill_test_runner.py` — the shared closed-loop dosing engine

`FillTestConfig` (dataclass): `supply_valve`, `target_pressure_torr`,
`period_sec=2.0` (duty-scheme recompute cadence), `pwm_switch_sec=0.1` (MFGV
on/off chop interval within a period — NOT used to switch pulse-scheme
valves, only reused as their mid-hold safety re-read cadence),
`tolerance_torr=0.5`, `settle_periods=3`, `manifold_fill_wait_sec=5.0`,
`timeout_sec=300.0`.

`FillSample` (one row per period/cycle: `t, pressure, target, duty,
open_sec=None, cycle_sec=None`); `FillTestResult` (`samples`,
`stopped_reason` ∈ `settled|plateaued|timeout|aborted|error|ceiling_breach`,
`reached_target`, `time_to_target_sec`, `settle_time_sec`,
`peak_pressure_torr`, `overshoot_torr`, `overshoot_pct`,
`final_pressure_torr`, `error_message`; `.ok` property is
`stopped_reason=="settled"`).

`FillTestRunner(hw, config, controller, *, plant=None, time_scale=1.0,
skip_waits=False, log_fn, narrate_fn, sample_fn, valve_state_fn,
pressure_sample_fn, abort_check_fn)`:
- `.run()` — the Fill Testing tab's full scratchpad test: acquires
  `hw.actuation_lock` non-blocking (refuses immediately if automation holds
  it — never blocks), runs `check_default_state`, opens SPTV + supply valve,
  waits `manifold_fill_wait_sec`, opens GIV, then `_dose_loop`. Closes valves
  on every exit **except** an operator abort (see §5). NOT reproduced here:
  Appendix G's trailing `evacuate_manifold()` — deliberate, so rapid
  controller A/B comparison stays practical.
- `.dose_only(valve, sensor)` — what `core.sensing.dose_to_pressure` calls.
  Does **not** touch `hw.actuation_lock` (the caller, `ProcedureEngine`,
  already holds it non-reentrantly for the whole job), does **not** run
  `check_default_state` (the appendix has deliberately just opened
  SPTV/GIV/supply, which is not default state by definition), and only ever
  actuates the one `valve` it's given. Still enforces the absolute pressure
  ceiling and closes `valve` on every non-aborted exit.
- `_dose_loop(valve, spt, samples)` — shared by both entry points. Branches on
  `controller.output_mode`: duty schemes get one `_pulse()` PWM realization
  per `period_sec`; pulse schemes get one `_pulse_dose()` contiguous hold per
  controller-decided cycle. Stop conditions: `settled` (in-tolerance for
  `settle_periods` in a row), `plateaued` (valve shut `settle_periods` in a
  row AND reading stopped moving — MFGV can only add gas, so an overshoot past
  tolerance would otherwise sit until `timeout_sec`), `timeout`. The absolute
  ceiling (`ABSOLUTE_PRESSURE_CEILING_TORR = 450.0`, checked against the
  **raw** reading only, never a model estimate) is checked on every sample
  AND on every mid-hold re-read (`_mid_read_check`, at `pwm_switch_sec`
  cadence) — a breach force-closes MFGV and raises `FillTestCeilingBreach`
  regardless of what the runner was otherwise doing.
- `_safe_close_all` uses `hw.close_many((config.flow_valve,"GIV",supply_label,"SPTV"),
  ...)` — concurrent close, not sequential (see `Hardware.close_many`).

`PulseCharacterizationRunner(FillTestRunner)` — open-loop diagnostic
(`controller=None`, never calls `.compute*`): fires a fixed caller-given
sequence of open durations (`PulseCharacterizationConfig.open_secs`, possibly
repeated) and records the pressure delta each one causes, to directly measure
whether delivered gas scales with commanded open time (what a pulse scheme's
`min_open_sec`/Kp are tuned against) rather than inferring it from a noisy
closed-loop trace. `.run()`/`.characterize_only(valve, sensor)` mirror
`FillTestRunner`'s two entry points; `characterize_one_pulse()` is exposed
publicly so a caller (`procedures/pulse_characterization_job.py`) can
interleave a between-pulse evacuation check without duplicating the
actuation/measurement logic. Overrides `_hold()` to NOT do the parent's
periodic mid-hold ceiling re-reads — a fixed-duration characterization pulse
must not be interrupted partway or the delta-P measurement is corrupted;
ceiling is checked only at pulse boundaries here.

**Consumers**: `core/sensing.py::dose_to_pressure` (`.dose_only`),
`gui/fill_test_panel.py` (`.run`, via a QThread), `core/mixing_volume_runner.py`
(imports `ABSOLUTE_PRESSURE_CEILING_TORR`, `FillTestCeilingBreach`),
`procedures/fill_test_job.py` and `procedures/pulse_characterization_job.py`
(queued-job wrappers), `procedures/appendix/*` indirectly via
`dose_to_pressure`.

### `fill_plant_sim.py` — synthetic chamber pressure, `--simulate` only

`SimulatedFillPlant(fill_gain_torr_per_sec=8.0, leak_torr_per_sec=0.0,
lag_tau_sec=1.5, dead_time_sec=0.0, noise_std_torr=0.05, pressure_torr=0.0,
seed=None)`. `.step(duty_commanded, dt) -> reading`: first-order lag on duty
(`tau·d(duty_eff)/dt = duty_commanded − duty_eff`) feeding a linear fill rate
minus a leak term, with optional pure dead-time delay applied to the
**reading only** (`.pressure_torr` always holds the true, undelayed state) and
optional Gaussian noise. `lag_tau_sec` is what makes naive bang-bang overshoot
in simulation (set to 0 to see the mechanism disappear); `dead_time_sec`
models SPT's reporting delay and is what `SmithPredictorController` exists to
cancel — the two are NOT the same knob, don't conflate them.

**Consumers**: `gui/fill_test_panel.py`'s "Simulated plant" box (only shown
under `--simulate`), `core/fill_test_runner.py` (`plant=` kwarg — replaces
only the pressure reading, never the real/simulated valve actuation).
**Never** used against real hardware.

### `fill_scheme_prefs.py` — the ONE scheme every real fill uses

The bridge from the Fill Testing tab's throwaway tuning to `dose_to_pressure`.
`ActiveFillScheme` (frozen dataclass): `scheme, params, period_sec,
pwm_switch_sec, settle_periods, saved_at, is_fallback, notes`. `.build() ->
FillController` instantiates it. `.headline()/.params_text()/.timing_text()/
.describe()` are display strings for the GUI's "what will actually happen"
label and log lines.

`load(path=None, *, log_fn=None) -> ActiveFillScheme` — **never raises**
(read mid-procedure with gas in the manifold). Cascading fallback rules, each
loudly noted via `log_fn` and `logger.warning`: missing/unparseable file or
unknown scheme name → whole-selection fallback to `FALLBACK_SCHEME =
"bang_bang"` with its own defaults (`fallback()`); a declared-but-out-of-range
param → clamped to that `ControllerParam`'s own bounds; an undeclared param →
dropped; a declared-but-missing param → its default. `active_scheme() ->
dict` is the read-only reporting view (`{"scheme","params","source"}`) used
by code that only wants a label, not a driveable controller — see
`mixing_volume_runner.py::resolve_active_fill_scheme`'s probe list, which
tries this first.

`save(scheme, params, *, period_sec, pwm_switch_sec, settle_periods, path=None,
saved_at=None)` — unlike `load()`, **does raise** on an unknown scheme name or
undeclared param, because its only caller (the Fill Testing tab) builds its
form from the very `PARAMS` being written, so a mismatch here is a programming
error, not a stale config file. Writes `config/fill_scheme.yaml`.
`clear(path=None)` removes the file (back to bang-bang fallback).

**Consumers**: `core/sensing.py::dose_to_pressure` (`load`),
`gui/fill_test_panel.py` ("Use this scheme for all fills" button → `save`;
"Clear" → `clear`; reads back via `load` for the "active scheme" display box),
`core/mixing_volume_runner.py` (`active_scheme` via the probe list, for
labeling only — never for control flow).

### `ignition.py` — ignition-energy table: storage, resolution, setpoint solver

`energy_mj(C_uF, V_kV) = 500·C·V²` (mJ); `voltage_for_energy_kv(C_uF,
target_mj)` is the inverse. `canonical_fuel_key(fuel_fractions) -> str` —
storage-format key: bare name for a pure fuel, sorted `"A:0.600+B:0.400"` for
a blend (fractions of the same fuel summed). `parse_fuel_key(key) -> dict`
inverts it, normalized to sum to 1. `composition_distance` is a retained
utility, no longer used by the active lookup (blends resolve
component-by-component now, not by composition interpolation).

`IgnitionRecord(conditions, energy_mj, source="original"|"empirical",
timestamp, note, shots=[])` — `energy_mj` is the **raw measured** value,
pre-safety-factor. `Shot(energy_mj, ignited, timestamp, note)` — one firing
in a bracketing test's shot log.

`LookupResult` — what `lookup()` returns: `energy_mj` (target, post-factor),
`method` (`exact|quadrilinear|idw|constant|default`), `provenance` (human
string), `path` (`reference|derived|blend|default`), `reference_fuel`,
`anchor_count`, `ratio`, `factor_reference`, `factor_transform`,
`extrapolated`, `measured_energy_mj` (pre-factor), `safety_factor` (the
applied product). `Setpoint(target_energy_mj, capacitor, voltage_kv,
delivered_energy_mj, feasible, note)`.

`IgnitionEnergyTable(meta, capacitors, records, path, references, grid_axes,
reference_overrides, gamma_table=None)` — **thread-safe** (`threading.RLock`),
shared across the GUI (Ignition Energy tab + sweep preview reads) and the
engine's worker thread (a future MIE test's writes). Key methods:
- `.lookup(conditions) -> LookupResult` — dispatches on fuel composition: a
  reference fuel → straight interpolation over its measured 4-D space
  (`_evaluate_reference`); a derived fuel → reference space × a ratio field
  fitted to 1 or 16 anchors (`make_evaluator`); a blend (>1 component) →
  `_lookup_blend`, mole-fraction mix of each component's own resolved value.
  No matching data → `_default_result()` (`default_energy_mj`, never
  multiplied by safety factors).
- `.make_evaluator(fuel) -> callable(coords)->dict|None` — builds a reusable
  evaluator, hoisting per-fuel setup (fetching reference points, fitting the
  ratio field) OUT of the per-point loop — what keeps surface plotting fast
  (~0.6s reference, ~1.4s compare mode at 1005 records).
- `.factors_for(fuel) -> (factor_reference, factor_transform)` /
  `.total_factor_for(fuel)` — `factor_reference` (1.2–5, default 2.0) applies
  to everything; `factor_transform` (10–100, default 20.0) additionally
  applies to derived fuels/blends, stacking to ~×40 at defaults. Both applied
  **at lookup**, never at storage. `.factor_warnings()` flags (never blocks)
  out-of-range factors.
- `.fuel_class(fuel)` — `"fluorinated"` if `reference_overrides` says so, or
  matches a `references` value, or `gamma_table.get(fuel).numF > 0`, or (no
  gamma entry) the name starts with `"R"`; else `"hydrocarbon"`.
  `.reference_for(fuel)` is the reference fuel a derived fuel scales off.
- `.recommend_setpoint(target_energy_mj) -> Setpoint` — picks the smallest
  feasible capacitor (→ highest voltage → best resolution) whose
  `energy_mj(C, voltage_max_kv) >= target`; rounds voltage **up** to
  `voltage_resolution_kv`, clamped to `voltage_max_kv`. Unreachable target →
  largest capacitor at max voltage, `feasible=False`, explanatory note.
- `.record_measurement(conditions, energy_mj, *, timestamp=None, note="",
  save=True, shots=None) -> IgnitionRecord` — **the MIE test integration
  point** (test itself not yet implemented, see §5). Appends an `"empirical"`
  record under the lock, saves atomically, notifies listeners.
- `.replace_all(records=None, capacitors=None, *, save=True,
  expect_revision=None)` — wholesale swap for the GUI grid editor;
  `expect_revision` (vs. `self._revision`, bumped every mutation) raises
  `StaleTableError` if the table changed since the editor's snapshot, so a
  stale bulk-edit can't silently discard a measurement recorded meanwhile.
- `.save()` — atomic (`os.replace` over a `.tmp` file). `.add_listener()`
  fires on whatever thread mutated the table; GUI listeners must marshal to
  Qt themselves. `.export_csv(path)` / `.export_shots_csv(path)`.

**Consumers**: `gui/main_window_support.py` constructs the shared
`IgnitionEnergyTable` instance and wires it onto `ctx.ignition_table`.
`gui/ignition_energy_panel.py`, `gui/mie_surface_view.py`,
`gui/record_measurement_dialog.py`, `gui/capacitor_bank_dialog.py` are the
GUI surfaces. `gui/sweep_builder_panel.py` calls `.lookup()`/
`.recommend_setpoint()` per grid point for the Equivalence Sweep preview.
`tests_manual/check_ignition.py` covers concurrent-append thread-safety.

### `mie_model.py` — the 4-D MIE interpolation engine (pure math, no I/O)

`AXES = ("phi", "total_pressure_torr", "x_o2_ox", "x_h2o_ox")` — fixed
coordinate order for every 4-tuple in this module. `coords_of(conditions) ->
tuple`. `FieldPoint(coords, value, ref=None)`, `FieldResult(value, method,
extrapolated=False, contributing=[])`.

`evaluate(points, x, *, grid_levels=None, scales=None, geometric=False,
index=None) -> FieldResult` — the core dispatcher, in order: single point →
`"constant"`; exact coordinate match (within 1e-14 scaled distance) →
`"exact"`; if `grid_levels` given and the query's cell has **all 16 corners
present** → `_quadrilinear` (proper tensor-product linear interpolation,
exact at nodes; values outside the grid's own range **clamp to the edge**
rather than extrapolate a measured surface — `_bracket`'s `clamped` flag);
else → `_idw` (inverse-distance weighting over the whole scattered set, using
`DEFAULT_SCALES = {"phi":1.0, "total_pressure_torr":100.0, "x_o2_ox":0.2,
"x_h2o_ox":0.05}` to normalize axis units — lets a half-built grid still
answer something, degrading in accuracy rather than availability).

`geometric=True` interpolates in **log space** (for ratio fields — MIE ratios
are multiplicative and span orders of magnitude; linear-averaging k=0.1 and
k=10 gives 5.05, dominated by the larger corner; geometric gives 1.0, the
sensible middle). Values must be strictly positive under `geometric=True` or
it raises `ValueError` (a non-positive ratio means a zero/negative measured
energy fed into `ratio_field`, a data error worth surfacing loudly).

`build_index(points) -> dict` — coordinate→`FieldPoint` map for O(1) corner
lookups, hoisted out of `evaluate()` since surface plotting calls it
thousands of times against the same point set.

`ratio_field(anchor_points, reference_eval) -> [FieldPoint]` — computes
`k = new_fuel_value / reference_eval(coords)` **at each anchor** (not by
dividing interpolated surfaces later), so the derived fuel's model is exact
at its own measured anchors regardless of what the reference does elsewhere.
`levels_from_points(points)` infers grid levels from the anchor points
themselves (the ratio field's natural grid is the anchor box — 2 levels/axis
from 16 corners — not the reference's finer sweep grid, which would leave
every interior cell short a corner and silently drop to IDW).

`corner_conditions(grid_levels) -> [dict]` — the 16-corner anchor test plan.
`grid_conditions(grid_levels) -> [dict]` — full factorial reference test
plan. `blend(component_values, fractions) -> float` — mole-fraction-weighted
sum, normalized by the fractions actually present in `component_values`.

**Consumers**: `core/ignition.py` is the only real caller (fully isolated —
swapping the interpolation algorithm touches only this file, per its own
docstring).

### `mixing_volume.py` — dead-volume arithmetic, persisted factor, append-only CSV

The physics (isothermal Boyle's law, line starts empty): `P_before ·
V_chamber = P_after · (V_chamber + V_line)` ⇒ `V_line/V_chamber = P_before /
P_after − 1`. `volume_ratio(p_before, p_after)` returns `None` (never a
number or exception) for any of: missing reading, non-positive pressure, or
`p_after > p_before` (pressure that *rose* across mixing) — all three mean
the run measured something other than gas expanding into an evacuated dead
volume, and a garbage ratio silently averaged into the stored factor is
exactly what this module exists to prevent. `pressure_ratio()` = 1 +
`volume_ratio()`. `predicted_pressure_after_mixing(p_before, v_ratio)` is the
inverse of `overfill_target_torr`.

`MixingVolumeFactor` dataclass — `volume_ratio` (the mean over usable
cycles), `pressure_ratio`, `measured_at`, `cycles_used`, `cycles_total`,
`target_torr` (None for a swept run — see below), `mix_duration_sec`,
`start_vacuum_torr`, `fill_scheme`, `min_volume_ratio`/`max_volume_ratio`/
`stdev_volume_ratio` (None for a single-cycle run — deliberately reports "no
spread" rather than a fake 0), `note`. `.overfill_target_torr(desired)`,
`.spread_text()`.

`save_factor(factor, path=None)` / `load_factor(path=None)` — JSON at
`data/mixing_volume.json` (NOT under `config/` — this is a measurement, not
hand-edited config). `load_factor` returns `None` on any failure mode
(missing/unparseable file, garbage/negative `volume_ratio`) rather than
raising — a consumer asking "how much should I overfill?" must never be the
reason the program stops.

**The unwired seam** — `mixing_dead_volume_ratio(default=0.0, path=None)`,
`overfill_target_factor(path=None)` (returns exactly `1.0` — no overfill —
when unmeasured), `overfill_target_torr(desired_after_mixing_torr, path=None)`
= `desired × overfill_target_factor()`. **Nothing in this codebase calls
these yet, by design** — see §5.

Append-only CSV (`logs/mixing_volume_tests.csv`, `CSV_COLUMNS` tuple,
`_RETIRED_COLUMNS = ("line_evacuated",)`): `append_rows(rows, path=None)` —
**an existing file's header wins** over `CSV_COLUMNS` (a bench log from
before a column was retired keeps being written in its own shape, with
retired columns silently left blank and any newly-produced column the old
header can't hold logged as dropped) — this is the load-bearing rule that
keeps rows from different sessions comparable without ever shifting old data
sideways. `existing_header(path)`, `read_rows(path)`.

**Consumers**: `core/mixing_volume_runner.py` is the only writer/caller of
the arithmetic and CSV/factor persistence. `gui/mixing_volume_panel.py` reads
the CSV/factor for display. `tests_manual/check_mixing_volume.py` proves a
known 0.25× synthetic line comes back as exactly 0.2500, plus the
mean/spread/exclusion rules and the retired-column round trip.

### `mixing_volume_runner.py` — runs the 4-phase measurement cycle

`MixingVolumeConfig(supply_valve, target_pressure_torr, mix_duration_sec=120,
cycles=3, start_vacuum_threshold_torr=None, target_pressures_torr=None)` —
`.targets` (list; `target_pressures_torr` if given, else the single
`target_pressure_torr`), `.is_sweep`, `.total_cycles`.

`MixingCycle` (one fill-then-mix observation): `.delta_torr`,
`.pressure_ratio`, `.volume_ratio` (all delegate to `mixing_volume.py`),
`.usable` (True iff `.volume_ratio is not None` — every cycle now starts from
its own verified pumpdown, so the only remaining disqualifier is bad
before/after arithmetic), `.csv_row(...)`.

`MixingVolumeResult` — `.usable_cycles`, `.volume_ratio` (mean over usable
cycles), `.pressure_ratio`, `.ratios_by_target()` (grouped by fill target —
the shape a sweep is actually read in, since the whole point of a sweep is
checking the ratio is flat across pressure).

`resolve_active_fill_scheme() -> FillSchemeInfo` — **reporting only, never
control flow**: probes a fixed list of `(module, [attr names])` pairs
(`_ACTIVE_SCHEME_PROBES`, tries `core.fill_scheme_prefs.active_scheme` first)
to *name* the scheme in the log/CSV/record. If every probe fails, falls back
to `_FALLBACK_SCHEME` ("dose_to_pressure" / "no active fill scheme found").
Whichever probe succeeds or fails, the chamber is always actually filled by
`add_gas_reactants.run` → `core.sensing.dose_to_pressure`, so a wrong/missing
answer here can only mislabel a row, never misfill the chamber.

`MixingVolumeRunner(hw, config, *, timings=None, simulate=False,
skip_waits=False, log_fn, narrate_fn, cycle_fn, csv_path=None,
store_path=None, persist=True)` — builds its own `RunContext` internally,
with `run_mixing_line.mix_duration_sec` overridden via `merge_timings` to the
operator's configured duration (never by re-typing Appendix E's valve
moves). `.run() -> MixingVolumeResult`: (1) acquire `hw.actuation_lock`
**non-blocking**, refusing outright if unavailable; (2) `_preflight()` —
`check_default_state`, config validation, and **every** sweep target (not
just the first) checked against `ABSOLUTE_PRESSURE_CEILING_TORR -
_TARGET_HEADROOM_TORR(25.0)` up front, so a bad entry deep in a typed sweep
list stops the run before anything actuates; (3) per cycle, **every cycle,
no exceptions**: `_evacuate_line()` (Appendix D via
`evacuate_chamber_with_mixing_pump.run`, then gates the achieved vacuum
against `start_vacuum_threshold_torr` or
`timings.global.vacuum_threshold_torr`, raising `VacuumNotReached` if not
met — `ctx.simulate` reports the vacuum but doesn't gate on it, since
simulate short-circuits the pumpdown wait and can't fail it); (4)
`_purge_manifold()` (Appendix H) — **first cycle of the run only** (Appendix
D pumps through HFGV with MFGV closed, so it never empties the metering leg
the dose travels through; Appendix G's own trailing purge covers cycles 2+);
(5) `_fill_to_target()` (Appendix G → `dose_to_pressure`, returns
`final_pressure_torr` as `P_before`); (6) `run_mixing_line.run` (Appendix E,
mix + settle) → `settled_pressure_torr` as `P_after`; `_check_ceiling` runs
against the **raw** reading after every phase.

`record_result(result, config, *, csv_path=None, store_path=None,
persist=True, simulate=False, log_fn=None)` — **module-level**, shared by
both `MixingVolumeRunner._record` and the queued-job path
(`procedures/mixing_volume_job.py`) so the recording rules can't drift
between them. Writes CSV rows for **any** run with cycles (including aborted/
faulted ones — completed cycles are still real data), but the persisted
**factor** only from `usable_cycles`, as their **mean** (`statistics.stdev`
for the spread when `len>1`). **Writes nothing at all in `--simulate`** — a
static injected reading makes `P_before==P_after` by construction, which
would corrupt the cross-session CSV and falsely record "no dead volume" as
the calibration.

**Consumers**: `procedures/mixing_volume_job.py` (queued-job wrapper —
expands into real appendix steps `D→H→G→E` per cycle, using
`ctx.step_results` to read what each step actually measured rather than
re-reading SPT). `gui/mixing_volume_panel.py` is the GUI surface.
`tests_manual/check_mixing_volume.py` drives the whole sequence against a
synthetic two-volume gas model wired in as the SPT reading, through the real
valve states the real appendices actuate.

### `safety.py` — default-state check

`check_default_state(hardware, *, halt_on_failure=True,
exclude=_EXCLUDED_LABELS) -> [violated_labels]`. Iterates
`hardware.actuators()`, skips manual components (`c.is_default_state() is
None` — no feedback, appendices prompt the operator explicitly instead
for those), collects labels where `is_default_state()` is falsy.
`_EXCLUDED_LABELS = {"WD"}` (watchdog — pulses constantly by design, defense
in depth on top of it already being excluded from the registry via
`kind:reserved`). Raises `DefaultStateCheckError(violations)` if
`halt_on_failure` (the default) and any violations exist; otherwise logs a
warning and returns the list.

**Important**: this checks each component's **last-commanded** state
(software-tracked — relay modules have no coil-status readback), **not**
verified physical hardware state. It is a "did we tell everything to go back
to default" check, not a "is everything physically at default" check.

ProcedureV3 requires this before AND after every appendix; Appendix O (Check
Solenoid Actuation) is the only standing exemption (declared per-appendix in
`procedures/appendix_map.py`, not here — V3 dropped Appendix C's old
exemption from V2, so C now halts like everything else on a failure).

**Consumers**: `procedures/engine.py::ProcedureEngine` (pre/post every step,
`halt_on_failure=True`), `core/fill_test_runner.py::FillTestRunner.run` and
`core/mixing_volume_runner.py::MixingVolumeRunner._preflight`
(`halt_on_failure=False` — raise their own domain exception instead so the
message fits the tab's own terminology).

### `sensor_prefs.py` — which physical gauge backs `hw["SPT"]`

Tiny YAML pref file (`config/spt_gauge.yaml`), same load/save/clear shape and
never-raise-on-load rule as `fill_scheme_prefs.py`. `GAUGES = ("mensor",
"baritron", "omega")`, `DEFAULT_GAUGE = "mensor"` (matches
`hardware/sensors.py`'s historical hardcoded preference, so a fresh install
with no override file behaves exactly as before this module existed).
`load(path=None) -> str`, `save(gauge, path=None)` (raises `ValueError` for an
unknown gauge — this one DOES validate on write, unlike `fill_scheme_prefs`
whose save-time validation is about undeclared params, not this kind of
enum), `clear(path=None)`.

Deliberately **independent** of `relay_map.py`'s override file — this is a
bench preference about which real gauge to trust, not a ProcedureV3 Table 1
default, so it must survive "Reset to Procedure Defaults" on the Relay Map
tab. DPT is explicitly **not** part of this choice (different sensor,
different purpose — see `hardware/dpt.py`).

**Consumers**: `hardware/registry.py` (`from core import relay_map,
sensor_prefs` — reads at registry build time to pick which gauge object
`hw["SPT"]` resolves to). `gui/relay_map_panel.py` hosts the "Working
pressure sensor" dropdown that calls `save`.

### `timings_file.py` — surgical in-place edits to `config/timings.yaml`

`update_timings_file(path, changes)` where `changes: {(section, key):
new_value}`. Does **not** round-trip through `yaml.safe_dump` (which would
silently drop every comment — units, "5 minutes" notes, warnings) — instead
regex-matches unindented `section:` headers (`_SECTION_RE`) and indented
`key: value  # comment` lines (`_KEY_RE`), rewriting only the value token on
lines whose `(section, key)` is in `changes`, preserving the comment suffix
and every other line byte-for-byte. Explicitly **not** a general YAML editor
— only handles this file's specific shape (bare numeric values, no
strings/quoting).

**Consumers**: `gui/timing_config_dialog.py`'s "Edit Default Timings..." Save
button — the only in-place, permanent-default editor in the app; everything
else that touches timings goes through `merge_timings`'s temporary
per-job overrides instead.

### `logging_setup.py` — per-session log file + console handler

`setup_logging(log_dir=None, level=logging.INFO) -> log_file_path`. Creates
`logs/run_<timestamp>.log` (root `_DEFAULT_LOG_DIR = 2LAutomatedProgram/logs`),
attaches a `FileHandler` (tagged `_run_log=True` to avoid duplicate handlers
across repeated calls) and a `StreamHandler` to the root logger. Called once
at startup by both the GUI (`main.py`) and headless (`run_headless.py`) entry
points.

### `run_artifacts.py` — saves a test run's chart + reproducing parameters

`save_run(directory, label, params: dict, *, figure=None) -> {"json":
Path|None, "png": Path|None, "error": str|None}` — **never raises** (a test
that physically happened on the rig must not be reported as failed because a
disk write failed; failures land in the `"error"` key instead). Writes
`<timestamp>_<slug(label)>.png` (if `figure` given, matplotlib
`savefig(dpi=150, bbox_inches="tight")`) and `<basename>.json` (the `params`
dict plus `saved_at` and `chart_file`) side by side, same basename, so a
trace is never separated from the settings that produced it.
`save_fill_test_run(params, *, figure=None, label=None)` →
`logs/fill_tests/`; `save_mixing_volume_run(...)` → `logs/mixing_volume_runs/`.
`_slug(text, limit=40)` strips characters Windows filenames can't hold.

Deliberately **not** the same job as the append-only CSVs
(`mixing_volume.py`'s CSV, `pulse_characterization_log.py`'s CSV) — those are
cross-session tables of bare measurements; this is one run's full detail
including a picture, and nothing else keeps it.

**Consumers**: `gui/fill_test_panel.py`, `gui/mixing_volume_panel.py` call
this when a run (queued job) finishes, using parameters captured **at queue
time** (widgets may be edited while a run sits in the queue).

### `pulse_characterization_log.py` — append-only CSV for pulse characterization

Mirrors `mixing_volume.py`'s CSV module column-for-column in spirit and rules
(same "existing file's header wins" logic, same never-raise reads). One row
per pulse fired across every run, forever, at `logs/pulse_characterization_tests.csv`
— because the question ("does delivered gas scale with commanded open time,
or floor out below some minimum?") is answered by looking across MANY runs
over time, which one growing table makes a filter/groupby instead of a
multi-file merge. `CSV_COLUMNS`: `timestamp, run_label, supply_valve,
trial_index, repeat_index, open_sec, settle_sec, pressure_before_torr,
pressure_after_torr, delta_torr`. `append_rows(rows, path=None)`,
`read_rows(path=None)`, `existing_header(path)`, `utc_timestamp()`.

**Consumers**: `procedures/pulse_characterization_job.py` (the queued-job
wrapper around `PulseCharacterizationRunner`, in `fill_test_runner.py`).

## 3. Key abstractions and data flow (cross-references)

- **`RunContext` is the universal procedure-code interface.** Everything in
  `procedures/appendix/*.py` and every runner in `core/` that drives hardware
  takes `(hw, ctx)` (or builds its own bare `ctx`, as `MixingVolumeRunner`
  and, indirectly via `FillTestRunner`, the Fill Testing tab do). `ctx`
  decouples "what to do" from "who's watching" (GUI vs. CLI vs. test) and
  from "is this simulated" (every `ctx.sleep`/wait helper checks
  `ctx.simulate`/`ctx.skip_waits`).
- **The relay-map override stack** (`components.yaml` → `relay_map.yaml` →
  live registry) is read once at `Hardware` construction and can be
  re-applied live ("Save & Apply", no restart) — `core/relay_map.py` never
  touches the live registry itself, it only produces the merged dict/role
  data that `hardware/registry.py` consumes.
- **Fill control has three cooperating layers**: `fill_control.py` (the
  algorithms, pure math, no I/O), `fill_test_runner.py` (the actuation loop —
  PWM realization for duty schemes, contiguous hold for pulse schemes, the
  ceiling check, abort handling), `fill_scheme_prefs.py` (which scheme +
  params is "active" right now, persisted). `sensing.py::dose_to_pressure` is
  the thin appendix-facing wrapper that ties all three together for a real
  fill; `gui/fill_test_panel.py` exercises the same three for tuning, minus
  the "active" persistence unless the operator explicitly promotes a result.
- **MIE resolution is a two-module split**: `mie_model.py` is pure
  interpolation math (would work for any 4-D scalar field); `ignition.py`
  owns everything domain-specific — which fuel is a reference, the two
  stacked safety factors, the capacitor/voltage setpoint solver, thread-safe
  storage. `LookupResult.path` (`reference|derived|blend|default`) is the
  single most important field for judging how much to trust a number — it's
  surfaced everywhere (GUI query box, CSV export, sweep preview) precisely so
  a ×40 derived-fuel multiplier is never invisible.
- **Mixing volume is a two-module split** the same way: `mixing_volume.py` is
  the arithmetic + persistence (pure, no hardware), `mixing_volume_runner.py`
  is the hardware sequencing (composes existing appendix sub-processes,
  never re-implements a valve move). The **overfill seam
  (`overfill_target_torr`/`overfill_target_factor`) is measured but
  deliberately not wired into any fill path** — see §5.
- **`ctx.step_results`** is the mechanism that lets a queued job (mixing
  volume, in particular) read back what an appendix step *actually measured*
  rather than re-reading a sensor and getting a later, differently-settled
  value. Set by `ProcedureEngine`, keyed by `StepSpec.id`, cleared per job.

## 4. Cross-component connections

| `core/` file | Talks to (direction) |
|---|---|
| `context.py` | `hardware/registry.py::Hardware.bind_context` binds the actuation lock into a `RunContext`; every `procedures/appendix/*.py` function and `procedures/engine.py::ProcedureEngine` consumes a `RunContext` |
| `relay_map.py` | reads/writes `config/relay_map.yaml`; consumed by `hardware/registry.py` (build + live "Save & Apply"), edited by `gui/relay_map_panel.py` |
| `combustion.py` | reads `config/fuels_gamma.csv`; resolves valves via `hardware.Hardware.by_role`/`role_holder`; consumed by `gui/sweep_builder_panel.py`, `gui/gamma_table_dialog.py` |
| `sensing.py` | called by `procedures/appendix/add_gas_reactants.py`, `add_liquid_reactants.py`; calls into `fill_scheme_prefs.py` + `fill_test_runner.py` |
| `fill_control.py` | consumed by `fill_scheme_prefs.py`, `fill_test_runner.py`, `gui/fill_test_panel.py` |
| `fill_test_runner.py` | consumed by `sensing.py`, `gui/fill_test_panel.py`, `mixing_volume_runner.py` (constants only), `procedures/fill_test_job.py`, `procedures/pulse_characterization_job.py` |
| `fill_plant_sim.py` | consumed only by `fill_test_runner.py` + `gui/fill_test_panel.py`, only under `--simulate` |
| `fill_scheme_prefs.py` | reads/writes `config/fill_scheme.yaml`; consumed by `sensing.py`, `gui/fill_test_panel.py`, probed (read-only) by `mixing_volume_runner.py` |
| `ignition.py` | reads/writes `config/ignition_energy.json`; shared instance built by `gui/main_window_support.py`, bound onto `ctx.ignition_table`; consumed by `gui/ignition_energy_panel.py`, `gui/mie_surface_view.py`, `gui/record_measurement_dialog.py`, `gui/capacitor_bank_dialog.py`, `gui/sweep_builder_panel.py` |
| `mie_model.py` | consumed only by `ignition.py` |
| `mixing_volume.py` | reads/writes `data/mixing_volume.json`, appends `logs/mixing_volume_tests.csv`; consumed by `mixing_volume_runner.py`, `gui/mixing_volume_panel.py` |
| `mixing_volume_runner.py` | calls `procedures/appendix/{evacuate_chamber_with_mixing_pump,evacuate_manifold,add_gas_reactants,run_mixing_line}.py`; consumed by `procedures/mixing_volume_job.py`, `gui/mixing_volume_panel.py` |
| `safety.py` | consumed by `procedures/engine.py`, `fill_test_runner.py`, `mixing_volume_runner.py` |
| `sensor_prefs.py` | reads/writes `config/spt_gauge.yaml`; consumed by `hardware/registry.py`, `gui/relay_map_panel.py` |
| `timings_file.py` | rewrites `config/timings.yaml`; consumed only by `gui/timing_config_dialog.py` |
| `logging_setup.py` | consumed by `main.py`, `run_headless.py` |
| `run_artifacts.py` | consumed by `gui/fill_test_panel.py`, `gui/mixing_volume_panel.py` |
| `pulse_characterization_log.py` | appends `logs/pulse_characterization_tests.csv`; consumed by `procedures/pulse_characterization_job.py` |

## 5. Gotchas, invariants, known-incomplete pieces

- **`Hardware.actuation_lock` is a plain, non-reentrant `threading.Lock`.**
  `ProcedureEngine._run_job` holds it for the **entire job** on the worker
  thread before any step runs. This is why `FillTestRunner.dose_only()` and
  `PulseCharacterizationRunner.characterize_only()` **must never** touch it —
  acquiring blocking would self-deadlock the very thread driving the
  procedure; acquiring non-blocking would simply refuse to dose for a lock
  the caller already holds on the callee's behalf. If you add a new
  lock-free-entry-point method to any runner, it must follow this same rule.
  Conversely, `.run()` methods (Fill Testing tab, Mixing Volume tab,
  `FillTestRunner`) acquire the lock **non-blocking** and **refuse outright**
  if unavailable — they never queue or wait for it, because they run on their
  own GUI-triggered thread while the GUI must stay responsive.
- **Abort means stop, not stop-and-tidy-up.** On every *normal* exit
  (settled, plateaued, timeout, ceiling breach, generic error) the runners
  close every valve they opened. On an **operator abort** specifically
  (`FillTestAborted`/`MixingVolumeAborted`/`AbortedProcedure`), cleanup is
  **deliberately skipped** — valves are left exactly as commanded — because
  closing several motor-ball valves (each ~15s real travel time,
  `motor_valve_close_sec`) would make "abort" cost the operator 15-45+
  seconds before getting manual control back, defeating the button's purpose.
  If you touch any `finally`/`except` block in `fill_test_runner.py` or
  `mixing_volume_runner.py`, preserve this asymmetry.
- **The absolute pressure ceiling
  (`fill_test_runner.ABSOLUTE_PRESSURE_CEILING_TORR = 450.0`) is checked
  against the RAW sensor reading only** — never a model estimate, never
  anything a `FillController`'s params can influence, and it is **not** part
  of `FillTestConfig` so no caller (automated or manual) can raise it at call
  time. The only way to change it is editing the constant directly. This is
  the single most safety-critical number in `core/` — do not thread it
  through any config file or make it caller-overridable.
- **`RunContext.pause_for_actuation` deliberately does NOT raise on abort**,
  unlike `sleep()`. It only honors the abort flag while
  `self._actuation_lock.locked()` is true — i.e. only during **automated**
  waits (`ProcedureEngine._run_job`, `FillTestRunner.run`,
  `MixingVolumeRunner`, the gas-flow duty panel all take the lock; the Manual
  Control Panel and Terminal never do). Read its docstring in full before
  touching it — the reasoning (a leftover abort flag from a *previous* run
  must not turn a manual valve click into an unexpected abort, but a manual
  click legitimately must wait out real physical travel time) is subtle and
  was hard-won from a real bug (buttons settling to a resting color ~15s
  before the ball valve actually finished swinging).
- **The mixing-volume overfill seam is measured but NOT wired in.**
  `mixing_volume.overfill_target_torr()`/`overfill_target_factor()` exist and
  are correct, but **nothing in this codebase calls them** — this is
  deliberate (measuring the rig and changing what every recipe fills to are
  two different decisions, the second one belongs to the operator). If you're
  asked to "use the overfill factor," that's new work, not a bug to fix — and
  the accessors are already built so wiring it in is safe on an unmeasured
  rig (factor exactly `1.0`).
- **The MIE bracketing test itself is not implemented.** The entire write
  path (`ctx.ignition_table.record_measurement(...)`, shot logs, listener
  notification, thread safety) is built and tested; only the automated
  bracketing procedure that would call it (`Run MIE Test…` in the GUI) is
  missing — the button says so. The DPT is intended as the go/no-go
  detector when it's built (peak-vs-3×-baseline-noise, already computed by
  the ignition phase for shots).
- **The spark trigger is a placeholder.** `hardware/hvps_ignition_stub.py`:
  the HVPS on/off relay is real, but firing and voltage/current readback
  raise `NotImplementedError`, caught and surfaced by the ignition phase
  rather than crashing the run. `core/ignition.py::recommend_setpoint`
  already computes a real target voltage/capacitor; only the delivery
  hardware is stubbed.
- **The ignition energy seed data and capacitor list are placeholders.**
  `config/ignition_energy.json`'s records and capacitor inventory are seeded
  values, not real bench measurements — do not treat a `"original"`-source
  lookup result as trustworthy for a real experiment; only `"empirical"`
  (measured, timestamped) records reflect the real rig.
- **`V3`/`V7`/`V8` (per README) are relay `"N/A"`** — not really wired — and
  are seeded onto relays 19–21 in `config/components.yaml` purely so the
  procedure runs end to end. `core/relay_map.py` has no special awareness of
  this; it's a `components.yaml` fact, not a `core/` invariant, but it means
  `combustion.py`'s `DEFAULT_FUEL_VALVES` fallback list includes valves that
  may not be physically present on a given bench.
- **`ActiveFillScheme.load()` and `mixing_volume.load_factor()` and
  `sensor_prefs.load()` must never raise**, by explicit design — they are all
  read mid-procedure with gas in the manifold or mid-startup. If you extend
  any of these, preserve the "well-defined fallback + loud log line, never an
  exception" contract; a new failure mode that raises will crash a running
  fill.
- **`IgnitionEnergyTable.replace_all`'s `expect_revision` check** is the only
  thing preventing a GUI bulk-edit (built against a stale snapshot) from
  silently deleting a measurement recorded by a procedure step in the
  meantime. Any new bulk-mutation method on this class should take the same
  parameter.
- **`mixing_volume.append_rows`/`pulse_characterization_log.append_rows`: an
  existing file's header always wins over the current `CSV_COLUMNS`.** If you
  add a new column to either module, it will **not** appear in a bench's
  existing log file until that file is renamed/deleted — this is intentional
  (never shift historical rows sideways under a changed header), not a bug.
- **`fill_control.py`'s duty-based schemes are effectively obsolete on real
  hardware** — the pulse-dose schemes exist specifically because PWM duty was
  measured not to control flow on the real MFGV solenoid. Duty schemes remain
  useful for `--simulate` comparisons and as a documented baseline
  (`bang_bang` is also the hard fallback in `fill_scheme_prefs.py`), but do
  not assume a new duty-based scheme will behave usefully on the bench
  without pulse characterization data (`PulseCharacterizationRunner`,
  `pulse_characterization_log.py`) to check the constant-fill-rate
  assumption first.
- **`timings_file.update_timings_file` is not a general YAML editor** — it
  only understands this file's specific unindented-section /
  indented-bare-numeric-value shape via regex. Do not repurpose it for any
  other YAML file without rewriting it as a real parser-based editor.

## 6. Where to look to verify a change

(`tests_manual/*.py` is covered in depth by a separate doc; this is a quick
map from `core/` file to the manual check that most directly exercises it.)

| `core/` file | Primary manual check |
|---|---|
| `relay_map.py` | `tests_manual/check_relay_map.py`, `tests_manual/smoke_check_components_yaml.py` |
| `combustion.py` | `tests_manual/check_combustion.py` |
| `fill_control.py`, `fill_test_runner.py`, `fill_plant_sim.py` | `tests_manual/check_fill_control.py` |
| `ignition.py`, `mie_model.py` | `tests_manual/check_ignition.py` |
| `mixing_volume.py`, `mixing_volume_runner.py` | `tests_manual/check_mixing_volume.py` |
| `safety.py` (default-state) | exercised indirectly by `tests_manual/run_appendix_simulated.py`, `run_master_phase_simulated.py`, and every other check that runs a real appendix |
| `context.py` (actuation lock semantics) | `tests_manual/check_manual_actuation.py`, `tests_manual/check_close_many.py` |
| queued-job wrappers around `fill_test_runner`/`mixing_volume_runner` | `tests_manual/check_queued_tests.py` |
| whole-procedure integration (exercises most of `core/` together) | `tests_manual/run_appendix_simulated.py <name> --simulate`, `tests_manual/run_master_phase_simulated.py` |

Also useful: `python -m tests_manual.smoke_check_components_yaml` catches
drift between `config/components.yaml` and `2LManualProgram/GUI/control_gui.py`'s
`RELAY_LABELS` (Michael's file — do not edit it from this side; the smoke
check reports mismatches as warnings, not failures, by design).
