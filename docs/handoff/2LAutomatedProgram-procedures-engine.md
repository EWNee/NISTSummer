# `2LAutomatedProgram/procedures/` — Automation Engine + Procedure Library

Handoff reference for a future coding session. Scope: `procedures/engine.py`,
`procedures/jobs.py`, `procedures/appendix_map.py`, `procedures/fill_test_job.py`,
`procedures/mixing_volume_job.py`, `procedures/pulse_characterization_job.py`,
`procedures/appendix/*.py` (17 modules), `procedures/master_phases/*.py` (4
modules). Read `2LAutomatedProgram/README.md` first for system-wide context
(not reproduced here except where load-bearing).

---

## 1. What this layer is for

`procedures/` is two things layered together:

- **The engine** (`engine.py` + `jobs.py`) — a generic, hardware-agnostic
  runner: it takes a `Job` (a flat, ordered list of `StepSpec`s), runs each
  step against a `Hardware` object and a `RunContext`, checks safety
  invariants around every step, and reports progress through a small set of
  callback lists. It knows nothing about valves, gases, or ProcedureV3 — it
  only knows how to run steps and enforce default-state + abort semantics.
- **The procedure library** (`procedures/appendix/*.py` +
  `procedures/master_phases/*.py`) — the actual content of ProcedureV3.docx
  (July 27, 2026), translated into Python. Each appendix file is one lettered
  subprocess (A–R minus J); each master-phase file composes appendices (plus a
  few inline steps) into one stage of a session (startup, filling, ignition,
  end).

The wiring between the two is `procedures/appendix_map.py`: a dict from
current appendix *letter* to an `AppendixEntry` wrapping the module's `run`
function, its display name, its default-state exemption flag, and a rough
duration estimator. `procedures/jobs.py`'s `appendix_step(letter, ...)` helper
is how master phases (and `mixing_volume_job.py`) turn a letter into a
`StepSpec` the engine can dispatch. Everything that isn't an appendix — the
three `*_job.py` files, `run_headless.py`, `tests_manual/*` — ultimately
builds a `Job` out of `StepSpec`s and hands it to `ProcedureEngine.enqueue_job`.

---

## 2. Engine architecture (`engine.py`, `jobs.py`)

### Threading model

One daemon worker thread (`ProcedureEngine._worker_loop`, started by
`.start()`), running a simple poll loop: `_next_job()` → `_run_job(job)` →
loop. If no job is queued it waits on `self._wake` (a `threading.Event`,
0.5s timeout) rather than busy-polling. All blocking (sleeps, prompts,
default-state pauses, retry-on-locked-hardware) happens **only on this worker
thread** — the GUI thread never blocks. `engine.py` imports no Qt; the GUI
subscribes via `gui/engine_bridge.py::EngineBridge`, which re-emits every
`on_*` callback list as a Qt `Signal` so delivery is queued onto the GUI
thread automatically. `run_headless.py` and everything in `tests_manual/`
subscribe to the same `on_*` lists directly with plain Python callables — this
is what "framework-agnostic" buys: identical engine behavior under GUI,
headless CLI, and test scripts.

Callback lists (append callables; each fires on the worker thread):
`on_step_started`, `on_step_finished`, `on_progress`, `on_prompt`, `on_error`,
`on_default_state_violation`, `on_automation_running_changed`,
`on_queue_changed`, `on_queue_halted_changed`.

### Queue / dispatch / run

- `enqueue_job(job)` appends to `self._queue` under `self._lock`, emits
  `on_queue_changed`, sets `self._wake`.
- `_next_job()` returns the head of `self._queue` unless `self._queue_halted`
  is set (see Abort below), in which case it returns `None` even though jobs
  are still sitting in the queue.
- `_run_job(job)` (line ~210) is the hardware-lock gate: it does
  `self.hw.actuation_lock.acquire(blocking=False)`. If that fails (the Fill
  Testing tab or Mixing Volume runner currently holds it), it logs once
  (`_hw_wait_logged` dedupes the message), sleeps 0.5s, and returns — the job
  stays at the head of the queue and is retried next loop tick. On success it
  calls `_run_job_locked(job)` inside `try/finally` so the lock is always
  released.
- `_run_job_locked(job)`: sets `_running=True`/`_current_job`, calls
  `ctx.clear_abort()`, **resets `ctx.step_results = {}` and
  `ctx.last_step_result = None`** (step results are strictly per-job — see
  §3), applies `job.timing_overrides` on top of the base timings via
  `core.context.merge_timings` (restored in the `finally`), then runs
  `job.steps` in order via `_run_step`. Any step returning `False` sets
  `aborted=True` and breaks. `finally` restores base timings, pops the job
  from the queue (`_pop_job`), and clears `_running`.
