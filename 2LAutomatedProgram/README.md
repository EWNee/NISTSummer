# 2L Chamber — Automated Control

Automated procedure engine + GUI for the 2-liter combustion chamber. Runs the
subprocesses defined in `ProcedureV3.docx` (July 27, 2026) against the real
relay/valve hardware and static pressure gauges.

The **dynamic pressure transducer (DPT) is live** — see below. The **spark
trigger** is still a placeholder (`hardware/hvps_ignition_stub.py`): the HVPS
on/off relay is real, but firing and the voltage/current readback raise
`NotImplementedError`, which the ignition phase catches and surfaces rather than
crashing the run.

## What changed in ProcedureV3

- **Three new valves.** `GCV` (gas control, relay 17) and `LCV` (liquid control,
  relay 3) are fast **solenoids** used to *meter* a charge; `HFGV` (high-flow
  gas, relay 18) is a motor/ball **bypass around GCV** for bulk flow. Dosing
  (Appendix F/G) now closes the loop on GCV/LCV instead of bang-banging GIV /
  LIPV, and every bulk-flow step (A, C, D, H, P, R) opens HFGV alongside GIV.
- **`LCV` took relay 3**, which was `V3`'s in V2 — see the Relay Map note below.
- **R1/R2 got their own valves** (`V7`, `V8`), so `V1` is CO2-only and `V2` is
  CH4-only. The manual `MV1`/`MV2` swap valves are gone, and with them
  **Appendix J (Additional Fuel Reactants)** — there is nothing left to swap.
  Letters K–R are unchanged; V3 leaves the J gap rather than relettering.
- **Appendix C no longer skips the default-state check.** V2 carried an explicit
  "DO NOT HALT PROGRAM IF DEFAULT STATE CHECK FAILS" on the post-ignition purge;
  V3 dropped it, so C halts like any other appendix. Appendix O remains the only
  exemption.
- **Appendix F's re-dose retry loop is gone** (PID on LCV replaces it), so
  `deviation_threshold_torr` / `max_repeat_attempts` left `timings.yaml`.
- `V3`/`V7`/`V8` are listed as relay **"N/A"** — not wired yet. They're seeded
  onto relays 19–21 so the procedure runs end to end; move them in the Relay Map
  tab once the real wiring exists.

`2LManualProgram/GUI/control_gui.py`'s `RELAY_LABELS` has **not** been updated —
it still shows relay 3 as "V3 (R3)" and has no entries for 17–21. That tree is
Michael's; `tests_manual.smoke_check_components_yaml` reports the mismatch as
warnings so it stays visible until reconciled.

## GUI layout

Seven tabs (`gui/main_window.py`):

- **Control Center** — Manual Control Panel, Job Queue, Timing, Message
  Window, Terminal, and a single pressure readout (pick which gauge from a
  dropdown). The day-to-day operating view.
- **Recipe Configurator** — Job Queue, the Subprocess Library (every master
  phase and Appendix A-R, addable individually), and the Recipe Builder
  (gas/liquid targets, ignition energy, trial count, timing overrides). Where
  you plan a single run before it starts.
- **Equivalence Sweep** — generate a 2D grid of test conditions (equivalence
  ratio × total pressure) and queue one experiment per point; see below.
- **Sensors** — every live gauge readout at once, including the DPT (with its
  Zero button); see below.
- **Relay Map** — which relay drives which component, and which valves carry
  which role; see below.
- **Terminal** — a large view of the terminal, for when you're mostly typing
  manual commands.
- **Lab Notes** — a persistent freeform notebook; see below.

Job Queue and Terminal each appear on two tabs (Control Center + Recipe
Configurator / Terminal respectively) — there's only one instance of each;
switching tabs moves the widget into the active tab rather than duplicating it,
so its log/tree contents and background polling are untouched by the move.

## Running

```
python main.py --simulate     # no hardware — fake relays/sensors, skipped waits
python main.py                # live hardware (acquires the shared hardware lock)
```

Headless (no GUI):

```
python run_headless.py --simulate                          # demo experiment
python run_headless.py --appendix vacuum_test --simulate
python run_headless.py --phase startup_sequence --simulate
python run_headless.py --simulate --gas V6=20 --gas V5=100 --liquid 5 --trials 1
```

Only one program may drive the hardware at a time — `main.py` and
`2LManualProgram/control_gui.py` take the same OS lock (`2LManualProgram/.hardware.lock`).

## Queuing subprocesses individually

The **Subprocess Library** panel (collapsible, in the Recipe Configurator tab)
lists every master phase and every Appendix A-R, each addable to the Job Queue
on its own — useful for anything short of a full experiment: running just a
startup check, re-cleaning the chamber, swapping a fuel line, etc.

