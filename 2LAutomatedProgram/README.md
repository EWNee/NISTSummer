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

Four tabs (`gui/main_window.py`), following the shape of a session:

- **Control Center** — the live-experiment cockpit. Manual Control, Job Queue,
  Timing, Message Window, Terminal, and the Pressure Monitoring deck, in three
  columns: *what you touch | what's running | what you watch*. Everything you
  need while a run is going, without switching tabs.
- **Equivalence Sweep** — configure the experiment: the (φ × total pressure)
  grid generator plus the timing overrides that apply to the jobs it queues.
  **Set both ranges to steps = 1 and this is your single-recipe form.**
- **Procedures** — start-of-session and end-of-session sequences as one click
  each, the individual appendices grouped by when you'd use them, and the Relay
  Map (collapsed) for rig wiring.
- **Ignition Energy** — the condition → ignition-energy map: browse and edit
  records, ask what energy a given condition needs, and log measured MIEs; see
  below.
- **Lab Notes** — a persistent freeform notebook; see below.

### Pressure Monitoring deck

Every gauge (Mensor / Baratron / OMEGA / DPT) has a toggle; the selected ones
share the display area and the type scales to how many are showing — one
selected fills the panel at large type, four split into a 2×2. So the same
widget covers "watch the Mensor closely while dosing" and "watch everything".

**Only selected gauges are polled.** That matters on real hardware: each read is
a serial round-trip or a camera frame, and the DPT read touches the same DAQ
channel the ignition capture needs (the DPT tile shows *capturing…* and stops
reading while a shot is armed).

### There is no Recipe Configurator

It was removed. Every experiment now comes from the Equivalence Sweep — a single
condition is just a 1×1 grid — so a second, manual recipe form was a duplicate
entry path that could silently disagree with the sweep. Its two genuinely useful
parts were rehomed, not deleted:

- the **timing overrides** moved to the Sweep tab (`gui/timing_overrides_panel.py`),
- the **Subprocess Library** became the Procedures tab (`gui/procedures_panel.py`).

One consequence worth knowing: **Startup Sequence bleeds one reactant line
(Appendix L) per gas in use, and that valve list now comes from the Equivalence
Sweep.** Configure the sweep first, then queue Startup, and it bleeds exactly the
lines that run will use. The Procedures tab shows which valves it resolved to, so
it's never a silent guess.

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

## Procedures tab

Grouped in the order a session runs, so the two things done most often aren't
buried among the fourteen done rarely:

- **Start of session** — *Queue Full Startup Sequence* (one click), plus the
  checks and bleeds it's made of: O, N, L, M, A, B.
- **End of session** — *Queue Full End Sequence* (default-state check → Clean
  System), a separate *End Sequence + Hand Clean* that also queues Appendix Q,
  plus P, Q, C, R individually. `end_sequence` is a real master phase again
  (`procedures/master_phases/end_sequence.py`) — "end the session" is one action
  an operator takes, not something to reassemble from a list each time.
- **Other subprocesses** (collapsed) — the remaining appendices, and the
  mid-experiment master phases (Filling Chamber, Ignition/Post-Ignition) for
  exercising one stage on its own. Those two need a real recipe, so they borrow
  the **first point of the currently previewed sweep**; press Preview Grid first
  or they'll tell you to.

A typical session: Startup once, then several experiments back-to-back from the
sweep, then End Sequence once — not a full startup before every trial.

Appendices needing parameters (which gas valve, target pressure) have a small
`key=value,key=value` field; the placeholder shows what's expected, and queueing
without them is refused with the hint in the terminal rather than failing mid-run.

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
| `supply` | is a legal `gas_valve` for Appendix G/L and is cycled by Appendix O |
| `fuel` | selectable as a fuel in the Equivalence Sweep (needs a gamma entry) |
| `oxidizer_o2` / `oxidizer_n2` | where the sweep doses O2 / N2 — exactly one component each |

So adding a valve, or re-roling one, updates the sweep's fuel rows, the startup
line-bleeds, and Appendix O automatically. Under V3 the fuel valves default to
**V2 (CH4), V3 (R3), V7 (R1), V8 (R2)** — V1 is CO2-only now and is not a fuel.

