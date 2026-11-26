# Handoff: `2LAutomatedProgram/config/` and `2LAutomatedProgram/tests_manual/`

Scope: the on-disk configuration surface for the 2L chamber automated-procedure
engine, and its manual (non-pytest) verification suite. Written for a future
coding session with no prior context on this repo. Repo root:
`C:\Users\bas6\Documents\GitHub\NISTSummer`. All paths below are relative to
`2LAutomatedProgram/` unless stated otherwise.

Ground truth for everything here: `2LAutomatedProgram/README.md` (~1160 lines).
This document is a map into the config files and test scripts specifically;
read the README first for *why* things are shaped this way (PID fill control,
ignition-energy interpolation, mixing-volume physics, etc.) — this doc mostly
doesn't repeat that reasoning.

---

## Part 1: Config (`config/`)

### 1.0 One-line summary of each file

| File | What it is |
|---|---|
| `components.yaml` | Procedure-default hardware registry: every valve/pump/sensor, its relay, kind, default/elevated state, group, roles. Mirrors ProcedureV3.docx Table 1. |
| `relay_map.yaml` | Thin, GUI-written override layer on top of `components.yaml` (relay numbers, roles, valve types) — records how the bench is *actually* wired. |
| `timings.yaml` | Every wait/threshold/tuning value the procedures use, namespaced by appendix module name. ~50 keys, all "not final" per ProcedureV3. |
| `fuels_gamma.csv` | One row per fuel: name, chemical formula, H/F atom counts, stoichiometric O2 demand (`gamma`), molecular weight. Drives the Equivalence Sweep's stoichiometry math. |
| `ignition_energy.json` | The condition → ignition-energy lookup table: metadata/safety factors, capacitor bank, grid axes, and all measured/seeded records (+ nested shot logs). |
| `spt_gauge.yaml` | One key (`gauge:`) naming which physical gauge (`baritron`/`mensor`/`omega`) is authoritative for `hw["SPT"]` reads. Set from the Relay Map tab's "Working pressure sensor" dropdown. |
| `Automated2L.pnid.json` | P&ID schematic export (OpnPnID format) that drives the GUI's schematic control panel. |

Not present on disk but load-bearing (see §1.4): `fill_scheme.yaml`,
`../data/mixing_volume.json`.

### 1.1 `components.yaml` — deep dive

Read: `config/components.yaml` (336 lines). Header comments (lines 1–51) are
authoritative and worth reading directly — they define `kind`, `valve_type`,
`roles`, and `group` vocabularies inline.

**Shape.** Top-level key `components:`, then one entry per component label
(`V1`, `MFGV`, `SPT`, `HVPS`, `WD`, `DPT`, `IGT_IGB`, …). A typical valve entry
(e.g. `MFGV` at line 169):
```yaml
MFGV:
  description: "Medium flow gas valve"
  kind: valve
  valve_type: solenoid
  relay: 17
  default_state: closed
  elevated_state: open
  group: chamber_liquid_injection
  note: "..."
```
Fields that recur: `kind` (`valve` / `three_way_valve` / `pump` /
`manual_valve` / `sensor` / `daq_sensor` / `placeholder_actuator` /
`reserved`), `valve_type` (`motor_ball` / `solenoid` / `three_way` — drives
whether `global.motor_valve_open_sec`/`close_sec` travel-time waits apply),
`relay` (int or `null`), `default_state`/`elevated_state` (open/closed or
plumbing-state names for three-way valves), `group` (which `QGroupBox` on the
Manual Control Panel, see `gui/schematic_layout.py`), `roles` (list —
`supply`, `fuel`, `oxidizer_o2`, `oxidizer_n2`; drives which GUI dropdowns
offer a valve, see §1.2).

Sensors (`SPT`, `DPT`) have `relay: null` plus sensor-specific keys: `SPT`
carries `sensor_backends: [baritron, mensor, omega]`; `DPT` carries
`daq_channel: "cDAQ1Mod1/ai0"` and `sensitivity_mv_per_psi: 10.22` (wiring
facts — tuning values for DPT live in `timings.yaml`'s `dpt:` section
instead). `HVPS` and `IGT_IGB` are `placeholder_actuator` — `IGT_IGB` has no
Modbus relay at all; it's driven directly on the NI cDAQ via
`daq_relay_channel`/`daq_voltage_channel`/`lv_max_v`/`hv_max_kv` and owned by
`hardware/hvps_ignition_stub.py::IgnitionSystem`. `WD` (watchdog, relay 32) is
`kind: reserved` — excluded from the component model entirely, owned by
`hardware/watchdog.py::WatchdogPulser`.

Notable V3-vintage facts baked into the file (see header comment, lines
1–14): `V3`/`V7`/`V8` (the R1–R3 fuel supplies) are listed by ProcedureV3 as
relay "N/A" (unwired) but are seeded onto relays 19/20/21 so the procedure
runs end-to-end — move them in the Relay Map tab once real wiring exists.
`LCV` (line 198) took relay 3, which was `V3`'s relay under V2 — flagged
explicitly in its `note:`. The three parallel solenoids are HFGV (18),
MFGV (17, formerly GCV), and LFGV (initially `relay: null`). Map LFGV to its
verified channel in Live mode; Virtual mode uses a temporary spare relay.
Legacy `GCV` overrides are loaded as `MFGV` unless an explicit `MFGV` value exists.

**Who reads it.** `hardware/registry.py` — `Hardware.__init__` loads this
file (`_DEFAULT_CONFIG` at line 40 of that module) and layers
`core/relay_map.py`'s override onto it (see §1.2). This is the sole reader
for procedure defaults; nothing else parses `components.yaml` directly except
the test scripts in §2.

**Who writes it.** Nothing at runtime — it is meant to be hand-edited only
when ProcedureV3 itself changes (a future V4). The GUI's Relay Map tab never
writes here; it writes `relay_map.yaml` instead (§1.2).

**Relation to ProcedureV3.docx.** Explicitly "mirrors Table 1 ('Component
Key')" per the file's own header comment — the procedure doc is stated as
authoritative for what's in this file, and relay numbers here are "procedure
defaults."

### 1.2 `relay_map.yaml` — deep dive

Read: `config/relay_map.yaml` (14 lines, currently non-empty on this
checkout) and `core/relay_map.py` (161 lines, fully read).

