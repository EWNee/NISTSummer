# 2L Chamber — Automated Control

Automated procedure engine + GUI for the 2-liter combustion chamber. Runs the
subprocesses defined in `ProcedureV2.docx` against the real relay/valve hardware
and static pressure gauges.

Ignition (HVPS trigger / DAQ start) and the dynamic pressure transducer (DPT)
are **placeholders** — the surrounding procedure runs, and those two hardware
paths are isolated single-file stubs (`hardware/hvps_ignition_stub.py`,
`hardware/dpt_stub.py`) to be filled in when the hardware is ready.

## GUI layout

Four tabs (`gui/main_window.py`):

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

The Recipe Builder's "Timing overrides" field takes `section.key=value` pairs
(e.g. `air_flush_chamber.flush_duration_sec=120, run_mixing_line.mix_duration_sec=90`)
and applies them on top of `config/timings.yaml`'s defaults for just that one
queued job — `timings.yaml` itself is untouched. Startup Sequence, Filling
Chamber, and Ignition/Post-Ignition added from the Subprocess Library reuse
whatever's currently in this field too (`core.context.merge_timings` does the
merge; the engine restores the base timings once the job finishes).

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