## Timing overrides

The Sweep tab's collapsible **"Timing Configuration"** section
(`gui/timing_overrides_panel.py`) has one labeled text box per value in
`config/timings.yaml` (~50 of them), grouped under headers like "Appendix A: Air
Flush Chamber" — no need to know the underlying YAML key names. Every box is
pre-filled with its current default; editing one overrides that value for the
jobs you queue next, and `timings.yaml` itself is untouched. Labels and group
headers are generated from `procedures/appendix_map.py` and the key names
themselves (`gui/timing_labels.py`), so added or renamed timing keys get labeled
fields for free.

There is exactly **one instance** of this panel. The Procedures tab reads the
same one, so a Startup/End job honours the same overrides as the sweep's jobs —
two independent copies would silently disagree about what "the current
overrides" are. (`core.context.merge_timings` does the merge; the engine
restores the base timings once the job finishes.)

### Permanently changing a default

Those fields are temporary. To change a default so every future run starts from
it, use the two buttons at the top of the same collapsible section:

- **"Edit Default Timings..."** — pops out a form with the same labeled fields,
  grouped by appendix. Save writes straight to `config/timings.yaml`
  (`core/timings_file.py` patches only the changed lines, so every comment and
  the rest of the file's formatting is left completely untouched) and takes
  effect immediately for the rest of the running session — no restart needed.
  The temporary fields resync automatically afterward, so stale override text
  can't silently undo the permanent change the next time you queue.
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
experiment job; nothing is queued until you press it.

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

### Fuel blends

Composition is a **third continuous axis**, alongside φ and pressure. A blend is
stored as a canonical key (`METHANE:0.600+PROPANE:0.400`) but **matched by
component set, not by string**:

- a record is eligible if its components are a **subset** of the query's, so
  pure-METHANE and pure-PROPANE data both inform a METHANE/PROPANE blend;
- neighbouring ratios are neighbours — 0.601/0.399 interpolates against a
  0.600/0.400 record instead of being a different fuel;
- a fuel the query doesn't contain never contributes (ETHANE data says nothing
  about a methane/propane blend).

`composition_scale` in the table meta (default 0.25) is the composition distance
treated as comparable to one φ unit; pure-vs-pure distance is √2. A blend further
than `composition_scale` from every record is reported as **extrapolated** even
when φ and pressure are bracketed, because composition extrapolation is the
shakiest of the three axes.

> This was previously an exact-match string key: any blend ratio you hadn't
> measured to three decimals fell silently through to the table default.

### No data means no queue

When a grid point has no matching records, the lookup returns the table
**default** — a placeholder, not a measurement. The sweep now flags those points
in red in the preview and **blocks Queue until you explicitly acknowledge them**,
because that placeholder would otherwise become a real charge voltage on a real
capacitor bank.

### The safety factor: measured vs. target

The lab's rule is *"whatever energy ignited the mixture, times two"*. That
factor (`meta.safety_factor`, default **2.0**) is applied **at lookup, never at
record time**:

- every `energy_mj` in the file is the **raw measured ignition energy**;
- the lookup returns `measured × factor` as the **target** to actually deliver;
- changing the factor re-reads one config value instead of re-measuring 1000
  conditions, and the stored number stays the scientific datum.

The query shows both (`0.6 mJ target (0.3 mJ measured × 2)`) so the factor is
never invisible. `default_energy_mj` is already a target and is **not**
multiplied.

### The Ignition Energy tab

Laid out for ~1000 conditions, which is a different problem from the handful it
started with. Three zones, top to bottom:

1. **Query** — "what energy should I use?", always visible because it's the read
   path you use every time you plan a sweep. Shows measured → target,
   provenance, and the capacitor + voltage setpoint. If nothing matches it says
   **TABLE DEFAULT — not a measurement** in red rather than quietly answering.
2. **Coverage map** — a φ-vs-pressure scatter of one (fuel, oxidizer) *surface*,
   selected from a dropdown. Colour is the measured energy (5-step ramp, doubling
   as the legend), circles are measured and squares are seeded, and a hollow
   marker shows where the query is pointing — so "am I inside my data?" is
   answerable at a glance. Clicking a point selects it in the list below.
   *At a thousand records the useful question is where the holes are, which is
   spatial; a list can say a point exists but only a map shows a region doesn't.*
