# 2L Chamber — Automated Control

Automated procedure engine + GUI for the 2-liter combustion chamber. Runs the
subprocesses defined in `ProcedureV2.docx` against the real relay/valve hardware
and static pressure gauges.

Ignition (HVPS trigger / DAQ start) and the dynamic pressure transducer (DPT)
are **placeholders** — the surrounding procedure runs, and those two hardware
paths are isolated single-file stubs (`hardware/hvps_ignition_stub.py`,
`hardware/dpt_stub.py`) to be filled in when the hardware is ready.

## GUI layout

Five tabs (`gui/main_window.py`):

- **Control Center** — Manual Control Panel, Job Queue, Timing, Message
  Window, Terminal, and a single pressure readout (pick which gauge from a
  dropdown). The day-to-day operating view.
- **Recipe Configurator** — Job Queue, the Subprocess Library (every master
  phase and Appendix A-R, addable individually), and the Recipe Builder
  (gas/liquid targets, ignition energy, trial count, timing overrides). Where
  you plan a run before it starts.
- **Sensors** — every live gauge readout at once.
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

## Editing the procedure (for a future V3)

The design keeps *what changes between procedure revisions* separate from *what
doesn't*:

- **Timings / thresholds** → `config/timings.yaml` (namespaced by subprocess name).
- **Component / relay wiring** → `config/components.yaml`.
- **Which appendix is which letter, and their order** → `procedures/appendix_map.py`
  plus the sequences in `procedures/master_phases/*.py`. This is the *entire*
  relettering seam — appendix files are named for what they do
  (`air_flush_chamber.py`), never for their letter, so a V3 reletter touches only
  the map and the phase sequences, never a subprocedure body.
- **How a valve opens / a gauge reads** → `hardware/` (rarely changes).

## Future PID fill control

The "wait until SPT matches desired pressure" step in Appendix F/G is a single
function, `core.sensing.dose_to_pressure`. It currently does a naive
open/poll/close fill. The future overdamped PID/PWM controller replaces only that
function body — the appendices calling it don't change.

## Verifying

```
python -m tests_manual.smoke_check_components_yaml       # config vs. control_gui.RELAY_LABELS
python -m tests_manual.run_appendix_simulated <name> --simulate
python -m tests_manual.run_master_phase_simulated        # full engine run, headless
```