Startup Sequence, Change Capacitor Bank (Appendix I), Clean System (Appendix P),
and Hand Clean Chamber (Appendix Q) are **only** available this way — they are
not bundled into the Recipe Builder's "Add to Queue" experiment job (which is
just Filling Chamber -> Ignition/Post-Ignition). Queue them explicitly, in
whatever order a given run actually needs (e.g. Startup Sequence once at the
start of a session, then several experiments back-to-back, then Clean System
once at the end — not after every single trial). There's no separate "End
Sequence" master phase; it was only a default-state check (the engine already
runs one after every step) plus Clean System, so Appendix P covers it directly.

A few appendices need extra parameters (which gas valve, target pressure, which
fuel line) — their row in the library has a small `key=value,key=value` field;
the placeholder text shows what's expected.

## Relay Map (rewiring without editing code)

`config/components.yaml` mirrors ProcedureV3's Table 1 and is the **default**.
The **Relay Map** tab writes a thin override file, `config/relay_map.yaml`, that
is layered on top of it at load time (`core/relay_map.py`) — so the bench can be
rewired, or a spare valve pressed into service, without touching the procedure
mirror or any Python.

Each row shows the **procedure's** relay next to the one **in use**, so drift is
visible at a glance; overridden rows are highlighted, and a duplicate relay turns
red and blocks Save. **Save & Apply** persists *and* applies to the live
registry — no restart. **Reset to Procedure Defaults** deletes the override file
outright, so a future procedure revision that moves a valve takes effect instead
of being masked by a stale override. Only rows that actually differ are written,
for the same reason. The tab locks while automation is running.

Roles are edited here too, and they are what replaced the old hardcoded valve
lists:

| role | what it controls |
|---|---|
| `supply` | gets a Recipe Builder partial-pressure field, is a legal `gas_valve` for Appendix G/L, and is cycled by Appendix O |
| `fuel` | selectable as a fuel in the Equivalence Sweep (needs a gamma entry) |
| `oxidizer_o2` / `oxidizer_n2` | where the sweep doses O2 / N2 — exactly one component each |

So adding a valve, or re-roling one, updates the Recipe Builder, the sweep's fuel
rows, and Appendix O automatically. Under V3 the fuel valves default to
**V2 (CH4), V3 (R3), V7 (R1), V8 (R2)** — V1 is CO2-only now and is not a fuel.

## Per-recipe timing overrides

Recipe Builder's collapsible "Timing Configuration" section has one labeled
text box per value in `config/timings.yaml` (~50 of them), grouped under
headers like "Appendix A: Air Flush Chamber" — no need to know the underlying
YAML key names. Every box is pre-filled with its current default; editing one
overrides that value for this recipe only, `timings.yaml` itself is untouched.
Labels and group headers are generated from `procedures/appendix_map.py` and
the key names themselves (`gui/timing_labels.py`) rather than hand-maintained,
so a future V3 that adds or renames timing keys gets labeled fields for free.

Startup Sequence, Filling Chamber, and Ignition/Post-Ignition added from the
Subprocess Library reuse whatever's currently set here too
(`core.context.merge_timings` does the merge; the engine restores the base
timings once the job finishes).

## Permanently changing a default timing

The fields above are per-recipe only. To actually change a default so every
future run starts from it, use one of the two buttons right above the
collapsible "Timing Configuration" section in Recipe Builder:

