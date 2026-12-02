# 2L Chamber — Automated Control

Automated procedure engine + GUI for the 2-liter combustion chamber. Runs the
subprocesses defined in `ProcedureV3.docx` (July 27, 2026) against the real
relay/valve hardware and static pressure gauges.

This README has two parts: **Setup** gets the program running on a new
machine. **How it works** is the technical reference —
architecture, GUI, and the reasoning behind the design.

# Setup

Requires Python 3.10+ (get it from [python.org/downloads](https://www.python.org/downloads/) — on
Windows, tick "Add python.exe to PATH" during install). This program's folder
(`2LAutomatedProgram`) needs to stay side by side with `2LManualProgram` in
the `NISTSummer` repo — it reaches into that folder for a couple of things.

1. Open a terminal in the `2LAutomatedProgram` folder (right-click it in File
   Explorer → "Open in Terminal").
2. Install all packages in one line:

   ```
   pip install PySide6 pyyaml matplotlib pyserial opencv-python numpy nidaqmx
   ```

  or (if on Windows)

  ```
   py -m pip install PySide6 pyyaml matplotlib pyserial opencv-python numpy nidaqmx
   ```

   (`nidaqmx` also needs the NI-DAQmx driver installed separately for real
   hardware — the pip package is just the Python binding. Everything else
   after `matplotlib` is only used on real hardware and is skipped entirely
   in `--simulate` mode.)
3. Run it:

   ```
   python main.py
   ```

   **Live hardware is the default.** Use the **Virtual mode** checkbox in the
   top toolbar to switch all tabs to hardware-free testing. The toolbar and
   window title always identify the current mode. Switching requires confirmation
   and is disabled while operations are active or jobs remain queued. The GUI
   reloads on a switch, discarding unsaved forms; leaving live mode uses the
   existing relay shutdown (commanding relay-backed actuators to default, not
   verifying a physical safe state). Virtual settings/states are never replayed
   onto live hardware.

   Virtual configuration edits use a temporary copy and are discarded when
   leaving virtual mode. Virtual test artifacts and DPT captures go into
   `virtual/` subfolders, separate from real measurements. Virtual readings are
   synthetic; pressure-dependent procedure waits retain the existing simulation
   bypass, so this is not a full physical model of the chamber.

   `python main.py --simulate` still works as an optional shortcut to start in
   virtual mode. Only one live program (this one or `2LManualProgram`'s
   `control_gui.py`) can hold the hardware at a time. Switching to live acquires
   that lock; if it fails, the GUI returns to virtual mode with an error.

For everything else — what each tab does, how the procedure and its config
files fit together, and the reasoning behind it all — see **How it works**
below.

# How it works

This section is the technical reference for the system's architecture and
design. For an even deeper, file-by-file implementation reference (intended
for engineers or AI agents picking up the code), see the companion docs under
[`docs/handoff/`](../docs/handoff/).

## Dependencies

The three packages from Setup — `PySide6`, `pyyaml`, `matplotlib` — cover
everything `--simulate` mode touches. The four hardware-driver packages —
`pyserial`, `opencv-python`, `numpy`, `nidaqmx` — are needed only for real
hardware:

- `pyserial` — Baratron / Mensor gauges
- `opencv-python` + `numpy` — Omega camera OCR gauge
- `nidaqmx` — DPT on the NI cDAQ (also needs NI-DAQmx itself installed
  separately — the pip package is only the Python binding)

`pyserial`/`opencv-python`/`numpy` are never imported by name anywhere in this
codebase — `hardware/sensors.py` reaches sideways into
`2LManualProgram/Pressure Sensors/baritronMensorClasses.py` for the real gauge
drivers, lazily, only when `SensorHub` builds a real (non-simulated) gauge.
`nidaqmx` is likewise lazy-imported in `hardware/dpt.py` /
`hardware/hvps_ignition_stub.py`, wrapped in `try/except ImportError`, so
neither group is touched by `--simulate` even though both are listed as
dependencies.

The **dynamic pressure transducer (DPT) has a real hardware implementation**
— see the DPT section below. Despite its filename,
`hardware/hvps_ignition_stub.py` also implements real NI-DAQ output paths for
the **charging-voltage setpoint and ignition trigger**, alongside the HVPS
on/off relay. **Voltage and current readback remain unimplemented** and
raise `NotImplementedError`, which the ignition phase catches and reports.
Implemented output paths do not establish that the channel assignments,
wiring, or physical ignition behavior have been verified on the rig.

## What changed in ProcedureV3

- **Three parallel gas-flow branches.** `HFGV` (high, relay 18), `MFGV`
  (medium, formerly `GCV`, still relay 17), and `LFGV` (low) are solenoids.
  Appendix G meters through the branch selected in the Equivalence Sweep
  (MFGV by default), and bulk-flow steps still use HFGV.
  Appendix H evacuates all mapped branches with GIV closed, and Appendix O
  checks each mapped branch. **Before using LFGV on the bench, assign its
  verified relay in Procedures → Relay Map.** LFGV is unassigned by default;
  Virtual mode assigns a spare relay in its temporary settings only.
  Appendix F liquid dosing continues to use `LCV`.
- **`LCV` took relay 3**, which was `V3`'s in V2 — see the Relay Map note
  below.
- **R1/R2 got their own valves** (`V7`, `V8`), so `V1` is CO2-only and `V2` is
  CH4-only. The manual `MV1`/`MV2` swap valves are gone, and with them
  **Appendix J (Additional Fuel Reactants)** — there is nothing left to swap.
  Letters K–R are unchanged; V3 leaves the J gap rather than relettering.
- **Appendix C no longer skips the default-state check.** V2 carried an
  explicit "DO NOT HALT PROGRAM IF DEFAULT STATE CHECK FAILS" on the
  post-ignition purge; V3 dropped it, so C halts like any other appendix.
  Appendix O remains the only exemption.
- **Appendix F's re-dose retry loop is gone** (PID on LCV replaces it), so
  `deviation_threshold_torr` / `max_repeat_attempts` left `timings.yaml`.
- `V3`/`V7`/`V8` are listed as relay **"N/A"** — not wired yet. They're
  seeded onto relays 19–21 so the procedure runs end to end; move them in the
  Relay Map tab once the real wiring exists.

`2LManualProgram/GUI/control_gui.py`'s `RELAY_LABELS` has **not** been
updated — it still shows relay 3 as "V3 (R3)" and has no entries for 17–21.
That tree is Michael's; `tests_manual.smoke_check_components_yaml` reports
the mismatch as warnings so it stays visible until reconciled.

## GUI layout

Seven tabs (`gui/main_window.py`), following the shape of a session:

- **Control Center** — the live-experiment cockpit, in three fixed-width
  columns. **Left:** the Job Queue (with the compact timing readout at its
  foot) above the Pressure Monitoring deck — *what's running and what the
  chamber is doing*. **Centre:** the Manual Control Panel drawn as the rig's
  actual P&ID (`gui/schematic_control_panel.py`) — every relay-backed valve
  and pump is a clickable, state-colored button sitting where it lives in
  the plumbing, live gas-flow routes are highlighted with direction-of-flow
  pulses, and the ignition strip (HVPS / IGT_IGB) is pinned to its top-left
  corner. **Right:** the Message Window (errors and operator prompts) above
  the Terminal (the scrolling log, plus typed commands). Everything you need
  while a run is going, without switching tabs; the column proportions are
  locked so nothing reflows under a reaching hand.
- **Equivalence Sweep** — configure the experiment: fuel/oxidizer/water
  composition, the (φ × total pressure) grid generator, and the timing
  overrides that apply to the jobs it queues. **Set both ranges to
  steps = 1 and this is your single-recipe form.** Preview Grid shows every
  point's partial pressures and looked-up ignition energy; Queue turns the
  rows into jobs.
- **Procedures** — start-of-session and end-of-session sequences as one
  click each, the individual appendices grouped by when you'd use them, and
  the Relay Map (collapsed) for rig wiring.
- **Fill Testing** — compare controllers and HFGV/MFGV/LFGV gas-flow
  branches against a live SPT trace. Includes a second Manual Control Panel,
  the standalone Gas Flow Manual Control (duty jog / pulse-characterization
  sweep, `gui/gas_flow_manual_control_panel.py`), test configuration, and
  chart. Also where you save a controller tuned on MFGV as the **active fill
  scheme** used by Appendix F/G. The automated dosing branch is selected
  separately in the Equivalence Sweep. See below.
- **Manual Ignition** — the ignition group of the Manual Control Panel
  (HVPS, DPT, IGT_IGB) plus charge-voltage control
  (`gui/ignition_voltage_panel.py`): set a target voltage, flick HVPS, flick
  IGT_IGB to fire. Energizing IGT_IGB arms the DPT capture with the same
  15 ms head start as an automated shot.
- **Ignition Energy** — the condition → ignition-energy map: browse and edit
  records, ask what energy a given condition needs, and log measured MIEs;
  see below.
- **Mixing Volume** — measure how big the mixing line's dead volume is
  relative to the chamber, and store the overfill factor that follows from
  it; see below.

### The user workflow, tab by tab

The tab order is the session order — configure on the Sweep tab, queue from
the Sweep and Procedures tabs, watch everything from Control Center:

1. **Configure the experiment first** (Equivalence Sweep). Pick fuels and
   fractions, set the φ and pressure ranges, adjust any timing overrides,
   and press **Preview Grid**. Configuring the sweep first matters even
   before anything is queued: the Startup Sequence's line-bleed list is
   derived from the sweep's active gas valves.
2. **Queue the Startup Sequence** (Procedures tab) — one click. Switch to
   Control Center to watch it run.
3. **Queue the experiments** (back on Equivalence Sweep) — **Queue** turns
   each previewed grid point into one job containing the configured trial
   blocks (see the known limitation below). Jobs run in order as the hardware
   frees up.
4. **Watch and intervene from Control Center.** The Job Queue shows each
   job's steps and ETAs; the Pressure deck shows whichever gauges you've
   toggled on; the Message Window raises errors and the prompts that need
   an operator answer; the P&ID shows every valve's live state and where
   gas is flowing. Manual controls lock automatically while automation
   holds the hardware and unlock when it finishes or is aborted.
5. **Queue the End Sequence** (Procedures tab) when the day is done.

**Known multi-trial sequencing bug:** `procedures/jobs.py::build_experiment_job`
adds the chamber-filling sequence only once, before the trial loop. It then
repeats ignition and post-ignition purge/vent/flush without refilling before
subsequent trials. For example, six grid points with three trials create
six jobs containing eighteen ignition blocks, not eighteen separately filled
experiments. Use **one trial per grid point** until the sequencing is fixed;
multiple trials must not be treated as independent filled experiments.
This is a known implementation error, not intended experimental behavior.

The remaining tabs are used *between* experiments rather than during them:
Fill Testing to tune how doses are delivered, Ignition Energy to plan and
record MIE data, Mixing Volume to characterise the rig, Manual Ignition to
exercise the ignition circuit by hand. Queued fill, pulse-characterization,
and mixing-volume tests share the procedure engine and hardware lock;
manual actuation controls are interlocked while automation is running.

### Pressure Monitoring deck

Every gauge (Mensor / Baratron / OMEGA / DPT) has a toggle; the selected ones
share the display area and the type scales to how many are showing — one
selected fills the panel at large type, four split into a 2×2. So the same
widget covers "watch the Mensor closely while dosing" and "watch everything".

**Only selected gauges are polled.** That matters on real hardware: each read
is a serial round-trip or a camera frame, and the DPT read touches the same
DAQ channel a capture needs (the DPT tile shows *capturing…* and stops
reading while a shot is armed — whether that's the ignition phase or a
manual **Trigger**, see below).

**The DPT tile reads differently from the SPT gauges on purpose.** Mensor /
Baratron / OMEGA show absolute chamber pressure; the DPT shows pressure
*change* relative to its zero point, with a signed value (`+`/`-`), a
`Δ Torr` unit, a permanent "relative to zero point" subtitle, and a
"zeroed" / "not zeroed — drift-relative" status so it's never mistaken for an
absolute reading. Its **Zero** button sets that 0-point; **Trigger** (next to
it) fires an on-demand capture -- see the DPT section below.

### There is no Recipe Configurator

It was removed. Every experiment now comes from the Equivalence Sweep — a
single condition is just a 1×1 grid — so a second, manual recipe form was a
duplicate entry path that could silently disagree with the sweep. Its two
genuinely useful parts were rehomed, not deleted:

- the **timing overrides** moved to the Sweep tab
  (`gui/timing_overrides_panel.py`),
- the **Subprocess Library** became the Procedures tab
  (`gui/procedures_panel.py`).

One consequence worth knowing: **Startup Sequence bleeds one reactant line
(Appendix L) per gas in use, and that valve list now comes from the
Equivalence Sweep.** Configure the sweep first, then queue Startup, and it
bleeds exactly the lines that run will use. The Procedures tab shows which
valves it resolved to, so it's never a silent guess.

## Headless / scripted runs

Beyond the GUI, the engine can also be driven with no window at all — useful
for scripting or CI-style checks:

```
python run_headless.py --simulate                          # demo experiment
python run_headless.py --appendix vacuum_test --simulate
python run_headless.py --phase startup_sequence --simulate
python run_headless.py --simulate --gas V6=20 --gas V5=100 --liquid 5 --trials 1
```

Without `--simulate` it drives real hardware and takes the same shared
hardware lock as `main.py` (see Setup, above); prompts auto-acknowledge in
headless mode so a run completes
unattended, so use the GUI instead whenever a run needs a human watching.

## Procedures tab

Grouped in the order a session runs, so the two things done most often
aren't buried among the fourteen done rarely:

- **Start of session** — *Queue Full Startup Sequence* (one click), plus the
  checks and bleeds it's made of: O, N, L, M, A, B.
- **End of session** — *Queue Full End Sequence* (default-state check →
  Clean System), a separate *End Sequence + Hand Clean* that also queues
  Appendix Q, plus P, Q, C, R individually. `end_sequence` is a real master
  phase again (`procedures/master_phases/end_sequence.py`) — "end the
  session" is one action an operator takes, not something to reassemble from
  a list each time.
- **Other subprocesses** (collapsed) — the remaining appendices, and the
  mid-experiment master phases (Filling Chamber, Ignition/Post-Ignition) for
  exercising one stage on its own. Those two need a real recipe, so they
  borrow the **first point of the currently previewed sweep**; press Preview
  Grid first or they'll tell you to.

A typical session: Startup once, then several experiments back-to-back from
the sweep, then End Sequence once — not a full startup before every trial.

Appendices needing parameters (which gas valve, target pressure) have a
small `key=value,key=value` field; the placeholder shows what's expected,
and queueing without them is refused with the hint in the terminal rather
than failing mid-run.

## Relay Map (rewiring without editing code)

`config/components.yaml` mirrors ProcedureV3's Table 1 and is the
**default**. The **Relay Map** tab writes a thin override file,
`config/relay_map.yaml`, that is layered on top of it at load time
(`core/relay_map.py`) — so the bench can be rewired, or a spare valve
pressed into service, without touching the procedure mirror or any Python.

Each row shows the **procedure's** relay next to the one **in use**, so
drift is visible at a glance; overridden rows are highlighted, and a
duplicate relay turns red and blocks Save. **Save & Apply** persists *and*
applies to the live registry — no restart. **Reset to Procedure Defaults**
deletes the override file outright, so a future procedure revision that
moves a valve takes effect instead of being masked by a stale override.
Only rows that actually differ are written, for the same reason. The tab
locks while automation is running.

Roles are edited here too, and they are what replaced the old hardcoded
valve lists:

| role | what it controls |
|---|---|
| `supply` | is a legal `gas_valve` for Appendix G/L and is cycled by Appendix O |
| `fuel` | selectable as a fuel in the Equivalence Sweep (needs a gamma entry) |
| `oxidizer_o2` / `oxidizer_n2` | where the sweep doses O2 / N2 — exactly one component each |

So adding a valve, or re-roling one, updates the sweep's fuel rows, the
startup line-bleeds, and Appendix O automatically. Under V3 the fuel valves
default to **V2 (CH4), V3 (R3), V7 (R1), V8 (R2)** — V1 is CO2-only now and
is not a fuel.

## Timing overrides

The Sweep tab's collapsible **"Timing Configuration"** section
(`gui/timing_overrides_panel.py`) has one labeled text box per value in
`config/timings.yaml` (~50 of them), grouped under headers like "Appendix A:
Air Flush Chamber" — no need to know the underlying YAML key names. Every
box is pre-filled with its current default; editing one overrides that
value for the jobs you queue next, and `timings.yaml` itself is untouched.
Labels and group headers are generated from `procedures/appendix_map.py`
and the key names themselves (`gui/timing_labels.py`), so added or renamed
timing keys get labeled fields for free.

There is exactly **one instance** of this panel. The Procedures tab reads
the same one, so a Startup/End job honours the same overrides as the
sweep's jobs — two independent copies would silently disagree about what
"the current overrides" are. (`core.context.merge_timings` does the merge;
the engine restores the base timings once the job finishes.)

### Permanently changing a default

Those fields are temporary. To change a default so every future run starts
from it, use the two buttons at the top of the same collapsible section:

- **"Edit Default Timings..."** — pops out a form with the same labeled
  fields, grouped by appendix. Save writes straight to
  `config/timings.yaml` (`core/timings_file.py` patches only the changed
  lines, so every comment and the rest of the file's formatting is left
  completely untouched) and takes effect immediately for the rest of the
  running session — no restart needed. The temporary fields resync
  automatically afterward, so stale override text can't silently undo the
  permanent change the next time you queue.
- **"Open timings.yaml"** — a shortcut to open the raw file in your default
  editor, for anyone who'd rather hand-edit the YAML directly.

## Equivalence-ratio / pressure sweeps

The **Equivalence Sweep** tab generates a 2D grid of test conditions and
queues one experiment per point. You configure:

- **Fuel** — for each valve carrying the `fuel` role (V2/V3/V7/V8 by
  default; see Relay Map above) pick which fuel it's supplying from the
  gamma table and its mole fraction `X[j]`; the active fractions must sum to
  **1.00**. A single fuel is just one valve at X=1; a blend spreads across
  valves (e.g. V2 METHANE 0.6 / V7 PROPANE 0.4).
- **Oxidizer** — the O2 and N2 mole fractions (sum to 1.00); the O2 fraction
  is `XO2ox` (0.21 for air). Entering one auto-fills the other.
- **Water** — its mole fraction of the wet-oxidizer stream (O2 + N2 + H2O),
  `XH2Oox`; added as liquid via LIPV.
- **Equivalence-ratio** and **total-pressure** ranges (from / to / steps;
  set steps = 1 for a single value).
- **Gas flow valve** — HFGV, MFGV (default), or LFGV, under Per-experiment
  settings. This selects the metering branch for every gas addition in the
  sweep, not the gas supply valve. It is captured in the queued recipe and
  shown in the job/step names. Changing it requires a fresh Preview Grid.
  Unmapped or non-solenoid branches cannot be queued; the branch is checked
  again before dosing. Liquid dosing and bulk-flow purge/evacuation routes
  are unchanged. All branches use the existing active fill scheme, so tune
  its controller settings for the chosen branch before live use.
- Trials per point. (Ignition energy is **not** entered here — it's looked
  up per point; see below.)

**Preview Grid** computes, for every (φ, P) point, the per-valve partial
pressures from the lab's stoichiometry model — with `gammaXsum = Σ X[j]·γ[j]`:
fuel *j* ∝ `X[j]·φ`, O2 ∝ `gammaXsum`, N2 ∝ `(1/XO2ox − 1)·gammaXsum`, H2O ∝
`gammaXsum·(1/XO2ox)·XH2Oox/(1 − XH2Oox)`, normalized to the total pressure —
and shows them in a table, along with the looked-up ignition energy and its
capacitor/voltage setpoint (see below). Fuels dose on their valves, O2 and
N2 on whichever valves hold the `oxidizer_o2` / `oxidizer_n2` roles (V5 / V6
by default), water → liquid (LIPV). **Queue** turns each row into an
ordinary experiment job; nothing is queued until you press it.

In **Virtual mode**, the same tab shows a **Virtual walkthrough** panel. The
speed (default **10×**, range **1×–100×**) and timing overrides are captured
when you press **Queue**. At **1×** the waits run for their full configured
duration; at **10×**, a 60-second wait takes 6 seconds. Motor-valve travel,
the first stabilization interval and leak-check window, and the configured
ignition waits are included. Pressure thresholds, closed-loop dosing, and
pressure capture are skipped: the walkthrough does not simulate pressure or
produce measurements. The panel shows the current step, any pause, and the
outcome even after the job leaves the queue. Use **Open Control Center** to
see the terminal, respond to a pause, or abort.

**γ (the stoichiometric O2 demand per mole of fuel) lives in
`config/fuels_gamma.csv`** — one row per fuel (name, chemical name, numH,
numF, gamma, MW), seeded from `gamma_refrigerants.xlsx`. Edit it right in
the GUI: **"Edit Gamma Table…"** opens a grid where you can change any
value, "Add Fuel" appends a row, and "Delete Selected" removes rows; Save
validates (unique names, numeric fields, gamma required) and writes the CSV,
and the dropdowns reload immediately. "Reload gamma table" re-reads the file
if you edit it externally instead. The math lives in `core/combustion.py`
and is checked (`tests_manual/check_combustion.py`) against the raw formula
and the textbook methane–air value (φ=1 → 9.5 % fuel).

## Ignition energy lookup

Each condition — (fuel, φ, total pressure, O2 fraction, water fraction) —
has a desired ignition energy, delivered by a capacitor discharge: coarse
control by **swapping the capacitor**, fine control by the **charge
voltage** (≤ 15 kV), with `E[mJ] = 500 · C[µF] · V[kV]²`.

The Equivalence Sweep looks up the target energy for each grid point from
**`config/ignition_energy.json`** (via `core/ignition.py`) — **interpolating
and extrapolating** from the recorded points and **always rounding up** so
the delivered energy is ≥ the target (never under-energize). It then picks
a capacitor + voltage setpoint (`recommend_setpoint`) and shows the energy,
its **source/provenance**, and the setpoint in the preview; the recipe
carries them, and the Ignition phase reports them (and, once the circuit is
live, will charge the HVPS to that voltage —
`hardware/hvps_ignition_stub.py::set_charge_voltage`).

Each record is tagged **`original`** (a seeded value) or **`empirical`** (a
measured one, with a timestamp), so what came from tests vs. seeds is
always recoverable. **The seeded records and capacitor list in that file
are PLACEHOLDERS** — set the capacitor inventory to your real bank and
replace the records with measured data.

### How a fuel's energy is resolved

Not every fuel is characterised the same way, and **the resolution path
matters more than the number** when judging how far to trust it. The model
(`core/mie_model.py`) has three paths:

| Path | Characterisation | Energy |
|---|---|---|
| **reference** | full factorial sweep over φ × P × XO₂ × XH₂O | straight off the measured 4-D space |
| **derived** | 1 anchor (standard conditions) or 16 (box corners) | reference space × a ratio field fitted to the anchors |
| **blend** | none | mole-fraction mix of its components |

Two fuels — one hydrocarbon, one fluorinated — are the **references**.
Everything else derives from whichever matches: fluorinated if `numF > 0`
in the gamma table, hydrocarbon otherwise (`reference_overrides` in the
JSON forces it).

**1 anchor** gives a single ratio `k = M_new(x_std)/R(x_std)`, so the new
fuel inherits the reference's whole shape, rescaled. **16 anchors** give a
ratio at each corner, interpolated across the box — the ratio *varies*,
which is the non-linearity the extra 15 tests buy. These are one code path:
16 equal anchors reproduce the 1-anchor result exactly, so adding anchors
is a refinement, not a different model.

Ratios interpolate **geometrically** (linear in log k). MIE ratios are
multiplicative and span orders of magnitude — averaging k=2 and k=8 gives
4, not 5, and k can never go negative. The energy surface itself
interpolates linearly, since it's a directly measured quantity.

Inside a fully-populated grid cell this is proper **quadrilinear**
interpolation (exact at nodes); while the grid is still filling in it falls
back to inverse-distance weighting and says which it used. Queries beyond
the grid **clamp to the edge and report `EXTRAPOLATED`** rather than
projecting a measured surface into territory it says nothing about.

**Blends** need no testing: each component resolves on its own, then
`Σ Xⱼ·MIEⱼ`. That's a deliberate approximation — real blend ignition isn't
linear in composition — accepted because the transform factor covers the
error. A blend is always a transformed value, so it always carries that
factor.

### Two safety factors, stacked

MIE has little effect on the experiment (which runs up to ~1000× it), which
is what makes factors this loose acceptable.

| Factor | Range | Applies to |
|---|---|---|
| `safety_factor_reference` | 1.2–5 | **everything** |
| `safety_factor_transform` | 10–100 | derived fuels **and** blends, *on top* |

So at the defaults a reference fuel gets ×2 and a derived fuel ×2×20 =
**×40**. Both apply **at lookup** — every stored `energy_mj` is a raw
measurement, so changing a factor never means re-testing. Values outside
their intended ranges are flagged in the coverage line rather than silently
accepted. `default_energy_mj` is already a target and is never multiplied.

### Test planning

`grid_axes` in the JSON defines the factorial levels a reference is swept
over (3×3×2×2 = 36 conditions as seeded), and its first/last levels define
the 16-corner anchor box. The **Test Plan…** button reports what a fuel
still needs — the full sweep for a reference, or 1-vs-16 anchor progress
for a derived fuel — so "what's left to run" is a checklist rather than a
memory exercise.

### No data means no queue

When a grid point has no matching records, the lookup returns the table
**default** — a placeholder, not a measurement. The sweep now flags those
points in red in the preview and **blocks Queue until you explicitly
acknowledge them**, because that placeholder would otherwise become a real
charge voltage on a real capacitor bank.

### The Ignition Energy tab

Laid out for ~1000 conditions, which is a different problem from the
handful it started with. Three zones, top to bottom:

1. **Query** — "what energy should I use?", always visible because it's the
   read path you use every time you plan a sweep. Shows the **whole
   chain** — the estimate, each factor by name, and the resolution path
   (`derived from R32 via 1-anchor rescale (k=2, measured)`) — because a
   derived value carries a ×40-ish multiplier and it should never be
   possible to read the target without seeing why it's that large. If
   nothing matches it says **TABLE DEFAULT — not a measurement** in red
   rather than quietly answering.
2. **Surface view** — one gas at a time, faceted over XO₂/XH₂O; see below.
3. **Records** — a **filtered** view (current surface / all, and measured /
   seeded), never the whole table by default. `View Shots…` opens a
   record's firing log; `Edit Note…` annotates one; `Delete Selected` warns
   before losing measured data.

**The grid is read-only.** Records are measurements: you append, you delete
ones you don't trust, you annotate. Inline cell editing over a thousand
rows meant a stray keystroke could silently change a value you'd never
scroll past again, and rebuilding an editable 1000-row grid on every change
stalled the UI whenever a measurement was recorded. Notes change through an
explicit action; everything else is immutable once recorded.

**Concurrent-write safety:** every mutation goes through a revision check,
so an edit built against a stale snapshot is refused rather than silently
discarding a measurement recorded in the meantime.

**Raw data:** `View Raw Data` opens `ignition_energy.json` (the source of
truth — it nests the shot logs). `Export CSV…` flattens one row per
condition with both measured and target energy; `Export Shots CSV…` gives
one row per firing.

Measured at 1005 records: panel build 0.06 s, surface switch 0.03 s, full
all-records view 0.14 s.

### Visualizing the data (`gui/mie_surface_view.py`)

Each gas is a 5-D dataset: four condition axes plus the energy. The primary
view is **small multiples**, not a 3-D scatter, because the data is a
factorial *lattice*:

- φ (x) and pressure (y) get real **position** — the precise channel
- XO₂ and XH₂O get **one panel per level** — exact, not approximated by
  marker size
- the energy gets **colour**, on a **log scale**

```
        XH2O = 0.00      XH2O = 0.05
XO2 .21 ┌──────────┐    ┌──────────┐
        │ ● ● ●    │    │ ● ● ●    │   ● measured   ■ seeded
        │ ● ● ●    │    │ ● ●      │   smooth field = model
XO2 .50 ├──────────┤    ├──────────┤
        │ ● ● ●    │    │          │   ← empty region = untested
        └──────────┘    └──────────┘   [log colour bar]
```

Rotatable 3-D was considered and rejected as the *primary* view: points
occlude each other (no rotation shows all of them), projected depth is
unreliable to judge, and it takes interaction before it can be read at all.
It's kept as a **secondary mode** — one object showing the whole space,
good for a gestalt or a slide, and the right answer if XO₂/XH₂O ever get
swept densely enough that faceting runs out of room. There, XH₂O falls back
to marker size, which is exactly the weak channel faceting avoids.

Other properties worth knowing:

- **Log colour is not cosmetic.** MIE spans orders of magnitude (a
  hydrocarbon near 0.3 mJ against a fluorinated fuel near 30 mJ, then
  derived fuels multiplying again). Linear would collapse everything below
  the maximum into one colour.
- **Colour shows structure and gaps, not values** — it resolves 5–8 levels
  by eye. Click a marker for the number; it selects that record in the
  list.
- **Model background + real markers.** Every panel draws the fitted field
  behind the actual records, so "measured" versus "inferred" separates
  without a legend. Untick *Model background* for real data only.
- **One shared colour scale** across every panel *and* both gases in
  compare mode — that's what makes values comparable across panels rather
  than four pretty pictures.
- **Side-by-side with reference** (derived gases) draws the gas next to the
  reference it scales from. Since the ratio field interpolates the anchors
  exactly, fit-vs-data agreement is guaranteed and uninformative; what's
  worth seeing is the inherited shape and the scaling, which the comparison
  shows directly.
- **Apply safety factors** toggles between the raw estimate and the energy
  that would actually be delivered.
- The matplotlib toolbar gives pan/zoom and **save-to-PNG** for reports.

### Two colour modes: "how much?" and "what's left?"

The **Colour** dropdown recolours the same panels to answer a different
question.

**Ignition energy** (default) — viridis on a log scale, as described above.

**Test coverage (green/red)** — green where a measurement exists, red where
the test plan says one should and doesn't. The background shades green→red
by distance to the nearest record *in that slice* (a measurement at a
different XO₂ says nothing about whether this one has been run), and the
planned conditions are drawn on top: **green rings = done, red crosses =
still to run**. The caption gives the count.

Which plan it checks against depends on the gas:

| Gas | Target |
|---|---|
| reference | the full factorial sweep (36 conditions as configured) |
| derived | the **16-anchor** set |

Derived gases are measured against 16 anchors rather than 1 because the
1-anchor plan is satisfied the moment the gas has any record at all — it
would always read "done" and answer nothing. So a gas characterized with a
single anchor shows 15 outstanding crosses, which is exactly the work the
better transform would cost.

This mode also works in 3-D, with one caveat stated in its caption:
occlusion hurts more here, since a red node hidden behind a green one reads
as done. Use the facets for anything you intend to act on.

**Navigation.** The **mouse wheel zooms**. In the facet view it zooms about
the cursor, so the point under the pointer stays put — and because the
panels share axes, every facet zooms together, which is what keeps them
comparable. In 3-D it shrinks the data box about its centre (there's no
meaningful cursor anchor in a projection); drag to rotate. **Reset zoom**
refits to the data. The colour bar ignores the wheel.

**Layout.** The plot and the records list sit either side of a
**draggable splitter**, weighted 10:1 toward the plot — the records list
only needs three or four visible rows to be useful. The figure gets ~51 %
of the tab at 950 px tall and more on a bigger monitor; drag the divider
for more still.

> Two Qt gotchas worth recording, since both made the figure render small
> and neither is obvious: `FigureCanvasQTAgg` ships with a **Preferred**
> vertical size policy, so it takes its size hint and never grows until you
> set it to Expanding; and this tab is deliberately **not** wrapped in a
> `QScrollArea`, because inside one the panel is sized to its minimum
> rather than the viewport and stretch factors stop meaning anything.

Redraw is ~0.6 s for a reference gas and ~1.4 s in compare mode. Two things
keep it there: the per-fuel setup (fetching reference points, fitting the
ratio field) is hoisted out of the per-pixel loop into
`IgnitionEnergyTable.make_evaluator`, and the quadrilinear corner index is
built once per field rather than per evaluation.

### Two ways in

- **Record Measurement…** — manual entry
  (`gui/record_measurement_dialog.py`). Conditions, the measured ignition
  energy, and an optional **shot log** (each firing's energy and whether it
  ignited). "Use lowest ignited as the measurement" derives the number from
  the log, and recording a value below every ignited shot asks for
  confirmation. This is a dedicated dialog rather than fields borrowed from
  the query box, because "what should I use?" and "here's what I measured"
  are different tasks.
- **Run MIE Test…** — the automated bracketing subprocess. **Not
  implemented yet**; the button says so. It will write through the same
  `record_measurement(..., shots=[...])` call, so nothing else changes when
  it lands.

### Shot logs

One record per **condition**, with the individual firings nested under it.
The derived MIE is one number squeezed out of several shots — keeping the
shots means a changed derivation rule can be recomputed instead of
re-tested. Storage is cheap; a firing on the rig is not. Records written
before shot logs existed simply have none, and load unchanged.

### Capacitor bank

What the setpoint solver picks from — **Capacitor Bank…** on the Ignition
Energy tab. Still seeded with **placeholders**; until these are your real
bank, every recommended voltage is fiction. The dialog reports the energy
span the bank can actually deliver at max voltage, which is what tells you
whether a target is reachable at all.

### MIE test integration (the test itself is future work)

The write path is wired end to end and tested. When the minimum-ignition
test exists, for each condition it characterises it calls:

```python
ctx.ignition_table.record_measurement(
    {"fuel": canonical_fuel_key({...}), "phi": ..., "total_pressure_torr": ...,
     "x_o2_ox": ..., "x_h2o_ox": ...},
    energy_mj=<measured ignition energy, RAW — no safety factor>,
    shots=[Shot(energy_mj=..., ignited=True/False), ...],
    note="how it was measured")
```

Everything that call needs already exists:

- **The table is on the `RunContext`**, so procedure code can reach it —
  same as `ctx.ignition` and `ctx.dpt_recorder`.
- **One shared instance** across the sweep (read), the Ignition Energy tab
  (display/edit) and the engine (write), so a measurement is visible to the
  next sweep and to the GUI with no reload.
- **Listeners** fire on every mutation; the panel marshals them onto the
  GUI thread, so a record written from the engine thread mid-run appears
  live.
- **Thread-safe and atomic** — mutations take a lock and `save()` writes to
  a temp file then `os.replace`s it, so a crash or a concurrent read can
  never see a half-written table. `check_ignition.py` covers concurrent
  appends.

**The DPT is the natural go/no-go detector for that test** — a pressure
rise clearing the baseline noise is exactly "did it light?", and the
ignition phase already computes peak-versus-3×-noise per shot.

The interpolation is isolated in `core/mie_model.py` (quadrilinear with an
IDW fallback) and can be swapped without touching callers.

## Editing the procedure (for a future V4)

The design keeps *what changes between procedure revisions* separate from
*what doesn't*. The V2 → V3 port exercised every one of these seams and no
others:

- **Timings / thresholds** → `config/timings.yaml` (namespaced by
  subprocess name).
- **Component / relay wiring, and valve roles** → `config/components.yaml`
  for the procedure default, `config/relay_map.yaml` (via the Relay Map
  tab) for local overrides.
- **Which appendix is which letter, and their order** →
  `procedures/appendix_map.py` plus the sequences in
  `procedures/master_phases/*.py`. This is the *entire* relettering seam —
  appendix files are named for what they do (`air_flush_chamber.py`),
  never for their letter, so a reletter touches only the map and the phase
  sequences, never a subprocedure body. Removing an appendix (as V3 did
  with J) is deleting its module and its map entry.
- **How a valve opens / a gauge reads** → `hardware/` (rarely changes).

Appendix bodies themselves still change when the *steps* change — V3's
HFGV and MFGV/LCV additions are edits to the appendix functions, which is
correct: that's the procedure, not configuration.

## Dynamic pressure transducer (DPT)

`hardware/dpt.py`. Signal path: PCB piezo → PCB signal conditioner → NI
cDAQ analog input. It reads a plain AI **voltage** channel (the
conditioner has already done charge-to-voltage), calibrated at
**10.22 mV/psi** — the same constants as
`2LManualProgram/DAQ/dynOverTime.py`. Channel and sensitivity live in
`components.yaml`; sample rate and adaptive-stop tuning in `timings.yaml`
under `dpt:`. `nidaqmx` is lazy-imported like the other gauge drivers, so
`--simulate` and the config checks run on a machine with no NI driver.

**The DPT is AC-coupled — it measures pressure *change* and drifts, and
cannot tell you absolute chamber pressure (that's SPT).** Concretely: 0 V
is wherever the sensor happened to be zeroed, not "vacuum" or
"atmosphere" — a reading of +2 V means "2 V of pressure rise above whatever
the baseline was", scaled through `multiplier` (Torr/V) to get Torr. Every
reading is relative to a baseline, and the two consumers get theirs
differently:

- **Live readout** (the DPT tile in Control Center's monitoring deck)
  subtracts an offset captured by its **Zero** button, and shows "not
  zeroed — drift-relative" until you press it. A stale zero slowly
  wanders. The tile is deliberately styled unlike the SPT gauges — signed
  value, `Δ Torr` unit, a permanent "relative to zero point" subtitle — so
  it can't be misread as an absolute pressure.
- **A capture** (the ignition shot, or the tile's **Trigger** button)
  derives its baseline from the **pre-trigger samples of the capture
  itself**. This is what ProcedureV3's *"triggers DAQ with 15 ms head
  start"* is actually for: those pre-event milliseconds are the only
  baseline contemporaneous with the event, so the trace can't be thrown
  off by a stale zero or by where the piezo happened to be resting.

The ignition phase owns its sequence directly — `arm DAQ → wait head start
→ fire → read trace` — rather than hiding the DAQ inside
`IgnitionSystem.trigger()`, because **the DAQ is real while the spark is
not**. That means the DPT records a genuine baseline trace on every run
*today*, which is how you verify the whole DAQ chain before the ignition
circuit exists; when the spark comes online, nothing about this path
changes. A DAQ failure never blocks the shot — a lost trace beats refusing
to fire an already-filled, already-charged chamber. The **Trigger** button
runs the same `arm() → read_capture()` pair on demand, with no spark to
wait for, for bench-testing the sensor or recording an event fired some
other way.

**Capture length is adaptive, not fixed**, because a combustion event's
duration isn't known ahead of time: `read_capture()` streams samples at
`sample_rate_hz` (**4 kHz** is the code's built-in default — this bench's
`config/timings.yaml` currently overrides it to **10 kHz**, so check that
file rather than trusting the code default alone) and keeps collecting
until the signal, having risen past the baseline noise, goes flat again —
its least-squares slope over a trailing `settle_window_ms` window stays
under `settle_slope_torr_per_s` for `settle_hold_ms` straight. A
`max_capture_sec` safety cap (**3 s** by default, also the current
`timings.yaml` value) stops it regardless if the signal never settles
(stuck sensor, nothing connected) — the trace's `stop_reason` records which
of `settled` / `max_duration` / `cancelled` actually ended it.

Each capture is summarized to the log (peak rise, time-to-peak, baseline
noise, stop reason) and written to **`data/dpt/<tag>_<timestamp>.csv`**
(`time_s, voltage_v, pressure_torr`, with `t=0` at the trigger so baseline
samples carry negative times) — `trialN` for an ignition shot, `manual`
for the GUI Trigger button. Set `dpt.save_traces: false` to log without
writing. If the peak doesn't clear 3× the baseline noise the log says so
explicitly — otherwise a "no burn" trace looks perfectly valid on disk.

**Tune before trusting**: `sample_rate_hz` (10 kHz on this bench currently)
must be within your cDAQ module's max AI rate, and the settle thresholds
(`settle_slope_torr_per_s`, `settle_hold_ms`) should be loose enough not to
cut off a real burn early but tight enough not to sit on a flat tail until
`max_capture_sec` — all starting points, like every other value in
`timings.yaml`.

## PID fill control

The metering step in Appendix F/G is a single function,
`core.sensing.dose_to_pressure`. ProcedureV3 specifies "Control (PID)
MFGV/LCV until SPT reading matches desired pressure". Gas dosing now passes
its selected branch (`MFGV` by default, or `HFGV`/`LFGV` from the sweep);
liquid dosing still passes `LCV`, instead of GIV/LIPV.

**`dose_to_pressure` runs whichever scheme the operator selected**, not a
hardcoded one. It loads the *active fill scheme*
(`config/fill_scheme.yaml`, `core/fill_scheme_prefs.py`) — a scheme name
plus that scheme's own parameter values, saved from the Fill Testing tab —
and drives it through `FillTestRunner.dose_only()`, the same control loop,
PWM realization and contiguous-pulse realization that tab tunes against.
So a scheme that behaved a certain way while tuning behaves that way in
Appendix F/G, and choosing one is an operator action with a file behind it
rather than a code edit. The appendices calling `dose_to_pressure` never
changed and never will.

`tolerance` and `timeout` stay the *procedure's* requirements on the dose
(`timings.yaml`: `dose_tolerance_torr`, `dose_timeout_sec`) and override
anything the scheme file says — they belong to the appendix, not to the
control strategy.

**What `dose_only()` deliberately does not do** (see its docstring): it
never touches `Hardware.actuation_lock` — `ProcedureEngine._run_job`
already holds that non-reentrant lock for the whole job *on this very
thread*, so acquiring it would self-deadlock — it never runs
`check_default_state` (the appendix has just correctly opened SPTV/GIV/the
supply valve, which is by definition not the default state), and it never
opens or closes anything except the dosing valve. What it keeps is
everything that matters: the `ABSOLUTE_PRESSURE_CEILING_TORR` hard ceiling
checked against the **raw** sensor reading at `pwm_switch_sec` cadence
(never a model estimate, never anything a scheme's params can influence),
the valve closed on every exit path including exceptions, and abort
responsiveness — `ctx.check_abort` is polled between sleep slices, so
Abort raises `AbortedProcedure` out of the dosing loop within ~50 ms,
through the same `finally` that shuts the valve.

**If nothing valid is saved**, the dose falls back to bang-bang with its
own defaults — deliberately the exact behaviour `dose_to_pressure` had
before any of this existed, so "no scheme saved yet" is a known quantity
rather than a surprise — and says so loudly on the operator's screen, not
just in the log. A file that is missing, unparseable, or names a scheme
that no longer exists falls back wholesale; a single parameter that is out
of range is clamped to that `ControllerParam`'s own bounds and one that no
longer exists is dropped, both noted. Nothing in that module raises on
load: it is read mid-procedure with gas in the manifold, and crashing a
running dose to complain about a config file would be strictly worse than
dosing with the baseline and saying so.

## Fill Testing tab

Select **HFGV**, **MFGV**, or **LFGV** in **Gas flow valve**. Fill tests drive
one branch per run and record the selected valve in the queue, chart and
saved settings. Gas Flow Manual Control has its own selector for direct duty
control and queued pulse characterization. LFGV cannot be tested in Live
mode until its relay is mapped.

**Tuning here vs. filling for real.** A run on this tab is a *scratchpad*:
it uses the form's current values for that one run, reads nothing from the
saved selection and writes nothing to it. Promoting a tuned scheme into the
one every real fill uses is a separate, deliberate step — the **Active
fill scheme** box:

> select MFGV and configure a scheme above → **Use this scheme for all
> fills** → the same scheme is used in Appendix F (LCV) and Appendix G
> (the branch selected in the Equivalence Sweep, MFGV by default), across
> restarts. The Fill Testing branch selector only routes that test; choose
> the automated dosing branch separately in the Equivalence Sweep. There
> are no separate saved controller presets per branch.

That button captures three things: the scheme name, every one of its
spinbox values, and the three runner-level timings it was tuned against
(`period_sec`, `pwm_switch_sec`, `settle_periods`). They are written to
**`config/fill_scheme.yaml`** — a small self-describing file next to the
other configs, in the same shape as `config/spt_gauge.yaml`:

```yaml
scheme: adaptive_pulse
saved_at: '2026-08-14T09:30:59'
params:
  fill_rate_torr_per_sec: 8.0
  approach_fraction: 0.35
  rate_learn_rate: 0.3
  settle_sec: 3.0
  min_open_sec: 0.05
  max_open_sec: 2.0
  deadband_torr: 0.3
timing:
  period_sec: 2.0
  pwm_switch_sec: 0.1
  settle_periods: 3
```

Hand-editing works too — the scheme must be one of `core/fill_control.py`'s
`CONTROLLERS` and each param one that scheme declares; anything else is
repaired or falls back at load time (see *PID fill control* above). It
lives in its own file rather than in `timings.yaml` because it is a
different kind of fact: a bench-level choice of control *strategy* whose
very keys depend on which scheme is selected, versus one section per
appendix with every key known ahead of time — which is the property the
Timing Config dialog and `core/timings_file.py` both rely on. Dose
tolerance and timeout stay in `timings.yaml`, per appendix, because they
are the procedure's requirement on the dose, not a property of the scheme.

The box also **reads back what is on disk** — the active scheme, its saved
values, when it was saved, and any repair or fallback the loader had to
perform — rather than echoing the form above. Those two differ the entire
time someone is tuning, which is exactly when confusing them would be
worst, and this label is the operator's only way to know what an Appendix
F/G fill is about to do. **Clear** deletes the file and returns real fills
to the loudly-announced bang-bang fallback.

**What gets actuated.** The sequence matches Appendix G exactly except for
the dosing step itself: open SPTV and the chosen supply valve, wait for the
manifold to fill, open GIV, then the selected controller takes over — and
it commands only the gas-flow valve selected for the test. It does **not** run Appendix G's
trailing `evacuate_manifold()`; doing that after every tuning iteration
would make rapid A/B comparisons impractical, and it's one click away on
the Procedures tab whenever you're actually done. The chamber is left
holding gas near the target when a test finishes — only the valves return
to default (see `core/fill_test_runner.py`).

**Eight control schemes** (`core/fill_control.py`). The first six are PWM
duty-cycle generators (each branch is an on/off solenoid, not a proportional
valve); the last two are **pulse-dose** schemes whose output is an open
*time* — see the section below for why that distinction exists.

| Scheme | Output | Idea |
|---|---|---|
| Bang-bang | duty | Today's baseline — full open until in-band, then shut. Kept so every other scheme has something to beat. |
| Overdamped PID | duty | Kp/Ki/Kd on error, output **is** the duty cycle — capped (`duty_max`) and integral-clamped so it can't slam the valve open, and forced to 0 once past target (no gain combination can reopen it). |
| Staged (coarse-to-fine) | duty | Full-ish duty far from target, a small duty that tapers to 0 near it. No gains to tune. |
| Shrinking hysteresis band | duty | Bang-bang whose on/off band narrows as the error shrinks. |
| Smith predictor | duty | PID driven by a dead-time-compensated model estimate instead of the raw (delayed) SPT reading, so it isn't reacting a full period late. |
| Predictive Smith | duty | Smith predictor **plus** a feed-forward gas-flow cap: predicts the rise this period's own open time will cause — including the momentum still landing after the valve shuts — and shrinks duty rather than commit to a period that would overshoot. |
| Pulse-dose PID | **open time** | The same PID, but Kp is in s/Torr and the output is seconds of valve-open. Open, shut, settle, re-measure, repeat. |
| Adaptive pulse | **open time** | `open_sec = approach_fraction × error / R`, where `R` (Torr per second open) is **measured from the scheme's own pulses** rather than tuned. No gains at all. |

Every knob on every scheme is declared once as a `ControllerParam` (range,
decimals, step, tooltip) and the GUI form is generated from that — adding
a ninth scheme needs no new UI code.

**Pulse-dose schemes: when duty cycle isn't a control handle.** Everything
above the line assumes duty *meters flow* — that 30% open admits roughly
30% as much gas. Measured on the real valve, that turned out false: the
fill rate came out essentially constant regardless of commanded duty, i.e.
the valve is simply open or shut and PWM buys nothing. With duty
meaningless, every duty scheme degenerates to bang-bang, and the only
remaining handle is **how long** the valve stays open. So the pulse
schemes drop duty entirely; one cycle is:

> open the selected valve for `open_sec` → shut → wait `settle_sec` → *now* read the
> error → decide the next `open_sec`

The controller output is that open time. The settle wait is the point, not
overhead: it's what makes the next reading an honest, arrived-and-reported
one, which is the same problem the Smith predictor had to *model* its way
around instead of simply waiting for. These schemes set
`output_mode = "pulse"` and implement `compute_pulse()`; the runner gives
them a separate actuation path (`_pulse_dose`) that holds the valve open
in **one contiguous pulse** — chopping it into PWM would reintroduce the
exact assumption they exist because the valve violates. Their cycle length
is `open_sec + settle_sec`, decided per cycle by the controller, so
**Control period and PWM switching don't apply to them** (the GUI greys
out Control period when one is selected; PWM switching survives only as
the mid-hold safety re-read cadence). Everything downstream is
time-stamped rather than period-indexed, so timeout, settle/plateau
detection and the chart work unchanged.
`tests_manual/check_fill_control.py` proves the motivating case directly
with a `DutyBlindPlant` — a plant that fills at the same rate for any
nonzero duty — on which even Predictive Smith overshoots while both pulse
schemes land on target, and it checks that Adaptive pulse recovers from a
4×-wrong starting rate estimate.

**The on/off ceiling.** Bang-bang and the hysteresis band can only output
duty 0 or 1, so their overshoot floor is bounded below by
`fill_rate × control_period` — the gas one full-open *period* admits — no
matter how tight the band, because the decision is made once per period,
not continuously. Only the fractional-duty schemes (PID, staged) can beat
that floor; the other lever is a **shorter control period**, which is a
top-level Fill Test setting, not per-controller. The pulse schemes
sidestep the floor from the other direction: their "period" *is* the
pulse, so the gas one decision admits is `fill_rate × open_sec` with
`open_sec` under direct control. `tests_manual/check_fill_control.py`
verifies both mechanisms directly (lag increases overshoot; a 10× shorter
period shrinks the on/off floor by roughly 10×).

**Simulated plant, only in `--simulate`.** In `--simulate`, SPT is a
static injected value with no dynamics — nothing would ever visibly
respond to a valve, so there'd be nothing to compare. Set the simulated plant
parameters for the branch under test; the simulator does not assume calibrated
flow rates. `core/fill_plant_sim.py`
substitutes a synthetic first-order-lag pressure response *for the reading
only*; every valve is still actuated for real (or against
`SimulatedRelayBackend`, exactly as everywhere else). The lag is what
makes naive bang-bang overshoot in the simulation, same as the real
system — set it to 0 and the mechanism-of-overshoot demonstration above
shows the difference directly. This box doesn't appear at all outside
`--simulate`; real hardware always reads the real SPT.

**The chart** (`gui/fill_test_chart.py`) plots the SPT trace (solid)
against the target (dashed) and tolerance band (shaded) — the literal
"compare against SPT data" view — with duty underneath. Starting a new run
fades the just-finished trace to grey rather than discarding it, so
switching controllers (or retuning one) puts both traces on the same axes
for a direct before/after comparison.

**Hardware safety.** A fill test and queued automation both actuate the
shared `Hardware` object from their own thread. `Hardware.actuation_lock`
is what prevents them from doing it at the same time: `ProcedureEngine._run_job`
acquires it non-blocking and defers the job (logging why, once, not
spammed) if a fill test holds it; `FillTestRunner.run()` does the same in
the other direction, refusing to start with a clear message rather than
blocking. This panel also refuses to start outright if
`engine.is_running`, so the common case never even reaches the lock.
Manual Control (both instances), the Relay Map, and the Terminal's typed
commands all lock while *either* is running, from one shared
`MainWindow._refresh_hw_lock_ui()` so the two triggers can't disagree
about the lock state.

## Mixing Volume tab

Measures **how big the mixing line's dead volume is relative to the
chamber**, and persists the result as the rig's overfill factor.

**The physics.** Gas dosed into the chamber is in the chamber alone — MPIV
is shut during Appendix G. The moment Appendix E (Run Mixing Line) opens
GIV/MPIV and starts MP, that same gas expands into the mixing line's
tubing, pump head and fittings, so the pressure falls with nothing leaked
and nothing burned. Isothermally, with the line starting empty:

> `P_before × V_chamber = P_after × (V_chamber + V_line)`
> ⇒ `V_line / V_chamber = P_before / P_after − 1`

so the measured pressure ratio **is** the multiplier a fill needs: to land
on `P` after mixing, fill to `P × P_before/P_after`.

**Why the evacuation step is not optional — and happens every cycle.**
That formula assumes the dead volume starts empty. A line still holding
gas at some unknown pressure gives a *smaller* apparent dead volume — the
fuller the line, the smaller — and there is no outward sign anything is
wrong: you get a plausible number that is simply false. So **every cycle**
begins with Appendix D (Evacuate Chamber with Mixing Pump Lines), records
the vacuum it actually **achieved**, and fails the whole run if that
vacuum is above the *Required starting vacuum* (defaults to
`global.vacuum_threshold_torr`). A failed measurement is a far better
outcome than a confident wrong one.

There is deliberately **no switch** for evacuating only once. Skipping the
pumpdown on cycles 2..N doesn't measure the dead volume less precisely, it
measures a different thing entirely (how much gas last cycle left behind),
and an option that quietly returns the wrong quantity is a trap. One
pumpdown per cycle is the cost of every cycle being a real repeat.

**Each cycle, in order:**

1. **Evacuate** the chamber and mixing line (Appendix D), and gate on the
   vacuum reached.
2. **Purge the manifold** (Appendix H) — **first cycle only**. Not
   redundant with step 1: Appendix D pumps through HFGV and deliberately
   leaves **MFGV closed** so the pumpdown isn't throttled by the metering
   valve — which means the one leg the dose actually travels through is
   a leg it never empties. Appendix H opens all mapped gas-flow branches,
   with GIV closed throughout, so it clears those legs without touching the
   chamber vacuum step 1 just established. Without it, residual gas in the
   metering leg is pushed into the chamber the instant Appendix G opens
   GIV — wrong gas composition, and an uncommanded pressure step the
   dosing loop never asked for and cannot take back.
3. **Fill** to the target (Appendix G → `core.sensing.dose_to_pressure`),
   which means the fill uses **the operator's active fill scheme** from
   the Fill Testing tab, whatever that currently is. The run also *names*
   the scheme it filled with, in the log, the CSV and the stored record.
4. **Mix** for the operator-set duration (Appendix E, with
   `run_mixing_line.mix_duration_sec` overridden for this test only), then
   let Appendix E wait for the pressure to stop drifting — the settled
   reading is `P_after`; an unsettled one is still relaxing thermally and
   would read low.

...all of it repeated for the operator-set cycle count.

Appendix G *already* ends with its own manifold evacuation, which is why
step 2 runs on **cycle 1 only**: from cycle 2 onward the metering leg was
emptied by the previous cycle's own fill, so purging again would buy
nothing but a pumpdown's worth of time. Cycle 1 is the exception because
nothing in the run has touched that leg yet — it holds whatever the
previous session left there, the one case Appendix G's trailing purge
cannot cover. This scoping changes no measurement: the manifold sits
upstream of GIV and plays no part in the Boyle's-law arithmetic. (Appendix
D is a different matter and still runs every cycle — skipping *it* would
change what the later cycles measure.)

### Both tabs run as queued jobs

The Fill Test and the Mixing Volume measurement are **Jobs on the same
queue as an experiment** — they are not started directly by their tabs.
Pressing Start *queues* the work; `ProcedureEngine` runs it when the
hardware is free.

Before this, each tab owned a thread and took `hw.actuation_lock` itself,
so it had to refuse outright whenever automation held the hardware — and
the engine had to refuse whenever a tab held it. Two schedulers, two lock
holders, and an operator arbitrating by hand. Now there is one of each,
and a fill test can be lined up behind a running recipe instead of retried
by hand.

| | Where it lives | Shows up in the queue as |
|---|---|---|
| Mixing volume | `procedures/mixing_volume_job.py` | Its real appendix steps — `D → H → G → E` per cycle, each with its own ETA |
| Fill test | `procedures/fill_test_job.py` | Three inline phases: open valves → dose → close, plus a default-state verify |

The mixing-volume job expands into appendices because it *is* a sequence
of appendices; the fill test does not, because it deliberately reproduces
Appendix G's valve moves around a **swappable** dosing loop, which is the
whole point of that tab. Its dosing step reuses `FillTestRunner.dose_only()` —
the same lock-free entry point `dose_to_pressure` uses, since the engine
already holds the non-reentrant actuation lock for the whole job.

Three things this changed that are worth knowing:

- **Step results now survive dispatch.** Appendices already returned their
  measurements (D its achieved vacuum, G its settled fill pressure, E its
  settled post-mix pressure) and the engine threw them away. They are now
  kept on `ctx.step_results`, keyed by step id, cleared per job — which is
  what lets the recorder steps read the number the appendix actually
  measured instead of re-reading SPT and getting a later, differently-settled
  one.
- **Step names must be unique within a job**, because the Job Queue panel
  keys its live rows by name. Every step is named with its cycle (and
  target, in a sweep).
- **Steps that hold valves open across a boundary set the default-state
  skip flag.** The engine checks default state before *and* after every
  step; the fill sequence legitimately holds SPTV/supply/GIV open, so
  without the flag the engine would pause and ask about a violation the
  job itself created. The invariant is not dropped — a trailing no-op
  verify step carries no flag, so its pre-step check is what confirms
  everything returned to default. And because a stopped job never reaches
  its close-valves step, the opening and dosing steps close up on their
  own failure paths.

### Monitoring and saved runs

Both tabs stay live readouts while the engine does the work: samples and
cycles still stream to their charts, and each tab echoes the sub-process
it is currently running, so you don't have to watch the Job Queue panel
instead.

Every finished run saves **the chart and the parameters behind it**, side
by side with the same basename, under `logs/fill_tests/` and
`logs/mixing_volume_runs/`:

- a `.png` of the trace (fill test) or the per-cycle ratio plot (mixing
  volume)
- a `.json` with everything needed to interpret it — scheme name and
  every controller parameter, the timing config, the simulated-plant
  settings if any, and the result summary

A trace is uninterpretable six weeks later without the settings that
produced it: the same chart shape means different things at `Kp=0.04` and
`Kp=0.4`. The parameters are captured **when the job is queued**, not when
it finishes, since the widgets can be edited while it sits in the queue.
Artifact writing never raises — a run that physically happened is not
reported as failed because a disk write did not.

This is deliberately not the append-only CSV's job:
`logs/mixing_volume_tests.csv` is the cross-session *table* of
measurements; these are the full detail of one run, including a picture.

### Sweeping several fill pressures

**Fill target(s)** accepts a comma-separated list (`100, 150, 200`). The
run then walks the list in order, doing the repeat count at *each*
pressure — grouped, not interleaved — so every pressure gets its own
directly comparable spread. The panel previews exactly what will run,
including the total pumpdown count, before you start.

A sweep is **not more measurements of the number — it is a test of the
number.** `V_line/V_chamber` is a ratio of volumes and therefore cannot
depend on the pressure it was measured at. So the per-pressure means are
reported separately (log, lab note) *before* being averaged into the
stored factor: if the ratio trends with pressure, the Boyle's-law model is
missing something real — adsorption on the tubing walls, gauge
non-linearity, or a leak whose rate depends on pressure — and pooling the
cycles into one mean would hide precisely the finding worth having. The
mean is still what gets stored, since one number is what the overfill seam
consumes, but `min`/`max`/`stdev` and the per-pressure breakdown are what
say whether to trust it. A swept run stores `target_torr` as null rather
than pretending one of the pressures was *the* target; the list lands in
the record's note.

Each cycle's own target is carried on its CSV row and shown in the results
table, and `cycle_at_target` numbers the cycles within their pressure
group while `cycle` stays unique across the session.

None of the valve sequences are re-typed here: the four phases *are* the
existing appendix sub-processes, composed by `core/mixing_volume_runner.py`.

**Repeat count, and how N cycles become one number.** Because every cycle
re-runs the pumpdown, all N cycles are **independent measurements of the
same quantity**. The stored factor is their **mean**; alongside it the
record keeps the **spread** (`min_volume_ratio`, `max_volume_ratio`,
`stdev_volume_ratio`), which is the part that actually tells you whether
to believe the mean — cycles agreeing to the third decimal are a
calibration, cycles scattered by 20% are a leak or a fill that isn't
reaching target, and the mean alone cannot tell those apart. Cycles whose
before/after pair fails the validity rules (missing, zero or negative
reading, or a pressure that *rose* across mixing) are **excluded** from
the mean rather than counted as zero — a dead reading is missing data, not
evidence of a small dead volume — and `cycles_used` / `cycles_total`
records how many were dropped. There is no outlier rejection: with a
handful of cycles, discarding one on statistical grounds would more likely
hide a real problem than remove noise, and the spread surfaces that
problem to the operator instead. Each row of the results table shows the
vacuum that cycle's own pumpdown reached.

**Where the numbers go.**

- **CSV**, appended across sessions (so runs from different days sit next
  to each other): `logs/mixing_volume_tests.csv`, with columns
  `timestamp`, `session`, `cycle`, `cycles_total`, `target_torr`,
  `mix_duration_sec`, `fill_scheme`, `start_vacuum_torr`, `p_before_torr`,
  `p_after_torr`, `delta_torr`, `pressure_ratio`, `volume_ratio`. Cycles
  completed before an abort or a fault are written too — they are still
  real measurements. Since the file is append-only across sessions, **an
  existing file keeps the header it was created with**: a bench log
  written before `line_evacuated` was retired (it became constant-true
  once every cycle evacuated, and a column that cannot vary is not data)
  is still appended to correctly, with that column simply left blank,
  rather than having every new value shifted one place along under the
  old header.
- **On-screen table** of this session's cycles.
- **The factor itself**: `data/mixing_volume.json` — the mean, the
  spread, and the provenance (when, at what target, over how many cycles,
  with which fill scheme), written only from cycles that produced a
  usable ratio.

In `--simulate` **nothing** is written to any of those: every sensor wait
short-circuits to one static injected reading there, so `P_before` and
`P_after` are equal by construction and the "measurement" is an artefact
of the simulation. The tab still runs and still fills its table, so it
stays exercisable with no hardware attached.

**The seam a fill scheme will use.** The stored factor is read back
through `core/mixing_volume.py`:

```python
from core import mixing_volume

mixing_volume.overfill_target_torr(100.0)   # -> Torr to fill to for 100 Torr after mixing
mixing_volume.overfill_target_factor()      # -> the multiplier alone
mixing_volume.mixing_dead_volume_ratio()    # -> V_line / V_chamber
mixing_volume.load_factor()                 # -> the full record: ratio, when, how many cycles, at what target
```

**Nothing calls these yet, deliberately.** Measuring the rig and changing
what every recipe actually puts in the chamber are two different
decisions, and the second one is the operator's. The accessors are built
so that making it later is safe: on a rig that has never been measured —
or whose stored file is missing, empty or corrupt — `overfill_target_torr()`
returns the pressure you asked for, unchanged, and the factor is exactly
`1.0`. Adding the call can never make an unmeasured rig behave differently
than it does today.

**Safety.** Same model as the Fill Testing tab, for the same reason (a
long hardware sequence on its own thread against shared relays):
`Hardware.actuation_lock` is taken non-blocking and the run *refuses*
rather than queues; a default-state pre-flight check runs first; the
`ABSOLUTE_PRESSURE_CEILING_TORR` from `core/fill_test_runner.py` is
checked against the **raw** SPT reading at every reading this runner
takes, and a target without headroom below it is refused before anything
actuates (the dosing loop enforces the same ceiling from the inside, and
that fault is reported identically); and a `finally` block closes every
valve and stops both pumps **independently**, so one failed close cannot
leave the rest open.

`tests_manual/check_mixing_volume.py` runs the whole sequence against a
synthetic two-volume gas model wired in as the SPT reading and driven by
the real valve states the real appendices actuate — so a known 0.25× line
has to come back out as exactly 0.2500. It also covers all N cycles
repeating the same ratio, the mean-and-spread aggregation (including a
single-cycle run reporting *no* spread, and an unusable cycle being
dropped from the mean rather than averaged in as zero), abort mid-run,
valves closed on every exit path, the ceiling, the starting-vacuum gate,
appending to a log written with the retired column set, and the CSV/factor
round trip.

## Dark-mode / theme contrast (`gui/theme.py`)

Every status color in the GUI (hint/success/warning/error/accent) used to
be a single hardcoded hex picked to read on a **white** background. On a
dark Qt palette those same colors are dark-on-dark and unreadable.
Separately, `manual_control_panel.py`'s valve buttons set a fixed
`background-color` with **no paired text color at all**, so the text
quietly inherited the palette's default — fine in light mode, invisible
(light text on the same light background) in dark mode.

`gui/theme.py` resolves each semantic color from the **current**
`QPalette` (`hint()`, `success()`, `warning()`, `error()`, `accent()`), and
every call site across the GUI goes through it instead of a literal hex.
The valve buttons pair their intentionally fixed, theme-independent
background with an explicit, matching text color instead of leaving it to
inherit anything.

Two things this does **not** touch, deliberately: the matplotlib canvases
(`mie_surface_view.py`, `fill_test_chart.py`) render on their own white
figure background regardless of the Qt palette — a different surface with
no mismatch to fix — and there's no live theme-switching; colors resolve
once at widget construction, matching how the rest of the app already
works.

`tests_manual/check_theme.py` verifies `theme.py` resolves distinct,
brighter colors under a dark palette, and scans every `gui/*.py` file for
the two patterns that caused the original bug (a bare hardcoded color, or
a `background-color` with no paired `color:`) so neither can silently
return.

## Testing & development features (candidates for removal or revision in the final product)

Several parts of the program exist to bring the rig up, characterise it, or
develop against it without hardware. They are working features today, but
each is a candidate to be removed, hidden, or slimmed down once the system
is finalized. Listed here so nobody has to rediscover which parts are
scaffolding:

- **Virtual mode**, selected with the global GUI toggle or the optional
  `--simulate` startup flag, and everything behind it:
  `SimulatedRelayBackend`, temporary configuration, static injected sensor
  readings, and the synthetic first-order-lag fill plant
  (`core/fill_plant_sim.py`). The plant's config box appears on Fill Testing
  only in virtual mode. The automated sweep is a separate paced walkthrough:
  it keeps configured delays but does not model pressure dynamics or dose.
  Worth keeping for training and off-rig development, but the final product
  could hide or drop it.
- **Fill Testing tab.** A tuning scratchpad: once a fill scheme is settled
  and promoted, day-to-day operation only needs the *active fill scheme*
  readout (and maybe Clear). The tab could shrink to that, or go entirely —
  `config/fill_scheme.yaml`, `core/fill_control.py` and
  `core.sensing.dose_to_pressure` must stay, since every real Appendix F/G
  fill runs through them. The eight competing control schemes could likewise
  be pruned to the winner (plus bang-bang as the fallback).
- **Gas Flow Manual Control panel** (`gui/gas_flow_manual_control_panel.py`)
  on the Fill Testing tab — the HFGV/MFGV/LFGV duty jog and
  pulse-characterization sweep are bench-characterization tools that answer
  "does duty meter flow at all?" and measure pulse response. Once the valves
  are characterised, this panel may no longer be needed.
- **Mixing Volume tab.** A rig-characterization measurement, not a
  per-session activity: once the overfill factor is measured and stored
  (`data/mixing_volume.json`), the tab is only needed again after a plumbing
  change. The read-back seam (`core/mixing_volume.py`) stays either way.
- **Manual Ignition tab.** Primarily a bring-up surface for the ignition
  circuit. Once the implemented output paths are verified against the rig,
  voltage/current readback is implemented, and automated shots work end to
  end, this tab may reduce to a diagnostics view or fold into Control Center.
- **Remaining ignition readback stubs** (`hardware/hvps_ignition_stub.py`)
  — voltage and current readback raise `NotImplementedError` and still need
  implementation. Charging-voltage output and the digital ignition-trigger
  sequence are already implemented through NI-DAQmx; the filename does not
  mean those outputs are placeholders. Physical wiring, channel assignments,
  and operation still require bench verification.
- **Placeholder data that must be replaced, not shipped:** the seeded
  (`original`) records and the capacitor list in
  `config/ignition_energy.json` — until the capacitor bank matches the real
  hardware, every recommended voltage is fiction — and the `V3`/`V7`/`V8`
  valves seeded onto relays 19–21 (procedure says "N/A"; move them in the
  Relay Map once wired).
- **"Run MIE Test…"** on the Ignition Energy tab — a visible stub; the
  automated bracketing subprocess behind it is future work. Either implement
  or remove the button.
- **DPT tile's Trigger button** — an on-demand capture for bench-testing the
  sensor chain without a shot. Harmless, but a testing affordance.
- **`run_headless.py`** — the no-GUI harness for scripted/CI-style runs.
  Prompts auto-acknowledge there, so it should not survive into an
  operator-facing product unchanged.
- **`tests_manual/`** — the whole check suite (see Verifying, below). Keep
  it in the repo, but it's developer tooling, not part of the operator
  install.
- **Terminal typed commands** (Control Center) — direct hardware commands
  from a text box are a debugging convenience; a final product may want them
  disabled or permission-gated.

## Verifying

```
python -m tests_manual.smoke_check_components_yaml       # config vs. control_gui.RELAY_LABELS
python -m tests_manual.check_relay_map                   # relay/role override layer
python -m tests_manual.check_dpt                         # DPT calibration + capture
python -m tests_manual.check_combustion                  # stoichiometry math
python -m tests_manual.check_ignition                    # energy lookup + setpoint
python -m tests_manual.check_fill_control                # fill controllers, plant, hardware-lock safety
python -m tests_manual.check_theme                        # dark-mode contrast, no hardcoded colors
python -m tests_manual.check_mixing_volume               # mixing-line dead volume: arithmetic, cycles, safety, CSV
python -m tests_manual.check_close_many                  # close_many(): concurrent valve close on abort/cleanup
python -m tests_manual.check_manual_actuation            # one state machine per window: no unconfirmed-position claims
python -m tests_manual.check_queued_tests                # Fill Test / Mixing Volume tabs as jobs on the engine's queue
python -m tests_manual.check_virtual_mode                # virtual controls, switching, isolation; offscreen, no real hardware
python -m tests_manual.check_gas_flow_valves              # three-branch selection, automated dosing, routing and UI checks
python -m tests_manual.check_schematic_panel             # P&ID decode + schematic control panel, offscreen Qt
python -m tests_manual.check_flow_animation              # direction-of-flow pulses on the schematic panel
python -m tests_manual.run_appendix_simulated <name> --simulate
python -m tests_manual.run_master_phase_simulated        # full engine run, headless
```