**Shape.** Top-level keys, each optional: `relays: {label: relay_num_or_null}`,
`roles: {label: [role, ...]}`, `valve_types: {label: valve_type}`. Only
components that actually differ from the procedure default appear — an
absent component silently follows `components.yaml` forever. Current
checked-out content:
```yaml
relays:
  V1: 2
  V2: 1
valve_types:
  HFGV: solenoid
  V2: solenoid
  VRV: solenoid
```
(This is a locally-edited bench state, not necessarily representative of a
fresh clone.)

**Who reads it.** `core/relay_map.py::load(path=None)` (defaults to
`config/relay_map.yaml` next to `components.yaml`'s parent). Returns the full
shape `{"relays": {}, "roles": {}, "valve_types": {}}` even when the file is
missing, empty, or unparseable — a corrupt file is logged as a warning and
treated as "no overrides," never raised, so a bad local file can't stop
startup. `hardware/registry.py` (`Hardware.__init__`, ~line 132) calls this
and applies it on top of the `components.yaml`-derived component objects,
unless `apply_overrides=False` is passed (used by
`tests_manual/smoke_check_components_yaml.py` to validate the procedure
mirror in isolation).

**Who writes it.** The GUI's **Relay Map tab** (`gui/relay_map_panel.py`),
via `core/relay_map.py::save(relays, roles, valve_types, path=None)`. "Save &
Apply" persists and applies live (no restart). "Reset to Procedure Defaults"
calls `core/relay_map.py::clear()`, which just deletes the file.
`core/relay_map.py::validate()`/`validate_valve_types()` are the pre-save
guards (duplicate relay, out-of-range relay 1–32, unknown role, unknown
valve type) — the GUI calls these before `save()`.

**Merge logic (brief — see `core/relay_map.py` for the module, not
`core/registry.py`, for the full merge if you need it).** Straight
dict-overlay per component: `components.yaml` values are defaults;
`relay_map.yaml` entries under `relays`/`roles`/`valve_types` replace them
key-by-key at `Hardware` construction time. `procedure_relay` is preserved
alongside the overridden `relay_num` so "reset" is always well-defined
(`tests_manual/check_relay_map.py` asserts this explicitly). `SINGLETON_ROLES
= ("oxidizer_o2", "oxidizer_n2", "oxidizer_air")` — exactly one component
must hold each; `ALL_ROLES = ("supply", "fuel") + SINGLETON_ROLES`.
`VALVE_TYPES = ("motor_ball", "solenoid")`; `MIN_RELAY/MAX_RELAY = 1/32`.

**Override-layering pattern, confirmed:**
```
components.yaml  (procedure default, tracked in git)
       |
       v
relay_map.yaml   (local override, written by the Relay Map GUI tab)
       |
       v
Hardware registry (hardware/registry.py)
```
`config/relay_map.yaml` is deliberately **not** gitignored (see §1.5) — it's
a fact about the shared rig, and hiding it would let a fresh clone silently
drive the wrong relays.

### 1.3 `timings.yaml` — deep dive

Read: `config/timings.yaml` in full (146 lines).

**Shape.** Top-level `global:` section (motor valve travel times, watchdog
timing, `vacuum_threshold_torr`, default poll intervals) plus one section per
**appendix module name** (never per letter — e.g. `air_flush_chamber:`,
`vacuum_test:`, `add_gas_reactants:`, `evacuate_manifold:`, …), plus
`ignition_post_ignition:`, `ignition_circuit:`, and `dpt:` for the
non-appendix subsystems. Comment at the top of the file: "Sections are
namespaced by APPENDIX MODULE NAME
(`procedures/appendix/<name>.py`) … so a V3 relettering never invalidates
this file." Every value is annotated "not final" per ProcedureV3 — starting
points for tuning, not fixed constants.

Representative entries: `global.motor_valve_open_sec: 15`,
`global.motor_valve_close_sec: 15`, `global.vacuum_threshold_torr: 4.6`;
`add_gas_reactants.dose_tolerance_torr: 0.5`,
`add_gas_reactants.dose_timeout_sec: 300`; `dpt.sample_rate_hz: 10000`,
`dpt.max_capture_sec: 3.0`, `dpt.settle_slope_torr_per_s: 50`. Note V3 removed
`add_liquid_reactants.deviation_threshold_torr`/`max_repeat_attempts` (the old
re-dose retry loop, replaced by closed-loop PID on LCV) — the section has a
comment noting the removal rather than the keys.

**Who reads it.** Loaded wholesale with `yaml.safe_load()` by call sites that
need it — there's no single "timings module" the way there is for
`components.yaml`; `core/context.py::RunContext` carries the loaded dict and
appendix code reads its own namespaced section off `ctx.timings`. Every
`tests_manual/*` script that exercises real procedure code loads it the same
way: `yaml.safe_load(open(_ROOT / "config" / "timings.yaml"))`.

**Who writes it.** `core/timings_file.py` — patches individual lines in place
(comments and formatting elsewhere in the file are left untouched). Invoked
by the GUI's "Edit Default Timings…" dialog
(`gui/timing_config_dialog.py`), reachable from the Sweep tab's Timing
Configuration section (`gui/timing_overrides_panel.py`). Labels/grouping for
that GUI form come from `procedures/appendix_map.py` plus `gui/timing_labels.py`
— so a new/renamed key in this file gets a labeled field for free, no GUI
code change needed.

**Relation to ProcedureV3.docx.** Values originate from the procedure doc's
suggested (but explicitly "not final") timings; unlike `components.yaml`
there's no single authoritative table being mirrored — it's an editable
tuning surface, hence the in-app "Edit Default Timings…" path rather than
hand-editing being the primary workflow.

**Distinct from `fill_scheme.yaml` (§1.4) on purpose:** `dose_tolerance_torr`/
`dose_timeout_sec` here are the *procedure's* requirement on a dose and stay
here; the fill *scheme* (which controller, its gains) is a different kind of
fact and lives in its own file.

### 1.4 `ignition_energy.json` — deep dive

Read: `config/ignition_energy.json` in full via `python -c "json.load(...)"`
(1034 lines on disk; 74 records currently). Cross-checked against
`core/ignition.py` (grep'd: `_TABLE_PATH`, `class IgnitionEnergyTable`).

**Shape.** Top-level keys: `meta` (units, energy formula
`E_mJ = 500*C_uF*V_kV^2`, `voltage_max_kv: 15.0`, `voltage_resolution_kv:
0.01`, `default_energy_mj: 1.0`, `safety_factor_reference: 2.0`,
`safety_factor_transform: 20.0`, `standard_conditions` block, prose notes on
the model and on placeholder/sample-data status); `references` (`{hydrocarbon:
METHANE, fluorinated: R32}` — the two fully-characterized reference fuels);
`reference_overrides` (currently `{}` — per-fuel force of which reference to
scale from, overriding the `numF > 0` → fluorinated / else hydrocarbon rule);
`grid_axes` (the factorial levels a reference fuel is swept over — currently
`phi: [0.7, 1.0, 1.3]`, `total_pressure_torr: [380, 570, 760]`, `x_o2_ox:
[0.21, 0.5]`, `x_h2o_ox: [0.0, 0.05]`, i.e. 3×3×2×2=36 conditions; first/last
levels of each axis define the 16-corner anchor box for derived fuels);
`capacitors` (list of `{id, capacitance_uf, note}` — **all four seeded
entries are explicitly PLACEHOLDER**, from 1 nF to 1 µF); `records` (list of
condition→energy measurements/seeds).

A record looks like:
```json
{
  "conditions": {"fuel": "METHANE", "phi": 0.7, "total_pressure_torr": 380.0,
                 "x_o2_ox": 0.21, "x_h2o_ox": 0.0},
  "energy_mj": 2.29189,
  "source": "original",
  "timestamp": null,
  "note": "SAMPLE reference grid ..."
}
```
`source` is `"original"` (seeded) or `"empirical"` (measured, carries a real
`timestamp`). Records nest a nested shot log (`shots: [...]`, each with
`energy_mj`/`ignited`) once written via `record_measurement(...)` — see
README's "Shot logs" section. **The whole file is explicitly marked
placeholder/sample data** (`meta.PLACEHOLDER_WARNING`,
`meta.SAMPLE_DATA_WARNING`) — every current record has `source: "original"`
and is synthetic (order-of-magnitude realistic, following standard MIE
scaling laws, not measurements).

**Who reads/writes it.** `core/ignition.py::IgnitionEnergyTable` (class
starts ~line 253; module-level `_TABLE_PATH` at line 62 points here). This is
the single shared, thread-safe, mutation-tracked instance used by: the
Equivalence Sweep tab (read, for the per-grid-point energy lookup), the
Ignition Energy tab (`gui/ignition_energy_panel.py` — display/edit/record),
and the procedure engine (write, via `ctx.ignition_table.record_measurement`
once a real MIE test exists). Writes are atomic (`save()` writes a temp file
then `os.replace`s it) and revision-checked (stale-snapshot edits are
refused). The actual quadrilinear/IDW interpolation and ratio-field math live
in `core/mie_model.py`, not in this file or `core/ignition.py` directly.

**Relation to ProcedureV3.docx.** Not a direct mirror of a doc table — it's a
lab-maintained calibration record. The energy *formula* and safety-factor
philosophy come from ProcedureV3's ignition-energy section; the specific
capacitor bank and all current records are lab placeholders to be replaced
with real MIE test data.

### 1.5 `fuels_gamma.csv` — deep dive

Read: `config/fuels_gamma.csv` in full (29 rows + header).

**Shape.** CSV, header `name,chemical_name,numH,numF,gamma,MW`. One row per
fuel: `name` (e.g. `METHANE`, `R32`, `PROPANE`), `chemical_name` (formula,
e.g. `CH4`), `numH`/`numF` (H and F atom counts — `numF` is what
`core/ignition.py`'s reference-selection rule checks: `numF > 0` →
fluorinated reference, else hydrocarbon reference), `gamma` (stoichiometric
O2 demand per mole of fuel — e.g. `METHANE,CH4,4,0,2,16.04`, i.e. γ=2 for
CH4), `MW` (molecular weight). Seeded from `gamma_refrigerants.xlsx`
(external source, not in this repo checkout). Includes refrigerants (R23,
R32, R41, R125, …), inerts (CO2, AR — γ=0, non-fuel), and hydrocarbons
(METHANE through PENTANE/ISOPENTANE, RE170, R218).

**Who reads it.** `core/combustion.py::GammaTable.load(path=_GAMMA_CSV)`
(`_GAMMA_CSV` at line 89 of that module = `config/fuels_gamma.csv`). Used by
`core/combustion.py::compute_grid_point`/`build_grid` for the Equivalence
Sweep's partial-pressure math (`gammaXsum = Σ X[j]·γ[j]`, per the README's
formula). Also read by `core/ignition.py`/`core/mie_model.py` for the
reference-fuel classification rule.

**Who writes it.** The GUI's **"Edit Gamma Table…"** dialog
(`gui/gamma_table_dialog.py`), reachable from the Equivalence Sweep tab.
Validates unique names, numeric fields, gamma required, then writes the CSV;
"Reload gamma table" re-reads it if edited externally.

**Relation to ProcedureV3.docx.** Not a direct procedure-doc mirror (unlike
`components.yaml`/`timings.yaml`) — it's lab reference chemistry data,
checked in `tests_manual/check_combustion.py` against the raw formula and
the textbook methane-air value (φ=1 → 9.5% fuel by partial pressure).

### 1.6 `spt_gauge.yaml` — brief

Read in full (6 lines): single key `gauge: baritron`. Chooses which physical
SPT backend (`baritron`/`mensor`/`omega`, matching `components.yaml`'s
`SPT.sensor_backends` list) is authoritative for `hw["SPT"]` reads. Loaded by
`core/sensor_prefs.py::load()`/`save()` (`_DEFAULT_PATH` = this file);
written by the Relay Map tab's "Working pressure sensor" dropdown. Explicitly
unrelated to DPT, which is a separate always-on sensor.

### 1.7 `Automated2L.pnid.json` — structure

Read in full via `python -c "json.load(...)"` plus targeted sampling of
`scene.components[0]`/`[1]`, `scene.lines[0]`, `scene.arcs[0]`.

**What it is.** An OpnPnID schematic export (`"app": "opnpnid"`) — the P&ID
drawing that backs the GUI's schematic control panel
(`gui/schematic_control_panel.py`, `gui/pnid_scene.py`, `gui/pnid_flow.py`,
`gui/schematic_layout.py`). Static drawing data, not runtime state.

**Top-level shape:** `{"app", "version": 3, "componentScale": 3, "scene":
{"points", "lines", "arcs", "components", "texts"}}`. On this checkout:
164 points, 101 lines, 4 arcs, 59 components, 0 texts.

- `scene.points[i]`: `{"id": "pt_...", "x": int, "y": int}` — raw drawing
  coordinates (y increases downward, screen convention).
- `scene.lines[i]`: `{"id": "ln_...", "startId": <point id>, "endId": <point
  id>, "axisLock": null|"H"|"V"}` — a scene-level straight pipe segment.
  `axisLock` is editor chrome (the orange H/V marks in the PDF export), not
  meant to be drawn.
- `scene.arcs[i]`: `{"id": "arc_...", "startId", "endId", "bulge": 1}` — DXF
  convention (`bulge = tan(theta/4)`); every arc in this drawing is bulge 1
  (a 180° semicircle) — two opposing bulge-1 arcs between the same two points
  draw a full circle (how the gas-inlet and pump bubbles are rendered).
- `scene.components[i]`: `{"id": "cmp_...", "categoryId", "realPartId":
  null, "tag": "V6" | "V6 (N2)" | "BV" | ..., "position": {x,y}, "rotation"
  (radians, not degrees), "connections": [{"localId", "pointId"}],
  "snapshot": {"familyName", "categoryName", "symbol": {"points", "lines"
  (as `[a,b]` pairs — a different shape from `scene.lines`!), "arcs", "ports"},
  "realPart": null}, "tagOffset": {x,y}}`. Symbol-local coordinates are
  multiplied by the top-level `componentScale` (3) before rotate+translate
  into scene space. Only 51 of 59 components carry `tagOffset` — code needs a
  fallback for the rest.
- `scene.texts` is empty and `snapshot.realPart` is null everywhere — glyph
  labels (M/S actuator markers, MP/VP/SPT bubble text) are **not** in the
  file; they're derived from `snapshot.categoryName` at render time (see
  `GLYPH` dict in `tests_manual/pnid_render_reference.py`, and the real
  renderer in `gui/`).