- **"Edit Default Timings..."** — pops out a form with the same labeled fields,
  grouped by appendix. Save writes straight to `config/timings.yaml`
  (`core/timings_file.py` patches only the changed lines, so every comment and
  the rest of the file's formatting is left completely untouched) and takes
  effect immediately for the rest of the running session — no restart needed.
  Recipe Builder's own fields resync automatically afterward, so a stale
  per-recipe box can't silently undo the permanent change on your next "Add to
  Queue".
- **"Open timings.yaml"** — a shortcut to open the raw file in your default
  editor, for anyone who'd rather hand-edit the YAML directly.

## Lab Notes

The Lab Notes tab is a plain freeform notebook — recipes that worked, minimum-
ignition-energy findings, anything worth writing down — saved to
`2LAutomatedProgram/lab_notes.md`. It autosaves ~2 seconds after you stop
typing, and unconditionally on tab-switch-away and app close, so it isn't
relying on you to remember to save. "Insert Timestamp" drops in a
`## YYYY-MM-DD HH:MM` header to keep entries organized chronologically.

## Equivalence-ratio / pressure sweeps

The **Equivalence Sweep** tab generates a 2D grid of test conditions and queues
one experiment per point. You configure:

- **Fuel** — for each valve carrying the `fuel` role (V2/V3/V7/V8 by default; see
  Relay Map above) pick which fuel it's supplying from the gamma table and its
  mole fraction `X[j]`; the active fractions must sum to **1.00**. A single fuel
  is just one valve at X=1; a blend spreads across valves (e.g. V2 METHANE 0.6 /
  V7 PROPANE 0.4).
- **Oxidizer** — the O2 and N2 mole fractions (sum to 1.00); the O2 fraction is
  `XO2ox` (0.21 for air). Entering one auto-fills the other.
- **Water** — its mole fraction of the wet-oxidizer stream (O2 + N2 + H2O),
  `XH2Oox`; added as liquid via LIPV.
- **Equivalence-ratio** and **total-pressure** ranges (from / to / steps; set
  steps = 1 for a single value).
- Trials per point. (Ignition energy is **not** entered here — it's looked up per
  point; see below.)

**Preview Grid** computes, for every (φ, P) point, the per-valve partial
pressures from the lab's stoichiometry model — with `gammaXsum = Σ X[j]·γ[j]`:
fuel *j* ∝ `X[j]·φ`, O2 ∝ `gammaXsum`, N2 ∝ `(1/XO2ox − 1)·gammaXsum`, H2O ∝
`gammaXsum·(1/XO2ox)·XH2Oox/(1 − XH2Oox)`, normalized to the total pressure —
and shows them in a table, along with the looked-up ignition energy and its
capacitor/voltage setpoint (see below). Fuels dose on their valves, O2 and N2 on
whichever valves hold the `oxidizer_o2` / `oxidizer_n2` roles (V5 / V6 by
default), water → liquid (LIPV). **Queue** turns each row into an ordinary
experiment job (identical to the Recipe Builder's); nothing is queued until you
press it.

**γ (the stoichiometric O2 demand per mole of fuel) lives in
`config/fuels_gamma.csv`** — one row per fuel (name, chemical name, numH, numF,
gamma, MW), seeded from `gamma_refrigerants.xlsx`. Edit it right in the GUI:
**"Edit Gamma Table…"** opens a grid where you can change any value, "Add Fuel"
appends a row, and "Delete Selected" removes rows; Save validates (unique names,
numeric fields, gamma required) and writes the CSV, and the dropdowns reload
immediately. "Reload gamma table" re-reads the file if you edit it externally
instead. The math lives in `core/combustion.py` and is checked
(`tests_manual/check_combustion.py`) against the raw formula and the textbook
methane–air value (φ=1 → 9.5 % fuel).

## Ignition energy lookup

Each condition — (fuel, φ, total pressure, O2 fraction, water fraction) — has a
desired ignition energy, delivered by a capacitor discharge: coarse control by
**swapping the capacitor**, fine control by the **charge voltage** (≤ 15 kV),
with `E[mJ] = 500 · C[µF] · V[kV]²`.

The Equivalence Sweep looks up the target energy for each grid point from
**`config/ignition_energy.json`** (via `core/ignition.py`) — **interpolating and
extrapolating** from the recorded points and **always rounding up** so the
delivered energy is ≥ the target (never under-energize). It then picks a
capacitor + voltage setpoint (`recommend_setpoint`) and shows the energy, its
**source/provenance**, and the setpoint in the preview; the recipe carries them,
and the Ignition phase reports them (and, once the circuit is live, will charge
the HVPS to that voltage — `hardware/hvps_ignition_stub.py::set_charge_voltage`).

Each record is tagged **`original`** (a seeded value) or **`empirical`** (a
measured one, with a timestamp), so what came from tests vs. seeds is always
recoverable. **The seeded records and capacitor list in that file are
PLACEHOLDERS** — set the capacitor inventory to your real bank and replace the
records with measured data.

**Future minimum-ignition (MIE) test integration** (not built yet): when the MIE
test exists, for each condition it characterises it calls
`ignition_table.record_measurement(conditions, energy_mj=<measured>, note=…)`,
which appends a timestamped `empirical` record and saves. The table instance is
shared through the engine stack (`EngineStack.ignition_table`), so measurements
are immediately visible to later sweeps — no other code changes. The read path
(sweep) and the setpoint/round-up guarantee are already in place and tested
(`tests_manual/check_ignition.py`). The interpolation itself is isolated in
`core/ignition.py::_interpolate` (currently inverse-distance weighting) and can
be swapped without touching callers.

## Editing the procedure (for a future V4)

The design keeps *what changes between procedure revisions* separate from *what
doesn't*. The V2 → V3 port exercised every one of these seams and no others:

- **Timings / thresholds** → `config/timings.yaml` (namespaced by subprocess name).
- **Component / relay wiring, and valve roles** → `config/components.yaml` for
  the procedure default, `config/relay_map.yaml` (via the Relay Map tab) for
  local overrides.
- **Which appendix is which letter, and their order** → `procedures/appendix_map.py`
  plus the sequences in `procedures/master_phases/*.py`. This is the *entire*
  relettering seam — appendix files are named for what they do
  (`air_flush_chamber.py`), never for their letter, so a reletter touches only
  the map and the phase sequences, never a subprocedure body. Removing an
  appendix (as V3 did with J) is deleting its module and its map entry.
- **How a valve opens / a gauge reads** → `hardware/` (rarely changes).

Appendix bodies themselves still change when the *steps* change — V3's HFGV and
GCV/LCV additions are edits to the appendix functions, which is correct: that's
the procedure, not configuration.

## Dynamic pressure transducer (DPT)

`hardware/dpt.py`. Signal path: PCB piezo → PCB signal conditioner → NI cDAQ
analog input. It reads a plain AI **voltage** channel (the conditioner has
already done charge-to-voltage), calibrated at **10.22 mV/psi** — the same
constants as `2LManualProgram/DAQ/dynOverTime.py`. Channel and sensitivity live
in `components.yaml`; sample rate and capture window in `timings.yaml` under
`dpt:`. `nidaqmx` is lazy-imported like the other gauge drivers, so `--simulate`
and the config checks run on a machine with no NI driver.

**The DPT is AC-coupled — it measures pressure *change* and drifts, and cannot
tell you absolute chamber pressure (that's SPT).** Every reading is relative to
a baseline, and the two consumers get theirs differently:

- **Live readout** (Sensors tab) subtracts an offset captured by its **Zero**
  button, and says so when it hasn't been zeroed. Drift means a stale zero
  slowly wanders.
- **The ignition shot** derives its baseline from the **pre-trigger samples of
  the capture itself**. This is what ProcedureV3's *"triggers DAQ with 15 ms
  head start"* is actually for: those pre-spark milliseconds are the only
  baseline contemporaneous with the event, so the trace can't be thrown off by a
  stale zero or by where the piezo happened to be resting.

The ignition phase owns the sequence directly — `arm DAQ → wait head start →
fire → read trace` — rather than hiding the DAQ inside `IgnitionSystem.trigger()`,
because **the DAQ is real while the spark is not**. That means the DPT records a
genuine baseline trace on every run *today*, which is how you verify the whole
DAQ chain before the ignition circuit exists; when the spark comes online,
nothing about this path changes. A DAQ failure never blocks the shot — a lost
trace beats refusing to fire an already-filled, already-charged chamber.

Each shot is summarized to the log (peak rise, time-to-peak, baseline noise) and
written to **`data/dpt/trialN_<timestamp>.csv`** (`time_s, voltage_v,
pressure_torr`, with `t=0` at the trigger so baseline samples carry negative
times). Set `dpt.save_traces: false` to log without writing. If the peak doesn't
clear 3× the baseline noise the log says so explicitly — otherwise a "no burn"
trace looks perfectly valid on disk.

**Tune before trusting**: `sample_rate_hz` (50 kHz) must be within your cDAQ
module's max AI rate, and `capture_duration_sec` (1.0 s) should cover the full
burn — both are starting points, like every other value in `timings.yaml`.

## PID fill control

The metering step in Appendix F/G is a single function,
`core.sensing.dose_to_pressure`. ProcedureV3 specifies "Control (PID) GCV/LCV
until SPT reading matches desired pressure", and the appendices now pass the
right solenoid (`GCV` for gas, `LCV` for liquid) instead of GIV/LIPV.

**The controller itself is still the placeholder** — `dose_to_pressure` does a
naive open / poll / close fill and will overshoot on real hardware. The
overdamped PID/PWM loop replaces only that function body; the appendices calling
it don't change. This is the highest-value remaining piece of V3.

## Verifying

```
python -m tests_manual.smoke_check_components_yaml       # config vs. control_gui.RELAY_LABELS
python -m tests_manual.check_relay_map                   # relay/role override layer
python -m tests_manual.check_dpt                         # DPT calibration + capture
python -m tests_manual.check_combustion                  # stoichiometry math
python -m tests_manual.check_ignition                    # energy lookup + setpoint
python -m tests_manual.run_appendix_simulated <name> --simulate
python -m tests_manual.run_master_phase_simulated        # full engine run, headless
```