3. **Records** — a **filtered** view (current surface / all, and measured /
   seeded), never the whole table by default. `View Shots…` opens a record's
   firing log; `Edit Note…` annotates one; `Delete Selected` warns before losing
   measured data.

**The grid is read-only.** Records are measurements: you append, you delete ones
you don't trust, you annotate. Inline cell editing over a thousand rows meant a
stray keystroke could silently change a value you'd never scroll past again, and
rebuilding an editable 1000-row grid on every change stalled the UI whenever a
measurement was recorded. Notes change through an explicit action; everything
else is immutable once recorded.

**Concurrent-write safety:** every mutation goes through a revision check, so an
edit built against a stale snapshot is refused rather than silently discarding a
measurement recorded in the meantime.

**Raw data:** `View Raw Data` opens `ignition_energy.json` (the source of truth
— it nests the shot logs). `Export CSV…` flattens one row per condition with
both measured and target energy; `Export Shots CSV…` gives one row per firing.

Measured at 1005 records: panel build 0.06 s, surface switch 0.03 s, full
all-records view 0.14 s.

### Two ways in

- **Record Measurement…** — manual entry (`gui/record_measurement_dialog.py`).
  Conditions, the measured ignition energy, and an optional **shot log** (each
  firing's energy and whether it ignited). "Use lowest ignited as the
  measurement" derives the number from the log, and recording a value below
  every ignited shot asks for confirmation. This is a dedicated dialog rather
  than fields borrowed from the query box, because "what should I use?" and
  "here's what I measured" are different tasks.
- **Run MIE Test…** — the automated bracketing subprocess. **Not implemented
  yet**; the button says so. It will write through the same
  `record_measurement(..., shots=[...])` call, so nothing else changes when it
  lands.

### Shot logs

One record per **condition**, with the individual firings nested under it. The
derived MIE is one number squeezed out of several shots — keeping the shots means
a changed derivation rule can be recomputed instead of re-tested. Storage is
cheap; a firing on the rig is not. Records written before shot logs existed
simply have none, and load unchanged.

### Capacitor bank

What the setpoint solver picks from. Still seeded with **placeholders** — until
these are your real bank, every recommended voltage is fiction. Edit them via
`View Raw Data`.

### MIE test integration (the test itself is future work)

The write path is wired end to end and tested. When the minimum-ignition test
exists, for each condition it characterises it calls:

```python
ctx.ignition_table.record_measurement(
    {"fuel": canonical_fuel_key({...}), "phi": ..., "total_pressure_torr": ...,
     "x_o2_ox": ..., "x_h2o_ox": ...},
    energy_mj=<measured ignition energy, RAW — no safety factor>,
    shots=[Shot(energy_mj=..., ignited=True/False), ...],
    note="how it was measured")
```

Everything that call needs already exists:

- **The table is on the `RunContext`**, so procedure code can reach it — same as
  `ctx.ignition` and `ctx.dpt_recorder`.
- **One shared instance** across the sweep (read), the Ignition Energy tab
  (display/edit) and the engine (write), so a measurement is visible to the next
  sweep and to the GUI with no reload.
- **Listeners** fire on every mutation; the panel marshals them onto the GUI
  thread, so a record written from the engine thread mid-run appears live.
- **Thread-safe and atomic** — mutations take a lock and `save()` writes to a
  temp file then `os.replace`s it, so a crash or a concurrent read can never see
  a half-written table. `check_ignition.py` covers concurrent appends.

**The DPT is the natural go/no-go detector for that test** — a pressure rise
clearing the baseline noise is exactly "did it light?", and the ignition phase
already computes peak-versus-3×-noise per shot.

The interpolation is isolated in `core/ignition.py::_interpolate` (currently
inverse-distance weighting) and can be swapped without touching callers.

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

- **Live readout** (the DPT tile in Control Center's monitoring deck) subtracts
  an offset captured by its **Zero** button, and shows "not zeroed —
  drift-relative" until you press it. A stale zero slowly wanders.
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