**Tag collision trap:** the gas-inlet component and the motor-valve component
for the same physical line are tagged `"V6 (N2)"` and `"V6"` respectively —
only `"V6"` matches a `components.yaml` label; matching must be **exact
equality**, not substring, or the panel would bind the wrong item. This is
independently verified by `tests_manual/check_schematic_panel.py` (§2.7) and
documented as schema trap #8 in `tests_manual/pnid_render_reference.py`
(§2.9).

**Who reads it.** `gui/pnid_scene.py` (decoder), `gui/schematic_control_panel.py`
and `gui/schematic_layout.py` (consumers), `gui/pnid_flow.py` (flow-direction
solver built on the decoded scene). Nothing writes it at runtime — it's an
external export, regenerated by re-exporting from OpnPnID when the physical
drawing changes.

### 1.8 Files that don't exist on disk but are load-bearing

Both confirmed absent on this checkout (`ls`/`test -f` run against the repo):

- **`config/fill_scheme.yaml`** — the active fill-control scheme (name +
  tuned params + runner timings), written by the Fill Testing tab's "Use this
  scheme for all fills" button (`core/fill_scheme_prefs.py::save()`,
  `_DEFAULT_PATH` = this path). Read by
  `core/fill_scheme_prefs.py::load(path=None, log_fn=None)` — **never
  raises**: a missing file, an empty file, an unparseable file, or a file
  naming a scheme no longer in `core/fill_control.py::CONTROLLERS` all fall
  back wholesale to `FALLBACK_SCHEME` (bang-bang with its historical
  defaults) and say so loudly on the operator's screen (not just the log). A
  single out-of-range parameter value is clamped to that `ControllerParam`'s
  bounds and noted; a parameter that no longer exists on the scheme is
  dropped and noted. This is exercised directly in
  `tests_manual/check_fill_control.py`'s "ACTIVE FILL SCHEME" section
  (missing/garbage/unknown-scheme/out-of-range-value cases, all against a
  temp path — never the real file). Despite being fallback-safe if missing,
  it is **not** gitignored (see §1.9) — once created it's rig provenance.
