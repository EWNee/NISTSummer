# 2L Chamber — Combustion / Ignition-Energy Rig

This repository holds everything for a 2-liter combustion chamber test rig:
the control software that runs it, the reference procedure it follows, and
supporting hardware/calibration tooling. The rig fills a sealed 2L chamber
with a fuel/oxidizer/diluent mixture at a controlled equivalence ratio and
pressure, then ignites it with a capacitor-discharge spark of a known
energy — primarily to characterize **minimum ignition energy (MIE)** across
conditions. The fuel list (`2LAutomatedProgram/config/fuels_gamma.csv`) is
mostly low-GWP HFO/HFC refrigerants (R32, R1234yf, R1234ze, and others)
alongside a few hydrocarbons (methane, propane, …) used as reference points,
plus inert diluents (CO2, argon) — this is refrigerant-flammability /
ignition-safety characterization work, not general combustion research.

The authoritative description of the physical procedure — what each valve
does, what order things happen in, what's being measured — is
**`MyDocumentation/ProcedureV3.docx`** (dated 2026-07-27). Every config file
and README in this repo that describes rig behavior is written to mirror
that document; if code and procedure ever disagree, the procedure doc and
the physical rig win.

## Two control programs, one rig

The same physical hardware (relays, valves, gauges, DAQ) can be driven by
either of two independent programs. **They must never run at the same time**
— see the safety note below.

| | Program | Status |
|---|---|---|
| **Primary** | [`2LAutomatedProgram/`](2LAutomatedProgram/) | The current, actively developed program. Runs ProcedureV3's subprocesses end-to-end (startup, fill, ignite, purge, shutdown) through a queued job engine, with a full PySide6 GUI or headless/scripted mode. **This is what "the experiment" means going forward.** |
| Legacy / manual | [`2LManualProgram/`](2LManualProgram/) | An older, manually-operated control GUI for the same rig, built by a previous collaborator (Michael Donnelly, now departed). Not under active development, but still load-bearing: it shares gauge-driver code and a DPT calibration constant with the automated program, and its `.hardware.lock` file is the one the automated program checks (see below). Its own documentation is [`DonnellyReadME.txt`](DonnellyReadME.txt) at repo root. |

**⚠️ Known safety gap, not just a docs note:** `2LAutomatedProgram`'s
real-hardware mode acquires an OS-level lock (`2LManualProgram/.hardware.lock`)
before touching relays, meant to stop both programs driving hardware at
once. `2LManualProgram/control_gui.py` **does not acquire that lock** —
despite the lock module's own docstring describing both apps as
participating — so nothing currently stops someone from opening both at the
same time and corrupting relay state. Until that's fixed in code, treat "one
at a time" as an operator discipline, not something the software enforces.
Full detail: [`docs/handoff/2LManualProgram.md`](docs/handoff/2LManualProgram.md#6-the-hardwarelock-file).

## Repository layout

| Path | What's there |
|---|---|
| [`2LAutomatedProgram/`](2LAutomatedProgram/) | The primary control program — see its own [README](2LAutomatedProgram/README.md) for setup and how it works. |
| [`2LManualProgram/`](2LManualProgram/) | The legacy manual control GUI, DAQ scripts, Modbus relay driver, and pressure-gauge classes (`Pressure Sensors/`) — the automated program imports gauge drivers from here. |
| [`OmegaPressureReader/`](OmegaPressureReader/) | A standalone camera/OCR tool that reads an OMEGA pressure gauge's physical 7-segment display (it has no digital output). Its calibration file, `segment_coords.json`, is a live dependency of `2LManualProgram`'s gauge code — see the note in its handoff doc before moving or renaming it. |
| [`MyDocumentation/`](MyDocumentation/) | `ProcedureV3.docx` — the current, authoritative procedure document everything else mirrors. |
| [`Datasheets+Papers/`](Datasheets+Papers/) | Reference material: component datasheets/manuals (Baratron, Mensor/PR4000F, Acopian HV supply), plumbing/setup schematics, a dissertation, and an earlier standalone procedure writeup (predates ProcedureV3). |
| [`LogisticsDocumentation/`](LogisticsDocumentation/) | Project-management timeline/task tracking, unrelated to the technical docs. |
| [`docs/handoff/`](docs/handoff/) | Deep technical reference docs, one per major component, written for a future AI coding session (or developer) picking up this codebase cold — see below. |
| [`_archive/`](_archive/) | Superseded files kept for history: earlier procedure drafts (`ProcedureV0-V2.docx`), one unused legacy DAQ script, and a day's worth of old OMEGA-reader debug output. Nothing here is live. |
| `DonnellyReadME.txt` | Handoff note for `2LManualProgram` from its original author. |

## Documentation map

Three layers, each for a different reader:

1. **[`2LAutomatedProgram/README.md`](2LAutomatedProgram/README.md)** — start here for the primary program. Its **Setup** section is a from-scratch install/run guide assuming no technical background; its **How it works** section is the full technical/design-rationale narrative (GUI tabs, relay-map override system, ignition-energy/MIE model, fill control, DPT, etc.).
2. **[`docs/handoff/`](docs/handoff/)** — file-by-file, function-by-function technical references for each major component, meant for a future AI session (or developer) that needs to modify the code and has no prior context. One doc per component:
   - [`2LAutomatedProgram-core.md`](docs/handoff/2LAutomatedProgram-core.md) — domain logic: combustion math, MIE model, ignition lookup, relay-map override layer, fill-control schemes, mixing-volume physics.
   - [`2LAutomatedProgram-procedures-engine.md`](docs/handoff/2LAutomatedProgram-procedures-engine.md) — the automation engine, job queue, and all 17 procedure appendices + 4 master phases.
   - [`2LAutomatedProgram-hardware.md`](docs/handoff/2LAutomatedProgram-hardware.md) — the device/driver layer: relay registry, sensors, the DPT, the ignition stub, the cross-program hardware lock.
   - [`2LAutomatedProgram-gui.md`](docs/handoff/2LAutomatedProgram-gui.md) — the PySide6 GUI: all 8 tabs, the engine bridge, the schematic/P&ID panel, theming.
   - [`2LAutomatedProgram-config-and-tests.md`](docs/handoff/2LAutomatedProgram-config-and-tests.md) — every config file's schema, and the full `tests_manual` verification suite (which script to run for which change).
   - [`2LManualProgram.md`](docs/handoff/2LManualProgram.md) — the legacy program, and everything it shares with the automated one.
   - [`OmegaPressureReader.md`](docs/handoff/OmegaPressureReader.md) — the OCR gauge-reading tool, including a **known bug**: its two scripts expect an older `segment_coords.json` schema than what's actually on disk now (see the doc for detail — the live production reader is `2LManualProgram`'s `baritronMensorClasses.py`, not this tool directly).
3. **Procedure & hardware reference (not code docs)** — `MyDocumentation/ProcedureV3.docx` is the ground truth for what the rig physically does; `Datasheets+Papers/` holds the component manuals and schematics behind it; `DonnellyReadME.txt` and `OmegaPressureReader/README.txt` cover the legacy program and the OCR tool respectively in prose form.

## Getting started

If you just want to get the primary program running, skip straight to
[`2LAutomatedProgram/README.md`](2LAutomatedProgram/README.md)'s **Setup**
section — it assumes nothing and walks through installing Python,
dependencies, and running a first simulated session.