- `_run_step(job, step)` → `True` to continue, `False` to stop the job. Order:
  pre-step default-state gate → `_dispatch(step)` (catches `AbortedProcedure`
  and generic `Exception`) → post-step default-state gate. A generic exception
  triggers `_wait_for_resume()` — the operator can Resume (treats the step as
  passed, `ok=True`) or Abort (job stops).
- `_dispatch(step)`: for `kind=="appendix"`, looks up `APPENDIX_MAP[step.ref]`
  and calls `entry.run(hw, ctx, **step.params)`; for any step with `step.run`
  set (`kind in {"inline","phase"}`) calls `step.run(hw, ctx, **step.params)`.
  The return value is stored on `ctx.step_results[step.id]` and
  `ctx.last_step_result` — see §3 in the README and `MixingVolumeRecorder` in
  §5 below for why this exists.

### `Hardware.actuation_lock`

A plain `threading.Lock()` on the `Hardware` object (`hardware/registry.py`
line ~88). Every actor that drives relays on its own thread —
`ProcedureEngine._run_job`, `FillTestRunner.run`, the mixing-volume runner, the
Gas Flow Manual Control panel — acquires it **non-blocking** before actuating and
backs off (refuse-and-retry, or refuse-and-report) if it can't get it. This is
the single mechanism preventing two automated drivers from touching relays
concurrently. Note: code running *inside* an engine-dispatched step (e.g.
`core.sensing.dose_to_pressure`, `FillTestRunner.dose_only()`) must **never**
acquire this lock itself — the engine already holds it for the whole job on
this thread, and it's non-reentrant, so a second acquire would self-deadlock.
This is explicitly called out in several appendix-adjacent docstrings (e.g.
`core/fill_test_runner.py`'s `dose_only()`).

### Abort handling

Two layers:
- `ctx.check_abort()` (`core/context.py`) raises `AbortedProcedure` if
  `RunContext._abort` (a `threading.Event`) is set. `ctx.sleep()` and
  `ctx.prompt()` poll it internally so a wait/prompt is interrupted within
  ~100ms. Appendix bodies call it directly at points where an early exit needs
  cleanup (see `fill_test_job.py`'s `prepare()`).
- `ProcedureEngine.abort_current_subprocess()` calls `ctx.request_abort()`
  **and** sets `self._queue_halted = True` (emits
  `on_queue_halted_changed(True)`). Halting (not clearing) the queue is
  deliberate: Abort means "stop touching hardware right now", not "discard my
  queued work" — see the long docstring at `engine.py:138`. `resume_queue()`
  is the only way to un-halt; it's a distinct action from `resume()`, which
  only continues past a *paused* default-state violation or step error
  (`_wait_for_resume`).

### Default-state checking

`_default_state_gate(skip_check, when="before"/"after", step)` calls
`core.safety.check_default_state(hw, halt_on_failure=False)` before *and*
after every single step (not just every appendix). On violation: emits
`on_default_state_violation`, then either continues silently (if
`skip_check` — from `step.skip_default_state_check_on_failure`) or emits
`on_error` and blocks on `_wait_for_resume()`. `check_default_state` compares
each `AC`'s **last-commanded** state (no coil-status readback exists) against
its default; manual components (`is_default_state() -> None`) are skipped;
the watchdog (`WD`) is excluded by name as defense in depth (it's already
`kind: reserved` in `components.yaml`).

### GUI vs. headless

Both drive the exact same `ProcedureEngine` instance/API:
`gui/main_window_support.py` constructs `ProcedureEngine(hw, timings,
simulate=..., skip_waits=..., ignition=...)` and wraps it in
`EngineBridge`; `run_headless.py` and every `tests_manual/run_*` script build
one directly and subscribe plain callables. No behavior differs between the
two paths — only how progress is delivered to a human.

### `ctx.step_results`

`RunContext.step_results: dict[step.id -> return value]`, plus
`ctx.last_step_result`. Populated by `engine._dispatch` after every step,
cleared at the start of every job (`_run_job_locked`). This is what lets a
later inline step in the same job read a number an earlier appendix step
*actually measured* (e.g. Appendix D's achieved vacuum, Appendix G's settled
fill pressure, Appendix E's settled post-mix pressure) instead of re-reading
the sensor and getting a later, differently-settled value. Primary consumer:
`mixing_volume_job.py`'s `MixingVolumeRecorder.check_vacuum` /
`.record_cycle`, which pull `out.get("vacuum_torr")` /
`fill_out.get("final_pressure_torr")` / `mix_out.get("settled_pressure_torr")`
by `step.id`.

---

## 3. Appendix architecture

### `appendix_map.py` — "the entire relettering seam"

Concretely: **appendix modules are named for what they *do*
(`air_flush_chamber.py`), never for their procedure-document letter.**
`APPENDIX_MAP: dict[str, AppendixEntry]` (keyed "A".."R" minus "J") is the
*only* place that associates a letter with a module. If a future procedure
revision (V4) reletters or reorders appendices, or removes one (as V3 did with
"Additional Fuel Reactants", the old Appendix J), the fix is: edit the keys in
this dict and the ordering lists inside `master_phases/*.py` — **no appendix
module is renamed, no appendix function body changes.** V3 already exercised
this: Appendix J's module was simply deleted along with its entry in this
dict, and letters K–R were left as-is (V3 leaves the letter gap rather than
shifting every later appendix down one). `by_letter(letter)` and
`by_name(module_name)` (used by `tests_manual/run_appendix_simulated.py` and
`run_headless.py --appendix`) are the two lookup directions.

`AppendixEntry` fields: `letter`, `name` (display), `module` (the appendix
module — `.run` property forwards to `module.run`),
`skip_default_state_check_on_failure` (True **only** for Appendix O — see
below), `estimate_fn(timings) -> seconds` (via the `_sum(section, *keys)`
factory, which sums named `timings.yaml` fields — used for Job Queue ETA
display), `param_hint` (non-empty string means the GUI must collect
`key=value` params before this can be queued, e.g. `"gas_valve=V1..V8,
target_pressure_torr=<Torr>"` for G).

### Anatomy of a typical appendix function

Every `procedures/appendix/*.py` module exports:
- `NAME` — display string (also used by `AppendixEntry.name` in some cases,
  though `appendix_map.py` mostly re-specifies its own `name=` string).
- `run(hw, ctx, **params) -> dict | None` — the actual sequence. Pattern:
  `t = ctx.t("<section>")` pulls this appendix's `timings.yaml` section;
  `ctx.narrate(...)` announces the appendix; a linear sequence of
  `hw["LABEL"].open()/.close()/.on()/.off()/.elevate()/.default()` calls
  interleaved with `ctx.sleep(t["key"])` and, where a wait-for-condition is
  needed, `core.sensing.wait_until_below/above/steady` or
  `sensing.measure_leak_rate`/`sensing.dose_to_pressure`. Ends by restoring
  every valve it opened to default (closed) — **valves closed on every normal
  exit path is a hard invariant** (see §7). Several appendices end by calling
  another appendix's `run(hw, ctx)` directly as their own cleanup tail (e.g.
  A, C, G, P all end with `evacuate_manifold.run(hw, ctx)`; Q ends with
  `clean_system.run(hw, ctx)`) — appendices compose by direct function call,
  not just via master phases.
- Appendices that measure something return a small dict: D →
  `{"vacuum_torr": ...}`, G → `{"final_pressure_torr": ..., "leak_rate_torr_per_min": ...}`,
  F → `{"final_pressure_torr": ...}`, E → `{"settled_pressure_torr": ...}`,
  B → `{"final_vacuum_torr": ..., "leak_rate_torr_per_min": ...}`. Others (A,
  C, H, I, K, L, M, N, O, P, Q, R) return `None`/nothing meaningful.

### Full letter → module map (current, V3)

| Letter | Module | Notable |
|---|---|---|
| A | `air_flush_chamber` | ends with `evacuate_manifold.run` |
| B | `vacuum_test` | see ambiguity note below |
| C | `post_ignition_purge_chamber` | **no longer exempt** from default-state halt in V3 (was in V2) |
| D | `evacuate_chamber_with_mixing_pump` | raises `VacuumNotReachedError` if it can't reach `global.vacuum_threshold_torr` (unless `ctx.simulate`) |
| E | `run_mixing_line` | returns settled post-mix pressure |
| F | `add_liquid_reactants` | PID dose via LCV; V2's re-dose retry loop removed |
| G | `add_gas_reactants` | PID dose via MFGV; ends with `evacuate_manifold.run` |
| H | `evacuate_manifold` | opens all mapped gas-flow branches, never GIV — manifold only, not chamber |
| I | `change_capacitor_bank` | mostly operator prompts; HIGH VOLTAGE; software discharge is best-effort |
| — | *(J removed in V3, no module)* | |
| K | `request_user_inputs` | validates capacitor voltage ≤ 15 kV; echoes recipe to log |
| L | `evacuate_and_fill_reactant_lines` | bleeds one gas line; needs `gas_valve` param |
| M | `purge_liquid_line` | V3 added LCV to the bleed path |
| N | `check_vp_mp_function` | operator-audible pump check, startup only |
| O | `check_solenoid_actuation` | **the one exemption** — see below |
| P | `clean_system` | long deep pumpdown (`deep_pumpdown_sec`, default ~1hr per timings.yaml comment) |
| Q | `hand_clean_chamber` | fully manual walkthrough, ends by calling `clean_system.run` |
| R | `vacuum_vent_chamber` | V3 added MPIV + HFGV to the vent path |

### Notable / unusual appendices

- **`vacuum_test.py` (Appendix B)** — documented procedure ambiguity in its
  module docstring: "the doc lists 'Close MVV' though MVV is never opened in
  this appendix, and does not explicitly close SPTV at the end." The
  implementation closes both defensively (MVV close is a no-op since it's
  never opened) to honor the doc's global "every subprocess ends in default
  state" rule, flagged as "flag for V3 cleanup" — i.e. this is a known
  doc/code mismatch, not a bug to silently fix.
- **`check_solenoid_actuation.py` (Appendix O)** — the **only** appendix with
  `skip_default_state_check_on_failure=True` in `appendix_map.py`. It
  deliberately cycles every solenoid (`_SOLENOID_ORDER` list, hardcoded labels
  for non-supply valves) plus every valve carrying the `"supply"` role
  (`hw.by_role("supply")`, so adding a supply valve in the Relay Map tab
  extends this check automatically) through `.elevate()`/`.default()` with an
  operator confirmation prompt at each transition, and ends with the system
  **not** in default state on purpose — the docstring says so explicitly, and
  the caller (startup sequence) is expected to air-flush afterward via
  Appendix A. V2 also exempted Appendix C the same way; V3 dropped that
  exemption (see `safety.py`'s module docstring and `post_ignition_purge_chamber.py`'s
  own docstring — this is called out redundantly in three places, a signal of
  how safety-relevant it is).
- **`change_capacitor_bank.py` (Appendix I)** — HIGH VOLTAGE HAZARD appendix.
  Attempts a software capacitor discharge
  (`ignition.discharge_capacitor()`), but catches `NotImplementedError` /
  `IgnitionUnavailableError` and, on failure, **loudly tells the operator to
  treat the bank as LIVE** and proceed with manual discharge only — it never
  silently assumes the software discharge worked, "because there is no
  readback to CONFIRM the bank is discharged, so the manual discharge box
  steps ... are never skipped" (i.e. manual discharge prompts run
  unconditionally regardless of whether the software step succeeded).
- **`request_user_inputs.py` (Appendix K)** — not really a "request" in this
  program (ProcedureV3 describes it as a live non-linear input-collection UI;
  here that's the Equivalence Sweep / Recipe Builder). This shim just
  validates/echoes an already-built `recipe` dict passed in via
  `params={"recipe": ...}` — enforces the 15 kV DC capacitor safety maximum
  (`_MAX_CAPACITOR_KV = 15.0`) and raises `ValueError` if exceeded. If no
  recipe is passed (e.g. queued standalone with no params) it just logs
  "using defaults from timings.yaml" and returns `{}`.
- **`hand_clean_chamber.py` (Appendix Q)** — entirely manual step-by-step
  operator prompts (`_STEPS` list of ten instructions covering torque-wrench
  disassembly), then calls `clean_system.run(hw, ctx)` (Appendix P) at the
  end. Only reachable via the Procedures tab's separate "End Sequence + Hand
  Clean" button (`hand_clean=True` param to `end_sequence.build_steps`) — not
  part of the default end sequence.

---

## 4. Master phases

`procedures/master_phases/*.py` each export `build_steps(params, ...) ->
list[StepSpec]`. They contain no hardware calls of their own except a handful
of small inline helper functions (narration, prompts, one gas-flood open/sleep/close in
`ignition_post_ignition.py`); the actual work is `appendix_step(letter, ...)`
calls composed in order, which is what makes `appendix_map.py` +
these ordering lists "the entire relettering seam" (§3).

- **`startup_sequence.py`** — startup checks/prompts → default-state check
  (`halt_on_failure=True`, inline) → Appendix O (Check Solenoid Actuation) →
  Appendix N (Check VP/MP Function) → open-bottles prompt → **one Appendix L
  (Evacuate/Fill Reactant Line) per gas in `params.gas_targets`** (this is why
  the README says startup "bleeds one reactant line per gas in use" — the
  valve list comes from whatever the Equivalence Sweep currently has
  configured, passed in via `params`) → open-liquid-container prompt →
  Appendix M (Purge Liquid Line) → Appendix A (Air Flush Chamber) → an inline
  **placeholder** step (`_air_purge_mixing_lines_placeholder`) narrating that
  ProcedureV3's "Air Purge Mixing Lines" step has **no corresponding appendix
  A–R** and is skipped — a genuine, still-open procedure-doc gap, not a bug —
  → Appendix B (Vacuum Test) → Appendix K (Request User Inputs, validates the
  recipe) → prepare-ignition prompts. Appendix I (Change Capacitor Bank) is
  **not** bundled here; it's queued standalone from the Procedures tab.
- **`end_sequence.py`** — three steps: default-state check (halts on failure)
  → Appendix P (Clean System) → optionally Appendix Q (Hand Clean Chamber) if
  `build_steps(hand_clean=True)`. This phase was dropped once (deemed
  redundant with the engine's own post-step default-state check +
  standalone Appendix P) and reinstated once Procedures became a first-class
  tab, so "end the session" is one click, not something rebuilt from a list
  of appendices each time.
- **`filling_chamber.py`** — Appendix D (evacuate + implicit leak check) → an
  inline narration note about reviewing the leak rate → Appendix F (Add
  Liquid Reactants) *only if* `params.liquid_target_pressure_torr is not
  None` → Appendix G once per entry in `params.gas_targets`, **sorted
  smallest-to-highest `target_pressure_torr`** → Appendix E (Run Mixing
  Line). This is the "middle" of an experiment, reusable standalone from the
  Procedures tab (borrowing "the first point of the currently previewed
  sweep" per the README) or as the first half of `build_experiment_job`.
- **`ignition_post_ignition.py`** — flood manifold with air (V4, inline) →
  ignite (inline `_ignite_inline`, see §7 for the HVPS-stub handling) →
  Appendix C (Post-Ignition Purge Chamber) → Appendix R (Vacuum Vent Chamber)
  → Appendix A (Air Flush Chamber) → Appendix R again. Called once per trial
  from `build_experiment_job` (`jobs.py`), with `trial=` threaded through for
  step naming/labels and the DPT trace tag (`f"trial{trial+1}"`).

### GUI one-click mapping

`gui/procedures_panel.py`: "Queue Full Startup Sequence" button →
`_add_startup_sequence()` → `startup_sequence.build_steps(params)` wrapped
into a `Job` named `"Startup Sequence"` via `self._enqueue(...)`. "Queue Full
End Sequence" / "End Sequence + Hand Clean" → `_add_end_sequence(hand_clean=
False/True)` → `end_sequence.build_steps(hand_clean=...)`. Both are literally
just `engine.enqueue_job(Job(name=..., steps=build_steps(...)))` — no
special-casing in the engine itself; a "master phase" is just a particular
way of building a `Job.steps` list.

---

## 5. The three "job" files

All three follow the same shape: a small stateful `*JobRunner`/`Recorder`
class holds state across step boundaries (because valves opened in step 1
must still be open when step 2 runs), a private `_inline(name, fn, ...)`
helper wraps a bound method as a `StepSpec(kind="inline", run=fn)`, and a
`build_*_job(...)` function assembles the `Job`. All three exist *as jobs*
(rather than owning their own thread) for the identical reason: they actuate
the same shared relays as automation, so before this refactor each tab had to
take `hw.actuation_lock` itself and refuse to run whenever the engine held it
— two schedulers, two lock holders. Now there is exactly one scheduler
(`ProcedureEngine`) and one lock holder.

- **`fill_test_job.py`** — `FillTestJobRunner` (prepare → dose → finish →
  verify, 4 inline steps, **no appendix steps**). Reproduces Appendix G's
  valve *sequence* (SPTV → supply valve → wait → GIV → dose → close) but
  around a **swappable** control scheme (`FillTestRunner.dose_only()`) instead
  of calling Appendix G itself — because the entire point of the Fill Testing
  tab is comparing different dosing schemes before one becomes
  `dose_to_pressure`'s production body. `dose_only()` is the same lock-free
  entry point `core.sensing.dose_to_pressure` calls, since the engine already
  holds the actuation lock for the whole job. Steps 1–3 set
  `leaves_valves_open=True` (skip the default-state gate) because they
  legitimately hold SPTV/supply/GIV open across step boundaries; step 4
  ("verify") is a no-op whose only job is to let the engine's own pre-step
  default-state check confirm everything really closed. Does **not** run
  Appendix G's trailing `evacuate_manifold()` — that would make rapid
  scheme-comparison iterations impractically slow; it's one click away
  (Appendix H) when actually done tuning.
- **`mixing_volume_job.py`** — `MixingVolumeRecorder`. **Expands into real
  appendix steps** because it genuinely *is* a sequence of appendices: per
  cycle, `D` (evacuate) → `H` (purge manifold, **first cycle only** — see the
  module docstring's reasoning: Appendix G already ends with its own
  manifold evacuation, so cycles 2+ don't need it) → `G` (fill to this
  cycle's target) → `E` (run mixing line + settle), with inline recorder
  steps (`check_vacuum`, `record_cycle`) interleaved that pull numbers out of
  `ctx.step_results` by the appendix `StepSpec`'s `.id` (captured as a closure
  variable, e.g. `evac_step=evac`) rather than re-reading SPT. Supports a
  **fill-pressure sweep** (`cfg.targets`, comma-separated list) and a repeat
  count per target; a final inline step (`finish`) writes the CSV row(s) and
  the persisted `data/mixing_volume.json` factor via
  `core.mixing_volume_runner.record_result`. Applies
  `timing_overrides={"run_mixing_line.mix_duration_sec": cfg.mix_duration_sec}`
  on the `Job` itself (not per-step) so the whole job's Appendix E calls use
  the operator-set mix duration.
- **`pulse_characterization_job.py`** — `PulseCharacterizationJobRunner`.
  Same 4-inline-step shape as `fill_test_job.py` (open/characterize/close/verify)
  **plus** conditional evacuation. Unlike a fill test (which drives toward a
  target via a controller), this drives a **fixed caller-given list of open
  times through the selected branch** with no controller and no target — it exists to
  *measure* the assumption a pulse-dose controller's `Kp` makes (pressure
  rise scales with commanded open time), not to tune anything. It calls the
  real Appendix D (`evacuate_chamber_with_mixing_pump.run(hw, ctx)`) directly
  — not via `appendix_step`, since this job's steps are inline, not a
  `Job.steps` entry — whenever chamber pressure exceeds `EVACUATE_ABOVE_TORR
  = 200.0`, both before trial 1 and after every subsequent pulse (not just at
  sweep end), each time fully de-energizing the selected branch/GIV/supply/SPTV first via
  `hw.close_many(...)` (Appendix D never touches the supply valve itself, so
  leaving it open would fight D's pumpdown) and reopening the same sequence
  afterward. Logs every pulse to `core/pulse_characterization_log.py`'s
  cross-run CSV (`append_rows`), unconditionally, on every exit path
  (success, abort, ceiling breach, or an unrelated hard failure like Appendix
  D itself raising `VacuumNotReachedError` mid-sweep) — partial data from an
  interrupted sweep is still logged rather than discarded.

### Why `mixing_volume_job` expands into appendices but `fill_test_job` doesn't

Per the README (`## Both tabs run as queued jobs`) and confirmed by reading
both files: `Job.steps` is a flat, inspectable list specifically so the Job
Queue panel can show real sub-process names with real ETAs. The mixing-volume
measurement genuinely *is* a sequence of the existing D/H/G/E appendices with
nothing else going on, so building it from `appendix_step(...)` calls is both
correct and gives free queue visibility. The fill test's entire *purpose* is
to let an operator swap the one thing Appendix G's dosing step normally is
(`dose_to_pressure`) for something else under test — appendix G's *sequence*
is reproduced by hand in inline steps precisely so the metering call in the
middle can be a scheme picked at the GUI, which calling `appendix_step("G",
...)` (fixed to always call `dose_to_pressure`) could never allow.

---

## 6. Cross-component connections

**Imports from `core/`:**
- `core.context` — `RunContext`, `AbortedProcedure`, `merge_timings` (engine + every job file)
- `core.safety` — `check_default_state`, `DefaultStateCheckError` (engine, master phases' inline default-state steps)
- `core.sensing` — `wait_until_steady/above/below`, `measure_leak_rate`, `dose_to_pressure` (appendix bodies: A uses none directly; D/B/G/F/E/P call these; H/M/N/O/Q/R/L/I/K/C/A do simple sleeps only or none)
- `core.fill_test_runner` — `FillTestRunner`, `FillTestError`, `FillTestCeilingBreach`, `FillTestAborted`, `PulseCharacterizationRunner`, `PulseCharacterizationResult`, `ABSOLUTE_PRESSURE_CEILING_TORR` (`fill_test_job.py`, `pulse_characterization_job.py`, `mixing_volume_job.py`)
- `core.mixing_volume`, `core.mixing_volume_runner` — `mixing_volume_job.py` only
- `core.pulse_characterization_log` — `pulse_characterization_job.py` only

**Imports from `hardware/`:**
- `hardware.hvps_ignition_stub` — `IgnitionUnavailableError` (`change_capacitor_bank.py`, `ignition_post_ignition.py`); `IgnitionSystem` itself is constructed elsewhere (GUI/headless) and reaches procedure code only via `ctx.ignition`.
- Every appendix indexes `hw["LABEL"]` (a `hardware.registry.Hardware.__getitem__` lookup) — this is the entire hardware surface appendix code touches; nothing imports `hardware.components` directly.
- `hw.close_many(labels, log_fn=...)` — used by `fill_test_job.py` and `pulse_characterization_job.py` for concurrent cleanup closes (see §7).
- `hw.by_role("supply")` — used by `check_solenoid_actuation.py` (Appendix O).

**Imports from `config/`:** none directly (no appendix or job file opens a
YAML file itself) — all config reaches procedure code pre-parsed, through
`ctx.timings` (from `timings.yaml`, loaded by the GUI/headless entry point
and passed into `ProcedureEngine(hw, timings, ...)`) and through `Hardware`'s
own loading of `components.yaml`/`relay_map.yaml`. `ctx.t("<section>")` is
the standard per-appendix accessor.

**What in `gui/` drives this layer:**
- `gui/main_window_support.py` constructs the single `ProcedureEngine` instance for the app.
- `gui/engine_bridge.py::EngineBridge` re-emits engine callbacks as Qt signals.
- `gui/procedures_panel.py` — the Procedures tab; queues master phases (Startup/End/Filling Chamber/Ignition-Post-Ignition) and individual appendix steps via `entry.run`/`appendix_step`, and enforces `param_hint` (refuses to queue params-required appendices without them).
- `gui/sweep_builder_panel.py` — builds `RecipeParams` → `build_experiment_job` (in `jobs.py`) for the Equivalence Sweep.
- `gui/fill_test_panel.py`, `gui/mixing_volume_panel.py` — build and enqueue `fill_test_job.py`/`mixing_volume_job.py` jobs respectively.
- `gui/gas_flow_manual_control_panel.py` — also touches `ProcedureEngine`/`actuation_lock` context for manual gas-flow duty-cycling, locking the same way.
- `gui/job_queue_panel.py` — reads `engine.queued_jobs()` / step names live; this is why **step names must be unique within a job** (keyed by name for live row updates).

---

## 7. Gotchas / invariants / known-incomplete pieces

- **`hardware/hvps_ignition_stub.py` is NOT fully stubbed.** HVPS on/off
  (relay 29), the internal discharge relay (`trigger()`,
  `discharge_capacitor()`, `energize_relay()`), and `set_charge_voltage()` are
  all **real** (via `nidaqmx`, lazily imported). **Only `read_voltage()` and
  `read_current_draw()` raise `NotImplementedError`** — there is no readback
  hardware yet. `ignition_post_ignition.py::_ignite_inline` calls both inside
  nested `try/except NotImplementedError` blocks and narrates `"[STUB] HVPS
  voltage readback not available yet."` rather than crashing; similarly a
  `trigger()` failure (`NotImplementedError` from missing `nidaqmx`, or
  `IgnitionUnavailableError` from a DAQ error) is caught, surfaced via
  `ctx.error(...)`, and followed by `ctx.prompt("Ignition hardware
  unavailable ... Acknowledge to continue to the post-ignition purge.")` — the
  phase always proceeds to Appendix C/R/A/R regardless of whether the spark
  actually fired. `_judge_dpt` separately flags (log only, never raises) a
  DPT trace whose peak never clears 3× baseline noise — i.e. "no burn
  detected."
- **Step-name uniqueness within a job is required**, not just cosmetic —
  `gui/job_queue_panel.py` keys its live per-step status rows by step
  **name**. `mixing_volume_job.py` and `pulse_characterization_job.py` both
  bake the cycle index (and target, for a sweep) into every step name for
  exactly this reason. If you add a new job builder with a loop, name every
  step uniquely or the queue panel will show the wrong row updating.
- **The default-state-skip flag** (`StepSpec.skip_default_state_check_on_failure`,
  set via `appendix_step()`'s lookup of `AppendixEntry.skip_default_state_check_on_failure`,
  or directly on inline `StepSpec`s via `_inline(..., leaves_valves_open=True)`
  in the job files) suppresses **both** the before- and after-step
  default-state gate for that one step. It exists for two different reasons
  depending on caller: Appendix O sets it because it *deliberately* ends in a
  non-default state (only appendix-level exemption in `appendix_map.py`); the
  job files set it on interior steps that legitimately hold valves open
  across a step boundary that isn't the job's real end (fill test steps 1–3,
  pulse characterization's prepare/characterize/finish, mixing-volume's
  appendix steps do NOT need it because Appendix D/G/E/H are themselves
  well-behaved — only the job's own non-appendix "prepare/dose/close" inline
  steps in `fill_test_job.py`/`pulse_characterization_job.py` need it). The
  invariant is never silently dropped: a trailing no-op `verify` step with
  **no** flag is what lets the engine's own pre-step check confirm the real
  return to default.
- **Valve-closed-on-every-exit-path is enforced by hand, not by the
  engine.** Every appendix module and every `*JobRunner` class closes what it
  opened in its own `try/except`/`finally`-equivalent logic (often explicit
  `except BaseException: self._close_all(hw); raise` rather than a `finally`,
  specifically so an **operator abort** can skip cleanup on purpose — see
  "ABORT MEANS STOP" in `fill_test_job.py`/`pulse_characterization_job.py`:
  closing motor-ball valves costs real travel time, and the entire point of
  Abort is getting the hardware back *instantly*, not after automation tidies
  up). `hw.close_many(labels, log_fn=...)` (`hardware/registry.py`) closes
  several components **concurrently** via daemon threads specifically to
  avoid stacking N × `motor_valve_close_sec` (15s default) serial waits on
  cleanup — this was a real, previously-reported bug ("abort took 30+
  seconds to get manual control back").
- **Pressure ceiling**: `core.fill_test_runner.ABSOLUTE_PRESSURE_CEILING_TORR`
  is checked against the **raw** SPT reading (never a ratio, never a model
  estimate) at multiple points — inside `dose_to_pressure`/`dose_only()` at
  `pwm_switch_sec` cadence, and explicitly in `mixing_volume_job.py`'s
  `MixingVolumeRecorder._check_ceiling` on every vacuum/pressure reading it
  records. A breach is a **hard fault** (`MixingVolumeCeilingBreach`,
  `FillTestCeilingBreach`) that closes every valve first, then raises —
  contrast with an operator abort, which does *not* close valves (see above).
- **Appendix D never touches the supply valve.** `evacuate_chamber_with_mixing_pump.py`
  manages `VP/MVV/GIV/HFGV/MPIV/MP32/SPTV/VRV` but not the gas/liquid supply
  valve — callers (`pulse_characterization_job.py`'s
  `_evacuate_if_above_threshold`) must explicitly close the supply valve
  themselves before invoking Appendix D, or D's pumpdown fights a live gas
  feed and can time out into `VacuumNotReachedError`.
- **Appendix C lost its V2 default-state exemption in V3** — this is stated
  three times independently (`appendix_map.py`, `core/safety.py`,
  `post_ignition_purge_chamber.py`), which signals it's an easy thing to
  regress if a future edit reintroduces the exemption without realizing it
  was deliberately removed.
- **`startup_sequence.py`'s "Air Purge Mixing Lines" step is a documented gap**,
  not a bug: ProcedureV3 lists it but defines no matching appendix A–R. The
  inline placeholder narrates this and continues; do not "fix" it by
  inventing a new appendix without checking the actual procedure doc first.
- **Capacitor voltage safety ceiling** is enforced in exactly one place:
  `request_user_inputs.py` (Appendix K), `_MAX_CAPACITOR_KV = 15.0`, raises
  `ValueError` if `recipe["capacitor_voltage_kv"] > 15.0`. This appendix must
  remain in the startup sequence (or be called some other way) for that check
  to run against a queued experiment's recipe.
- **`Job.timing_overrides` and `StepSpec.params` are per-job, restored after.**
  `merge_timings` never mutates the base dict; `_run_job_locked`'s `finally`
  always restores `ctx.timings = base_timings`, even on abort/exception — a
  future job never inherits a stale override.

---

## 8. Where to look to verify a change

- `python -m tests_manual.run_appendix_simulated <module_name> --simulate
  [--param key=value ...]` — runs one appendix directly against
  `SimulatedRelayBackend`/`SensorHub(simulate=True)`, **no engine, no GUI**.
  Fastest way to sanity-check a single appendix edit's control flow and
  return value.
- `python -m tests_manual.run_master_phase_simulated` — builds a real
  `ProcedureEngine`, enqueues a Startup Sequence job + a full experiment job
  (`build_experiment_job`) with `skip_waits=True`, and prints every engine
  callback (step start/finish, progress, errors, default-state violations,
  running-state changes) to stdout. This is the fastest way to verify a
  master-phase-level or engine-level change end-to-end headlessly.
- `python -m tests_manual.check_queued_tests` — verifies the Fill Test /
  Mixing Volume tabs behave correctly as jobs on the engine's queue
  (`fill_test_job.py` / `mixing_volume_job.py` specifically).
- `python -m tests_manual.check_close_many` — verifies `Hardware.close_many`'s
  concurrent-close behavior used throughout the job files' cleanup paths.

Other `tests_manual/` scripts are covered in a separate handoff doc; the four
above are the ones most directly exercising this component.