- **`data/mixing_volume.json`** — the measured mixing-line dead-volume factor
  (mean, spread, provenance). Read by `core/mixing_volume.py::load_factor()`
  / `overfill_target_torr()` / `overfill_target_factor()` /
  `mixing_dead_volume_ratio()` (`_DEFAULT_STORE_PATH` = this path, in
  `core/mixing_volume.py` at line 73). **Documented fallback**: on a rig
  never measured, or whose file is missing/empty/corrupt,
  `overfill_target_torr()` returns the requested pressure unchanged and the
  factor is exactly `1.0` — i.e. "no correction," not an error. Written only
  by a completed Mixing Volume tab run (`procedures/mixing_volume_job.py`),
  via cycles that produced a usable ratio. **Nothing in the codebase calls
  the overfill accessors yet** (per README) — deliberately, since applying
  the correction to real fills is a separate operator decision from
  measuring it.

Both files are explicitly exempted from their otherwise-broad `.gitignore`
patterns (see next section) specifically *because* they're facts about the
physical rig, not per-machine run output — but neither has actually been
created yet on this checkout.

### 1.9 `data/` and `logs/` — runtime output (brief)

Both are gitignored via **`2LAutomatedProgram/.gitignore`** (a *nested*
gitignore — not the repo-root one), read in full (31 lines):
- `logs/` — fully ignored (`logs/` on line 3). Currently empty on this
  checkout. Per README: `logs/fill_tests/` and `logs/mixing_volume_runs/`
  hold one `.png` + one `.json` per finished Fill Testing / Mixing Volume run
  (chart image + full parameter/result detail, named by run basename);
  `logs/mixing_volume_tests.csv` is the append-only cross-session CSV of
  mixing-volume measurements (columns: `timestamp, session, cycle,
  cycles_total, target_torr, mix_duration_sec, fill_scheme,
  start_vacuum_torr, p_before_torr, p_after_torr, delta_torr, pressure_ratio,
  volume_ratio`).
- `data/*` — ignored (line 6), **except** `!data/mixing_volume.json` (line
  16, see §1.8) which is force-included. On this checkout `data/` contains
  only an empty `dpt/` subdirectory (no `.csv` traces yet, no
  `mixing_volume.json` yet). Per README: `data/dpt/<tag>_<timestamp>.csv`
  holds one DPT capture trace per shot (`time_s,voltage_v,pressure_torr`,
  `t=0` at the trigger), `trialN` for an ignition shot or `manual` for the
  GUI Trigger button; controlled by `timings.yaml`'s `dpt.save_traces` flag.

Also gitignored here: `__pycache__/`, `*.pyc`, `.hardware.lock` (the
cross-program OS lock shared with `2LManualProgram`).

`config/relay_map.yaml` and `config/fill_scheme.yaml` are the two config
files this nested `.gitignore` deliberately does **not** ignore, with an
explicit rationale comment (lines 18–30): both describe the shared rig
(wiring, tuned control scheme) rather than a per-machine artifact, so hiding
them would let a fresh clone silently diverge from the bench without anyone
noticing.

---

## Part 2: `tests_manual/` — the manual test suite

### 2.0 What this is and how to run it

Not pytest — every script is a standalone module with a `main()` that
prints `OK  <description>` lines and either returns/raises normally (the
`check_*` scripts) or exits via `raise SystemExit(main())`. Invocation
pattern, confirmed from the files themselves and the README's "Verifying"
section:
```
python -m tests_manual.check_relay_map          # from inside 2LAutomatedProgram/
```
Every script does `_ROOT = Path(__file__).resolve().parent.parent;
sys.path.insert(0, str(_ROOT))` so it's runnable either as `python -m
tests_manual.X` or directly as `python tests_manual/X.py` (the module-form
docstrings all show the `-m` form as canonical, "from the 2LAutomatedProgram
directory").

**No hardware needed**, confirmed per-file: every script that touches
`Hardware` constructs it with `SimulatedRelayBackend()`
(`hardware/relay_link.py`) rather than the real `RelayBackend`; Qt-dependent
scripts (`check_manual_actuation.py`, `check_theme.py`,
`check_schematic_panel.py`, `check_flow_animation.py`) set
`os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")` before importing
`PySide6.QtWidgets`, so they run without a display. `check_dpt.py` runs
`nidaqmx`-free by construction (`DptRecorder(..., simulate=True)` plus a
deliberate monkeypatch of `dpt_mod._import_nidaqmx` to simulate a missing
driver). None of the scripts import `pyserial`/`opencv-python`/`nidaqmx` at
module scope.

### 2.1 Relay/config subsystem

**`smoke_check_components_yaml.py`** (154 lines, read in full). Validates
`config/components.yaml` in isolation — loads the registry with
`apply_overrides=False` so a local `relay_map.yaml` can never affect the
result. Checks: every relay number unique and in 1–32; `default_state`/
`elevated_state` present on every actuated, non-placeholder component;
declared roles are all known (`core.relay_map.ALL_ROLES`) and each
`SINGLETON_ROLES` role has exactly one holder; at least one component carries
`fuel`; the registry loads cleanly against a fake backend. It also
cross-checks each relay against `RELAY_LABELS` in the sibling
`2LManualProgram/GUI/control_gui.py` (parsed via `ast.literal_eval` on the
raw source, so it never imports/spins up that GUI) and **reports mismatches
as warnings, not errors** — per its own docstring, relays 17–21 (MFGV, HFGV,
V3, V7, V8) currently have no entry there, and relay 3 now means LCV here but
still reads "V3 (R3)" in `control_gui.py`; that's Michael's tree and the
warning is the intended visible reminder to reconcile it, not a bug in this
config.

**`check_relay_map.py`** (skimmed to line 60 + grep of print lines). Verifies
the override-layer contract in `core/relay_map.py` against a temp override
file (never the real `config/relay_map.yaml`) and a `_FakeBackend`: no
override file → pure ProcedureV3 defaults (LCV on relay 3, V7 on relay 20,
fuel valves = `[V2, V3, V7, V8]`, oxidizer roles default to V5/V6); an
override changes the effective relay/role while `procedure_relay` is
preserved (so "reset" is always well-defined); actuation is dispatched to the
*overridden* relay, not the procedure one; `validate()` rejects duplicate/
out-of-range relays while allowing unassigned; a corrupt override file falls
back to defaults with a logged warning instead of failing startup.

### 2.2 DPT (dynamic pressure transducer)

**`check_dpt.py`** (221 lines, read in full). Runs entirely simulated plus a
deliberate "driver unavailable" path. Verifies: `torr_per_volt(10.22)`
matches `2LManualProgram/DAQ/dynOverTime.py`'s calibration constant exactly;
`DptConfig`'s `max_samples`/`pretrigger_samples` arithmetic, including a
clamp so an absurdly long `head_start_ms` can't eat more than half the
capture window; a capture is baselined against its own pre-trigger window
(peak is independent of an arbitrary resting DC offset, checked by comparing
two recorders whose only difference is a +1.234 V shift); CSV round-trip
(`time_s,voltage_v,pressure_torr` header, first sample's time is negative —
pre-trigger); a signal that never settles stops at `max_capture_sec` with
`stop_reason == "max_duration"` rather than looping forever; `cancel()`
before any reads yields `stop_reason == "cancelled"`; double-`arm()` raises,
`abort()` releases; `read_capture()` on an unarmed recorder raises; with
`nidaqmx` import forced to fail, `read()` degrades to `None` (not an
exception) while `read_or_raise()`/`arm()` raise `DptUnavailableError`; a
simulated live sensor's `zero()`/`is_zeroed`/`read()` round-trip.

### 2.3 Combustion math

**`check_combustion.py`** (92 lines, read in full). Pure math, no
hardware/Qt. Checks `GammaTable.load()` gammas for METHANE (2.0) and PROPANE
(5.0); the textbook methane-air case (φ=1, XO2ox=0.21, no water → 9.5% fuel
by partial pressure, and non-fuel O2 fraction of the rest recovers 0.21
exactly); an independent hand-computed recompute of the raw formula at
φ=1.3, 3% water, 600 Torr, matching `compute_grid_point`'s fuel/O2/N2/H2O
partial pressures to 1e-6; a 50/50 methane+propane blend's `gammaXsum`;
fuel-fraction-sum-must-equal-1 is enforced (`ValueError` on 0.5+0.4);
`build_grid`'s point count for a single-value pressure axis (steps=1).

### 2.4 Ignition energy

**`check_ignition.py`** (skimmed to line 60 + grep of `OK` lines; 348+ lines
total). Runs against **temp copies** of `config/ignition_energy.json` (never
the tracked file), and deliberately seeds its own synthetic reference grids
rather than relying on the shipped placeholder records, "so a test that
breaks when someone edits them is testing the wrong thing." Sections found
via its own print statements: energy/voltage math and fuel-key
canonicalization; quadrilinear interpolation exact at grid nodes,
inverse-distance-weighted at a cell centre while the grid is still filling
in; beyond-grid queries clamp to the edge and report extrapolation;
fuel-to-reference classification (e.g. R125 → fluorinated via `numF>0`);
straight reference-fuel lookup; 1-anchor derived fuel (constant ratio `k`
everywhere); 16-anchor derived fuel (ratio *varies* across the box, e.g.
k: 2→~mid→4); 16 equal anchors degenerate exactly to the 1-anchor result;
blends mix by mole fraction; the two safety factors (`safety_factor_reference`,
`safety_factor_transform`) apply only at lookup time, and out-of-range factor
values are flagged; an unknown fuel returns the unmultiplied
`default_energy_mj`; the capacitor/voltage setpoint solver rounds up and
flags infeasible targets; `grid_axes`-based test-plan reporting (reference
sweep completeness / anchor progress); shot logs round-trip and CSV export
flattens both records and shots; listeners fire on mutation, `save()` is
atomic, 40 concurrent `record_measurement()` appends don't corrupt the file,
and a stale-snapshot edit is refused (the revision-check guard).

### 2.5 Fill control (PID / pulse-dose schemes)

**`check_fill_control.py`** (1007 lines, read in full — by far the largest
test in the suite). Covers, in order: every entry in
`core/fill_control.py::CONTROLLERS` runs and always leaves every valve
closed; lag increases bang-bang overshoot, and the lag-free overshoot floor
is `fill_rate × period` (shrinks ~10× with a 10× shorter period); fractional-
duty schemes (overdamped PID, staged) beat bang-bang on the same laggy plant;
the Smith predictor matches plain PID at zero dead time and beats it once
real dead time exists, staying near the zero-dead-time floor; Predictive
Smith's feed-forward gas-flow cap beats plain Smith predictor and lands near
target rather than merely improving a bad baseline; **the motivating case for
pulse-dose schemes** — against `DutyBlindPlant` (fill rate identical for any
nonzero duty, modeling the real valve's measured behavior), both `pulse_pid`
and `adaptive_pulse` beat even the best duty-based scheme (Predictive Smith)
and land near target, while duty-based control degenerates to bang-bang; each
pulse-dose cycle is exactly one contiguous MFGV open/close pair timed by
`open_sec + settle_sec`, never `cfg.period_sec`; a standalone open-loop pulse-
characterization run (`PulseCharacterizationRunner`) shows delta-P scaling
linearly with commanded open time on a lag-free plant, and separately trips
the absolute pressure ceiling (force-closing MFGV) but **only at pulse
boundaries, never mid-pulse** (proven with real elapsed time, not
`skip_waits`); the pulse-characterization **job**
(`PulseCharacterizationJobRunner`) logs every pulse to CSV, skips Appendix D
evacuation while staying under `EVACUATE_ABOVE_TORR`, runs the *real*
Appendix D exactly once when a trial ends above that trigger (verifying every
relay it activated — MFGV, GIV, supply, SPTV — was de-energized first, and
reopened after), evacuates *before* trial 1 if the chamber starts already
above the trigger, and evacuates mid-sweep (before the *next* pulse, not just
once at the end) if an early trial crosses it, finishing all remaining
trials and logging every CSV row in order regardless; adaptive-pulse rate
learning recovers from a 4×-wrong starting rate estimate; plateau auto-stop
fires (not a timeout) when bang-bang overshoots past a tolerance it can never
re-enter (MFGV only adds gas); the absolute pressure ceiling trips independent
of controller/target and force-closes MFGV; the timeout path stops exactly at
the configured limit; **abort mid-run touches nothing** — valves are left
exactly as they were at the moment of abort, not cleaned up (that's the fix
for "Abort took 30+ seconds"); a dirty default-state pre-flight check refuses
to start; the real-hardware path (no `SimulatedFillPlant`) reads `hw["SPT"]`
directly and forces `time_scale` to 1.0 (never fast-forward real gas);
`FillTestRunner` and `ProcedureEngine` are mutually exclusive via
`Hardware.actuation_lock`, with the engine deferring (and logging why) rather
than racing. The **ACTIVE FILL SCHEME** section (all against temp files,
never `config/fill_scheme.yaml`) checks: `fill_scheme_prefs.save()`/`load()`
round-trip scheme name, params, and runner timings exactly, and survive a
simulated "restart" (nothing cached); a saved *pulse* scheme is what
`core.sensing.dose_to_pressure` actually drives (one contiguous open/close
per cycle, not PWM chatter, valve closed on return); the absolute ceiling
still trips on the *raw* reading regardless of what the saved scheme says; a
dead sensor stops the dose (doesn't fill blind); an abort mid-dose leaves the
valve exactly as it was (no cleanup), while a failure still closes it;
missing/garbage/unknown-scheme/out-of-range-parameter files all fall back
loudly rather than raising, with a stale value clamped to its
`ControllerParam` bounds and a dropped-key noted; a dose with no scheme file
at all still fills (bang-bang fallback) and says so to the operator; and
finally — the real `config/fill_scheme_prefs.default_path()` file is asserted
untouched by any of the above.

### 2.6 GUI/schematic

**`check_schematic_panel.py`** (skimmed to line 70 + grep of `check(...)`
calls through line ~456; file is longer). Offscreen Qt, `SimulatedRelayBackend`
via a fake backend — no visible window, no real hardware. Covers: the P&ID
JSON decodes to the expected point/pipe/component counts and non-degenerate
scene bounds; the actuator-category filter yields exactly the 23 relay-backed
components in `components.yaml` (16 motor + 3 solenoid-2way + 2 solenoid-3way
+ 2 pumps); component tags bind to `components.yaml` labels by **exact**
equality (guards the `"V6"` vs `"V6 (N2)"` collision from §1.7 directly); pipe
splitting at tees preserves connectivity and drawn ink exactly (vertex/arc
identical before and after), never cuts an arc, and is idempotent
(re-splitting an already-split scene changes nothing); the manual-panel
button grid and the schematic both read one shared `ActuationController`
state machine (`gui/actuation.py`) rather than keeping their own copies — the
regression this guards against let one view show solid-green while the other
correctly showed solid-yellow-unconfirmed for the same valve; the
BUSY/OPENING/CLOSING/UNREACHABLE state sequence flashes (or doesn't) exactly
per the documented rule, including a reversal mid-travel owning the label
until *its own* travel ends; the pressure-ranking flow model (supplies >
atmosphere > running vacuum, with exactly one relief inlet / scrubber vent /
pump exhaust hole and no fourth); a running mixing pump only drives its loop
when the loop is actually closed; the SPT sensing leg lights whenever SPTV is
open, even on an otherwise idle rig; motor-ball valve travel is modeled
pessimistically at both ends (dark until an open finishes, still lit until a
close finishes); an unacknowledged (failed) relay write never lets either the
flow path or the button claim a position.

**`check_flow_animation.py`** (skimmed to line 70). Offscreen Qt. Checks the
direction-of-flow cyan-dash animation on the schematic panel: the dash-offset
sign convention is measured off real rendered `QImage` pixels (not asserted
from the constant's sign, since Qt's `setDashOffset` moves the pattern toward
the path's *start* as the offset *rises* — counter-intuitive and undocumented
in the obvious place); two pipes with opposite `pipe_directions` genuinely
animate opposite to each other, in both stored offsets and painted pixels;
pipes with no determinable direction (a recirculating mixing loop, or SPT's
sensing leg, which carries no gas) stay solid and never animate — permanent
behavior, not a stopgap; non-flowing pipes are never touched by the animation
timer; the timer stops entirely when the panel is off-screen or nothing is
flowing (an idle rig is the common case, and 20 Hz repaint-forever would be a
real cost on the rig's mini PC); dash/gap geometry survives the ~2900×1520
scene-to-panel fit as several device pixels each, and one animation frame
advances well under one period (so motion doesn't alias into a
direction-ambiguous strobe); two whole-panel grabs at different animation
phases differ by a substantial pixel count (end-to-end proof the scene
actually repaints, not just that the math is right).

### 2.7 Theme/contrast

**`check_theme.py`** (skimmed to line 70). Offscreen Qt (bare `QApplication`,
no visible window). Verifies `gui/theme.py` resolves distinct, brighter
hint/success/warning/error/accent colors under a dark `QPalette` than a light
one, then **source-scans every `gui/*.py` file** for the two regression
patterns that caused the original bug: a bare hardcoded `color: gray`/hex
CSS literal or `QColor("#...")`/`Qt.darkGreen`-style call with no
`theme.*()` involved, and a `background-color` set with no paired `color:`
(the valve-button bug — text silently inherited the palette default, fine in
light mode, invisible in dark). `mie_surface_view.py`, `fill_test_chart.py`
(matplotlib, own white canvas), and `actuation.py` (the shared state-color
palette, checked structurally instead — every state must pair a background
with an explicit ink color) are the only allowed exemptions from the scan.

### 2.8 Mixing volume

**`check_mixing_volume.py`** (skimmed to line 70 + grep of `OK` lines through
line 613). No Qt, no real hardware — drives a `SyntheticRig` (two-volume
Boyle's-law gas model: chamber=1, mixing line=`line_ratio`) through the
**real** Appendix D/E/G valve sequences (not a stub of the sequence), so "a
known 0.25× line measures back out as exactly 0.2500" is an end-to-end proof
that the appendices actuate the right valves in the right order, not just
that the arithmetic is right. Confirmed checks (from print-line grep, in
order): the Boyle's-law arithmetic on one cycle; a 0.6× line measuring
correctly; the persisted-factor round trip and `overfill_target_torr(100)`
reading back correctly; overfilling by the stored factor lands exactly on
target; a 3-cycle run repeats the same measurement; the manifold purge
(Appendix H) runs on cycle 1 only, not every cycle; a pressure sweep over
multiple targets runs grouped (not interleaved) by target, each getting its
own repeat count; the stored factor is the mean of usable cycles with spread
(`min`/`max`/`stdev`) recorded alongside; a cycle whose before/after pair
can't produce a valid ratio is excluded from the mean (not averaged in as
zero); the CSV round-trips and accumulates correctly across 5 separate runs;
a CSV file written under the old (now-retired) column set still appends
correctly, keeping its original header; abort mid-run stops after the
current cycle and logs what it completed; an abort requested before the
first pumpdown stops cleanly; the `ABSOLUTE_PRESSURE_CEILING_TORR` (imported
from `core/fill_test_runner.py`) trips on the raw SPT reading; a mixing line
that can't pump down far enough (below `vacuum_threshold_torr`) fails the run
before any measurement is taken; a dirty default-state pre-flight check
refuses to start; the run refuses to start while something else holds
`Hardware.actuation_lock`; missing/zero/negative/rising before-after pairs
are all correctly excluded; the active-fill-scheme seam resolves correctly
(`resolve_active_fill_scheme`); a `--simulate` run completes and displays but
writes neither the CSV nor the JSON factor (per README: `P_before`==`P_after`
by construction in simulate mode, so there's nothing real to persist).

### 2.9 Queued jobs

**`check_queued_tests.py`** (skimmed to line 60 + grep of `OK` lines through
line 336). No Qt — engine + job modules only, explicitly *not* covering GUI
wiring (per its own docstring, that was verified manually by driving
`MainWindow` offscreen while building the feature; there's no headless GUI
suite here to extend). Confirmed sections: the mixing-volume job expands into
the correct number of uniquely-named steps (Job Queue panel keys live rows by
name); it runs to completion through a real `ProcedureEngine` and measures
correctly; the fill test runs as its documented 4-inline-phase job and
streams live samples; aborting mid-dose leaves every valve exactly as it was
(no cleanup — same "abort means stop" contract as `check_fill_control.py`);
aborting mid-job halts the whole queue without discarding what already ran;
`resume_queue()` lets a halted queue continue on operator request; a
measurement job and a fill-test job queued together run one after the other
(not concurrently, not refused); run artifacts (chart + parameters JSON) are
saved next to each other, and a failed artifact write never marks a real run
as failed.

### 2.10 General actuation

**`check_close_many.py`** (89 lines, read in full). Tests
`Hardware.close_many()` — the fix for "Abort took 30+ seconds to get manual
control back." Against a short-but-real (0.3 s, not `skip_waits`-eliminated)
simulated travel time: closing 3 motor-ball valves concurrently takes ~one
travel time, not the sum of three (asserted `< 0.6×` the sequential figure);
a component whose `default()` raises during a batch close doesn't stop or
slow the others from closing, and its failure is still reported via
`log_fn` (checked for `"SPTV"` + `"FAILED"` in the log).

**`check_manual_actuation.py`** (skimmed to line 60 + grep of `check(...)`
calls through line 229). Offscreen Qt. Two independent bugs under one
umbrella ("a manual control surface claiming a valve position it hasn't
earned"): **(1) one state machine per window** — `MainWindow`'s four manual
surfaces (schematic, Control Center ignition strip, Fill Testing grid, Manual
Ignition grid) must all be constructed against a single shared
`ActuationController`, not four private ones, so an unacknowledged write
latches UNREACHABLE identically everywhere and locking one locks all; **(2) a
stale abort must not shorten a travel wait** — `RunContext.pause_for_actuation`
consults `Hardware.actuation_lock` (which automation holds, and the manual
panel never does) rather than the leftover abort flag from a prior halted
job, so a manual click after an abort still waits out the *full* real travel
time (and sleeps rather than busy-spins, checked via CPU time), while
automation's own wait still aborts promptly and an ordinary uninterrupted
wait is unaffected. Also checks a fresh `RunContext` has no lock bound until
`bind_context()` attaches this rig's `actuation_lock`.

### 2.11 `run_appendix_simulated.py` / `run_master_phase_simulated.py` — general-purpose harnesses

Both read in full; these are **not** fixed pass/fail checks — they're
interactive/scriptable drivers for exercising real procedure code, intended
for ad hoc debugging while working on `procedures/`, `core/`, or `hardware/`.

**`run_appendix_simulated.py`** (77 lines). Runs one appendix module directly,
no `ProcedureEngine`, no GUI:
```
python -m tests_manual.run_appendix_simulated vacuum_test --simulate
python -m tests_manual.run_appendix_simulated add_gas_reactants --simulate \
    --param gas_valve=V6 --param target_pressure_torr=50
```
`--simulate` uses `SimulatedRelayBackend` + a simulated `SensorHub` (mensor
pre-seeded to 50.0 Torr) and short-circuits sensor waits; **omitting
`--simulate` drives real relays/sensors** — the script's own docstring warns
"only do that at the rig." `--param key=value` (repeatable) is coerced to
int/float where possible and passed as kwargs to the appendix's `run()`.
Looks up the appendix by module name via `procedures/appendix_map.py::by_name`.

**`run_master_phase_simulated.py`** (105 lines). No CLI args — always
simulated. Builds a representative `RecipeParams` (two gas targets on V6/V5,
a liquid target, capacitor voltage/capacitance, 1 trial), queues a real
Startup Sequence job followed by the built experiment job onto a real
`ProcedureEngine`, and prints every `on_step_started`/`on_progress`/
`on_error`/`on_default_state_violation`/`on_automation_running_changed`
callback as it fires — auto-acknowledging any `on_prompt` so the run
completes unattended. Verifies the engine, master phases, appendix map, and
default-state gating all cooperate end-to-end headlessly. Useful as a smoke
test after touching `procedures/engine.py`, `procedures/master_phases/*.py`,
or `procedures/appendix_map.py`.

### 2.12 `pnid_render_reference.py` — not a check script

Read in full (70 of its lines directly; header docstring captures its
purpose completely). This is a **throwaway reference decoder**, not a
`check_*` test and not part of the README's "Verifying" list. Its own
docstring: "VALIDATED, not the real panel... a throwaway prototype kept as
ground truth: it renders the P&ID to an SVG that was visually diffed against
the OpnPnID PDF export and matches. Use it to check the real Qt renderer
(`gui/`) against something known-good, then ignore it." Zero Qt/hardware
dependency — pure `json`+`math` parsing of `config/Automated2L.pnid.json`
into SVG. Invocation: `python tests_manual/pnid_render_reference.py out.svg`
(**not** the `python -m tests_manual.X` module form the `check_*` scripts
use). Its top-of-file comment block documents 8 numbered schema traps found
the hard way while writing it (rotation is radians not degrees; bulge is the
DXF `tan(theta/4)` convention; three different edge shapes coexist in the
file — `scene.lines` uses `{startId,endId}`, `symbol.lines` uses `[a,b]`
list pairs, arcs use a third shape; symbol-local coords need `×componentScale`
before placement; `axisLock`/ports are editor chrome, don't draw them;
`scene.texts` is empty, glyphs are derived from `categoryName`; only 51/59
components have `tagOffset`; the `"V6"`/`"V6 (N2)"` tag collision). Worth
reading directly if touching `gui/pnid_scene.py` or `gui/pnid_flow.py` — it's
the cleanest single description of the JSON schema's gotchas in the repo.

### 2.13 Recommended verification workflow

Before changing code in a given area, run at minimum:

- **`core/relay_map.py`, `hardware/registry.py`, `config/components.yaml`,
  `config/relay_map.yaml`** → `smoke_check_components_yaml` +
  `check_relay_map` (config validity + override-layer semantics).
- **`hardware/dpt.py`** → `check_dpt`.
- **`core/combustion.py`, `config/fuels_gamma.csv`** → `check_combustion`.
- **`core/ignition.py`, `core/mie_model.py`, `config/ignition_energy.json`**
  → `check_ignition`.
- **`core/fill_control.py`, `core/fill_test_runner.py`,
  `core/fill_scheme_prefs.py`, `core/sensing.py`,
  `procedures/pulse_characterization_job.py`, `config/fill_scheme.yaml`
  semantics** → `check_fill_control` (large — expect it to take real
  wall-clock seconds, several sub-sections use genuine elapsed time rather
  than `skip_waits`).
- **`core/mixing_volume.py`, `core/mixing_volume_runner.py`,
  `procedures/appendix/evacuate_chamber_with_mixing_pump.py`,
  `procedures/appendix/run_mixing_line.py`,
  `procedures/appendix/add_gas_reactants.py`,
  `procedures/appendix/evacuate_manifold.py`** → `check_mixing_volume`.
- **`procedures/engine.py`, `procedures/fill_test_job.py`,
  `procedures/mixing_volume_job.py`, `core/run_artifacts.py`** →
  `check_queued_tests` (and `check_fill_control` if the fill side changed).
- **`hardware/registry.py::Hardware.close_many`, any cleanup path that closes
  multiple valves** → `check_close_many`.
- **`gui/actuation.py`, `core/context.py::RunContext.pause_for_actuation`,
  any of the four manual-control surfaces** → `check_manual_actuation`.
- **`gui/pnid_scene.py`, `gui/pnid_flow.py`, `gui/schematic_control_panel.py`,
  `gui/schematic_layout.py`, or `config/Automated2L.pnid.json` itself** →
  `check_schematic_panel` (+ `pnid_render_reference.py` as a visual
  cross-check) and, if flow/animation-adjacent, `check_flow_animation`.
- **`gui/theme.py` or any new GUI file with inline stylesheets/colors** →
  `check_theme`.
- **Broad changes to `procedures/`, `core/context.py`, `procedures/engine.py`,
  or `procedures/appendix_map.py`** → `run_master_phase_simulated.py` as a
  full headless smoke test, and `run_appendix_simulated.py <name> --simulate`
  to isolate a single appendix.

For any change touching `config/components.yaml` or `config/timings.yaml`
structurally (new keys, renamed sections), also re-run
`smoke_check_components_yaml` since it's the only script that validates the
procedure-default file's shape in isolation from local overrides.
