# Handoff: `2LManualProgram/`

Audience: a future AI coding session with no prior context on this repo.
Verified against source as of 2026-08-25. Every claim below was checked
against the actual files listed, not inferred from names.

## 1. What this program is

`2LManualProgram/` is a **manually-operated** control application for the
same physical 2‑liter combustion‑chamber rig that `2LAutomatedProgram/`
drives automatically. It was written primarily by **Michael Donnelly**
(`mikedonnelly315@gmail.com`), a collaborator who has since left the
project; his own handoff note is `DonnellyReadME.txt` at the repo root.
Ben (this repo's primary maintainer / `benNist35`) owns `2LAutomatedProgram/`.

Relationship between the two programs:

- **`2LAutomatedProgram/` is the actively developed, "live" program.** It
  runs scripted procedures (`ProcedureV3.docx`) end-to-end against the real
  relay/valve hardware and gauges, with a full GUI (`gui/main_window.py`,
  eight tabs), a job queue, timing config, etc. See
  `2LAutomatedProgram/README.md`.
- **`2LManualProgram/` is the manual-override / fallback tool.** Its GUI
  (`GUI/control_gui.py`) is a single window that lets an operator flip
  individual relays and watch live gauge readings by hand — no scripted
  sequencing, no procedure logic, no state machine beyond per-relay
  ON/OFF/toggle. It predates the automated program and is not being
  extended with new features; it is kept around because (a) it is the
  simplest way to manually actuate a relay or check a gauge without
  going through the automated program's procedure engine, and (b) the
  automated program **reuses its gauge driver code directly** rather than
  reimplementing it (see §7).
- `2LAutomatedProgram/README.md` explicitly documents this split, e.g.
  "real-hardware runs also need the drivers used by `2LManualProgram`"
  (README.md:18) and the shared-lock/shared-constant notes cited
  throughout this document.

Because Michael is gone, `2LManualProgram/` receives essentially no
maintenance; its own README (`DonnellyReadME.txt`) is the primary human
documentation and is now stale in places (see §8).

## 2. `GUI/control_gui.py` — the manual control window

Single-file PySide6 (Qt) application, ~770 lines. Entry point:
`if __name__ == "__main__"` at the bottom (control_gui.py:752-769) first
acquires `2LManualProgram/GUI/hardware_lock.py`'s `HardwareLock`, refusing
to start (via `QMessageBox.critical`) if `2LAutomatedProgram` already holds
it (see §6 for the full story), then builds a `QApplication`, forces a
light Qt palette (`_apply_light_palette`, control_gui.py:54-70 — done
because Windows dark mode leaves the hardcoded light-background text colors
unreadable), constructs `MainWindow`, runs the event loop, and releases the
lock in a `finally` around `app.exec()`.

**What it lets an operator do:**
- **Relay control (32 relays)** via the `RelayPanel` class
  (control_gui.py:234-303): a grid of 32 buttons (`NUM_RELAYS = 32`,
  control_gui.py:91), one per relay, laid out 8 columns × 4 rows. Clicking
  a button toggles that relay; buttons turn green while ON
  (`ON_STYLE`), gray when OFF (`OFF_STYLE`), yellow while a command is
  in flight (`BUSY_STYLE`) (control_gui.py:205-207).
- **Typed command line** (`MainWindow._process_command`,
  control_gui.py:685-717): `e<N>` energize, `d<N>` de-energize, `t<N>`
  toggle, `clr` de-energize all, `help`/`?` for instructions. Regex
  `r"([edt])(\d{1,2})"` (control_gui.py:700) parses the command; relay
  numbers are validated to 1-32.
- **Live pressure-gauge panels** (`SensorPanel` / `OmegaSensorPanel`
  classes, control_gui.py:306-584) for three gauges: Baritron, Mensor
  CPT6100, and OMEGA (camera-OCR). Each has a "Sensor connected"
  checkbox that starts/stops a background polling thread
  (`_poll_loop`, control_gui.py:411-438), a reading label, a rate-of-change
  label (Torr/s, or Torr/hr for OMEGA since it polls slowly), and a
  status label. The OMEGA panel additionally has "Calibrate..." and
  "Edit Calibration..." buttons that invoke the calibration routines
  from `baritronMensorClasses.py` in a background thread
  (`OmegaSensorPanel._run_calibration`/`_calibration_worker`,
  control_gui.py:535-573).
- **Scrolling log** (`QPlainTextEdit`) that timestamps every action
  (`MainWindow.log`, control_gui.py:673-675).
- **Automatic watchdog pulse**: relay 32 is wired as a controller
  watchdog that must be toggled at least once a minute or the relay
  controller locks out all commands (comment at control_gui.py:94-96).
  `MainWindow._watchdog_loop` (control_gui.py:664-671) runs on a daemon
  thread from startup, pulsing relay 32 ON for `WATCHDOG_ON_SEC = 0.25`s
  then OFF for `WATCHDOG_OFF_SEC = 44.75`s, forever, until
  `_watchdog_stop` is set in `closeEvent`.
- **Clean shutdown**: `MainWindow.closeEvent` (control_gui.py:723-729)
  stops the watchdog, stops all sensor polling, then calls
  `_deenergize_all_relays_sync` (control_gui.py:731-749), a **blocking**
  de-energize-everything pass (must be synchronous because daemon
  threads get killed outright on interpreter exit) that skips the rest
  of a module's relays after one failure so the window doesn't appear
  frozen for over a minute, then closes the persistent TCP connections
  via `close_relay_connections()`.

**Threading model:** every relay button click and every typed command
spawns a new daemon `threading.Thread` (`RelayPanel._set_relay`,
control_gui.py:263-268). A module-level `_relay_lock =
threading.Lock()` (control_gui.py:116) serializes all relay Modbus
transactions across every caller (buttons, typed commands, watchdog
pulses) — the comment there explains this restores the "one relay
transaction in flight at a time" guarantee that the original
`Modbus/modbus.py` CLI had implicitly (only one `input()` call
in flight). A `_connections` dict (control_gui.py:123) keeps one
persistent TCP socket per module IP, reused across commands (unlike
`Modbus/modbus.py`, which opens/closes a socket per command); on any
transaction failure the connection is dropped and retried once fresh
(`control_relay`, control_gui.py:169-199). Each `SensorPanel` runs its
own poll loop on its own thread, guarded by a `threading.Event` stop
flag (`stop_event`). Background threads report back to the Qt (GUI)
thread exclusively via **Signals/Slots** (`relay_result`, `value_ready`,
`error_ready`, `calibration_done`, `log_signal`) — Qt auto-queues
delivery onto the GUI thread since the receiving `QObject`s live there;
this is the file's documented cross-thread-UI-update pattern
(module docstring, control_gui.py:10-13).

**Hardcoded device config** (control_gui.py:86-99):
```
MOD_1_IP = "192.168.1.201"
MOD_2_IP = "192.168.1.202"
MODBUS_PORT = 502
MOD_ID = 1
```
Relays 1-16 go to Module 1 (`192.168.1.201`), relays 17-32 go to Module 2
(`192.168.1.202`), both fixed IPs with no config file or CLI override —
identical to the hardcoded values in `Modbus/modbus.py` and
`Modbus/diagnose_modules.py`.

**`RELAY_LABELS`** (control_gui.py:210-231) maps relay number (1-32) →
descriptive name, used only for button text (`{relay_num}\n{label}`):
```
1: V1 (CO2 or R1)   9: MPIV            29: HV PSU
2: V2 (CH4 or R2)  10: GIV             30: VP
3: V3 (R3)         11: SPTV            31: MP
4: V4 (Air)        12: PVV             32: Watchdog
5: V5 (O2)         13: LIPV
6: V6 (N2)         14: MP31
7: MVV             15: MP32
8: N2IV            16: VRV
```
Relays 17-28 have **no entry** (buttons just show the bare number).

**Staleness (important, cross-checked against
`2LAutomatedProgram/README.md`):** `2LAutomatedProgram/README.md`
explicitly states (README.md:65-68) that `control_gui.py`'s
`RELAY_LABELS` "has **not** been updated" for ProcedureV3: it still shows
relay 3 as `"V3 (R3)"`, but in ProcedureV3 relay 3 is `LCV` (liquid
control valve) — `V3` moved off relay 3 entirely (it's now unwired,
listed "N/A" and seeded to relay 19 in the automated program's config).
ProcedureV3 also added relays 17 (`GCV`), 18 (`HFGV`), and
provisionally 19-21 (`V3`, `R1`'s `V7`, `R2`'s `V8`), none of which
have entries here. This mismatch is **intentionally left unreconciled**
and is actively monitored: `2LAutomatedProgram/tests_manual/
smoke_check_components_yaml.py` parses `RELAY_LABELS` directly out of
this file via `ast` (without importing the whole PySide6 GUI — see its
`_load_relay_labels`-style helper around
`smoke_check_components_yaml.py:51-56`) and diffs it against
`components.yaml`'s relay map, reporting mismatches as warnings so the
drift stays visible until someone reconciles it. **Do not "fix" this by
editing `RELAY_LABELS` without also checking what
`tests_manual.smoke_check_components_yaml` expects** — the mismatch is
deliberately tracked, not accidental breakage.

## 3. `Modbus/`

- **`modbus.py`** — the original, fully-commented (by Donnelly) console
  script for relay control over Modbus TCP. Hardcoded config
  (modbus.py:7-10): `mod_1_ip = "192.168.1.201"`, `mod_2_ip =
  "192.168.1.202"`, `port = 502`, `mod_id = 1`. `control_relay(channel_in,
  control_action)` (modbus.py:29-83) builds a Modbus function-code-05
  ("Write Single Coil") frame via `fc05()` (modbus.py:21-26), opens a
  fresh TCP socket per call, sends, reads the response, and closes the
  socket every time. Supports `"ON"`, `"OFF"`, and — unlike
  `control_gui.py`'s adapted version — `"TOGGLE"` (`0x55, 0x00`,
  modbus.py:50-52). Its `if __name__ == "__main__"` block
  (modbus.py:86-126) is an interactive REPL: `TURN ON 2`, `TURN OFF 2`,
  `TURN TOGGLE 2`, `EXIT`/`QUIT`. Per Donnelly's own README, "this has
  been replaced by the gui with regards to how the modbus is
  controlled" — kept only as a reference for the wire protocol.
  `control_gui.py`'s `control_relay`/`_fc05` (control_gui.py:102-199) is
  an adapted copy of this logic (persistent connections + a lock,
  no TOGGLE support, run on background threads instead of blocking on
  `input()`).
- **`diagnose_modules.py`** — a standalone diagnostic script (not
  imported by anything else) for comparing Module 1 vs Module 2 relay
  controller latency/reliability, written because "observed command lag
  only shows up on Module 1" (module docstring, diagnose_modules.py:1-22).
  It (1) pings both module IPs, (2) does a rapid real ON/OFF toggle burst
  (`NUM_TOGGLES = 20`) against one test relay per module
  (`MOD_1_TEST_RELAY = 1`, `MOD_2_TEST_RELAY = 17`, diagnose_modules.py:34-35),
  timing each round-trip, (3) reads back the coil state via Modbus
  function code 01 (`_fc01`, diagnose_modules.py:49-56) immediately
  after each write to detect firmware-side write queuing (a
  commanded-vs-reported-state mismatch). **This physically toggles
  relays 1 and 17 for real** — the docstring explicitly warns not to run
  it unless nothing load-bearing is hooked to those two relays. Always
  ends by forcing both test relays OFF as a safety net regardless of the
  toggle count's parity.

## 4. `DAQ/`

All DAQ scripts talk to a National Instruments cDAQ chassis via
`nidaqmx`, addressing modules by their NI-MAX-assigned slot names
(`cDAQ1Mod<N>`). None of them import from each other; each is a
standalone script/class, generally run directly for one-off testing
rather than imported by the GUI. Per Donnelly's README these correspond
to physical chassis modules 1 through 5, left to right.

- **`analogInput.py`** — Module 1, voltage input. Bare script: opens
  `cDAQ1Mod1/ai0`, reads one voltage sample, prints it. No class, no
  loop.
- **`dynam_pres.py`** — Module 1, dynamic pressure (voltage→Torr),
  **class-based**. `PressureSensor` (dynam_pres.py:3-31): constructor
  takes `channel="cDAQ1Mod1/ai0"` and `sensitivity_mv_per_psi=10.22`;
  computes `multiplier = (1000.0 / sensitivity_mv_per_psi) * 51.71493`
  (Volts→Torr). Has `.zero()` (captures a baseline offset voltage) and
  `.read_torr()` (reads, subtracts offset, multiplies). `__main__` block
  instantiates, zeroes, and reads once.
- **`dynOverTime.py`** — Module 1, dynamic pressure, **bare-script,
  no class**, but is the version whose constants are explicitly cited
  by `2LAutomatedProgram/hardware/dpt.py`. Module-level constants
  (dynOverTime.py:3-5):
  ```
  SENSITIVITY_MV_PER_PSI = 10.22
  PSI_TO_TORR = 51.71493
  MULTIPLIER_TORR = (1000.0 / SENSITIVITY_MV_PER_PSI) * PSI_TO_TORR
  ```
  Opens `cDAQ1Mod1/ai0`, takes two sequential reads (`voltage_offset`,
  then `raw_voltage`), computes `dynamic_pressure_torr = (raw_voltage -
  voltage_offset) * MULTIPLIER_TORR`, prints both the baseline offset
  (mV) and the pressure change (Torr). Functionally near-identical to
  `dynam_pres.py`'s class, just without a reusable object — this is the
  one directly cross-referenced from the automated program (see §7);
  Donnelly's own README admits he wasn't sure which of the two dynamic-
  pressure scripts was "the correct one" (DonnellyReadME.txt:45-48).
- **`analogOutput.py`** — Module 2, current output (4-20 mA loop
  simulation). `set_output_current(device_name, channel, current_ma)`
  (analogOutput.py:4-32) configures an `ao_current_chan` on
  `cDAQ1Mod2/ao0` with hardware range 0-20 mA, writes the value, then
  blocks on `input()` until the user presses Enter before releasing the
  channel. `__main__` prompts for a value 4.0-20.0 mA. (Donnelly's
  README refers to this file as `AnalogOutput.py`, capitalized — the
  actual filename on disk is lowercase `analogOutput.py`; see §8.)
- **`digitalOutput.py`** — Module 4, relay test (despite the filename,
  this drives a **relay module**, not a general digital output — the
  in-file comment says so explicitly, digitalOutput.py:59-60 area of
  Donnelly's README). `test_relay_module(slot, channel)`
  (digitalOutput.py:4-31) opens `cDAQ1<slot>/port0/line<channel>`,
  writes `True` (closes relay, 5s hold), then `False` (opens relay, 2s
  hold), printing prompts to physically verify continuity with a
  multimeter. `__main__` hardcodes `target_slot = "Mod4"`,
  `target_line = 0`.
- **`temp.py`** — Module 3, RTD temperature. `read_rtd_on_demand()`
  (temp.py:11-44) configures an `ai_rtd_chan` on `cDAQ1Mod3/ai0`
  (PT_3851 RTD type, 4-wire, 1 mA excitation, 0-100°F range,
  `r_0=100.0` Ω), then reads 5 on-demand samples at 1 Hz, printing each.
- **`voltageOut.py`** — Module 5, high-voltage-supply setpoint output.
  Hardcoded `device_channel = "cDAQ1Mod5/ao0"`, `target_kV = 0`
  (voltageOut.py:6-8), converts to an analog voltage via
  `target_voltage = target_kV * (5.1 / 15)` (NI 9263 fixed ±10V range),
  writes it once. Per Donnelly's README this is what feeds the HVPS
  (High-Voltage Power Supply) kV setpoint, and "Ben has this
  implemented into the main code by just inputting a value into the
  GUI" — i.e. the automated program's ignition/HVPS handling
  (`hardware/hvps_ignition_stub.py`) reimplements this pattern rather
  than importing this script directly.

## 5. `Pressure Sensors/`

Full directory listing (excluding `__pycache__`):
`baritron.py`, `baritronMensorClasses.py`, `calibrateGauges.py`,
`calibration_data_20260721_153802.csv`, `mensornew.py`,
`omegaPSensor.py`, `runGages.py`, `wallaceTiernanGauge.py`.

- **`baritronMensorClasses.py`** — the central gauge-driver module, and
  the one file `2LAutomatedProgram/hardware/sensors.py` imports
  directly (see §7). Defines:
  - **`BaratronGauge`** (lines 9-60): MKS Baratron over RS-232.
    `__init__(port_input: int)` maps a zero-indexed offset to
    `COM{port_input+1}` (e.g. `3` → `COM4`). Serial settings: 9600 baud,
    7 data bits, odd parity, 1 stop bit, 5s timeout. `read_pressure()`
    sends `?AV1\r`, reads until `\r`, parses the reply as a float
    (Torr). Returns `None` on any serial or parse error (never raises).
  - **`MensorCPT6100Gauge`** (lines 63-132): Mensor CPT6100 pressure
    transducer over RS-232. `__init__(port="COM1", address="*",
    native_unit="kpa")`. Serial settings: 57600 baud, 8N1, 1.5s timeout.
    `read_raw()` sends `#{address}?\r`, parses the second
    whitespace-separated token of the reply as a float.
    `read_pressure_torr()` multiplies by a unit table
    `TO_TORR_MULTIPLIERS` (psi/bar/kpa/atm/torr, lines 67-73).
  - **`OmegaGauge`** (lines 135-313): reads an OMEGA digital pressure
    gauge's 5-digit 14-segment LED display via USB webcam + brightness
    thresholding (not OCR/EasyOCR — that approach lives in the
    superseded `omegaPSensor.py`, see below). Each segment's pixel
    patch is sampled and compared against a per-digit adaptive
    brightness cutoff (`REL_THRESHOLD = 0.15`, `MIN_ON_BRIGHTNESS =
    30`) to decide which segments are lit, then matched against
    `DIGIT_MAP` (0-9 patterns). `read_pressure()` composes the 5 digits
    into a `DDD.DD`-style value and applies a sign if the calibrated
    negative-sign segment is lit. Requires a calibration file
    (`segment_coords.json`, default path resolved as
    `Path(__file__).resolve().parents[2] / "OmegaPressureReader" /
    "segment_coords.json"` — i.e. **outside** `2LManualProgram/`
    entirely, at the repo root's `OmegaPressureReader/`; that
    directory's presence/absence was not verified as part of this
    review). Three ways to build that file, all in this module:
    `run_omega_calibration` (fully manual, 70 clicks), `run_omega_calibration_edit`
    (click-to-nudge existing points), and `run_omega_calibration_auto`
    (5-click auto-templated — the one wired into `control_gui.py`'s
    "Calibrate..." button).
  - Module-level constants `OMEGA_SEG_TEMPLATE`,
    `_OMEGA_FILL`, `_OMEGA_HEIGHT_PER_PITCH`, `_OMEGA_SIGN_OFFSET`
    (lines 540-560) encode the fitted geometry of the OMEGA font used by
    the auto-calibration path.
  - `__main__` block (lines 722-757) does one read of all three gauges
    in sequence, printing results.

- **`baritron.py`** — Donnelly's original, non-class Baratron reader
  (`read_baratron_pressure(port_input)`, lines 3-45), functionally
  identical to `BaratronGauge` above minus the class wrapper. Per
  Donnelly's README, this was superseded by the class in
  `baritronMensorClasses.py` and is kept only as a simple standalone
  reference. `__main__` hardcodes `port_input=3` (COM4).

- **`mensornew.py`** — same relationship for the Mensor: a bare
  `read_cpt6100(port="COM1", address="*")` function
  (lines 4-45), superseded by `MensorCPT6100Gauge`.

- **`omegaPSensor.py`** — an **older, different** approach to reading
  the OMEGA gauge: uses `easyocr.Reader(['en'])` to OCR a cropped
  region of the camera frame (hardcoded crop `x,y,w,h = 0,91,412,132`,
  omegaPSensor.py:24), with a hand-rolled loop of confidence/format
  heuristics to reject bad OCR reads. Not referenced by
  `baritronMensorClasses.py`, `control_gui.py`, or anything else found
  in this review — it predates the segment-brightness `OmegaGauge`
  class and appears to be dead/superseded code left in place (adds an
  `easyocr` dependency not needed by anything actually wired up). Not
  mentioned in `DonnellyReadME.txt` at all.

- **`wallaceTiernanGauge.py`** — a large (~800 line), heavily-commented
  module for reading a **Wallace & Tiernan analog dial gauge** (mmHg)
  via webcam, entirely independent of the OMEGA/Baritron/Mensor code.
  Not mentioned anywhere in `DonnellyReadME.txt` and **not imported by
  `control_gui.py`** — it has no panel in the manual GUI at all,
  despite being fully-featured. Key pieces:
  - Corrects for camera tilt by fitting an ellipse to clicked points
    around the dial's tick ring and warping it to a true circle
    (`_build_flatten_matrix`, lines 93-130) — deliberately click-based
    rather than auto-detected, because Hough/contour auto-detection was
    found unreliable on this gauge (module docstring, lines 12-16).
    Note the file's own comment about a **previous bug**: `cv2.fitEllipse`
    returns `(width, height)` where `width` is usually the *minor* axis,
    not major — a prior version's sanity check compared the wrong axis
    and silently disabled tilt correction on every genuinely tilted
    dial (`_ellipse_axes` docstring, lines 65-90). This is already
    fixed in the current code but is a useful trap to know about if
    this file is ever touched again.
  - Needle angle is found via a polar/Radon-style projection
    (`_needle_polar_mask`/`_needle_score`, lines 608-635) rather than
    line detection, after glare removal (`_remove_glare`, inpainting)
    and local contrast flattening (`_enhance_contrast`, divide-by-blur
    + CLAHE).
  - `WallaceTiernanGauge` class (lines 542-699): `read_pressure()`
    grabs `SMOOTHING_FRAMES = 5` frames, median-stacks them, locates
    the needle, and maps its angle to mmHg via a calibration fit
    (`slope`/`intercept`/`ref_angle` loaded from a JSON file). Requires
    a pre-existing calibration file (raises `FileNotFoundError`
    otherwise) — no auto-calibration fallback baked into the class
    itself, though `run_dial_calibration()` (module-level function,
    lines 332-535) and `run_live_view()` (live annotated preview +
    'c' to recalibrate, lines 730-809) provide the full interactive
    workflow when run as `__main__`.
  - **Not integrated with `2LAutomatedProgram` at all** — no reference
    to a Wallace & Tiernan gauge was found in
    `2LAutomatedProgram/hardware/sensors.py`.

- **`calibrateGauges.py`** — interactive cross-calibration script that
  steps through operator-controlled pressure points and linearly fits
  the Mensor and OMEGA readings against the Baratron (`REFERENCE_NAME =
  "Baratron"`, line 30), treating the Baratron as ground truth. Notably
  it **also imports `Modbus/modbus.py`'s `control_relay`**
  (`from modbus import control_relay`, line 28, via a `sys.path.insert`
  onto `2LManualProgram/Modbus`, lines 25-26) to auto-open/close a
  configurable set of solenoid valves before/after calibration
  (`DEFAULT_VALVE_RELAYS = {"SPTV": 11, "PVV": 12, "LIPV": 13}`, lines
  34-38 — relay numbers matching `control_gui.py`'s `RELAY_LABELS`).
  Saves raw readings to a timestamped CSV (`calibration_data_<ts>.csv`
  — the same naming pattern as the checked-in
  `calibration_data_20260721_153802.csv`, which is an artifact of a
  past calibration run, header-only in the version reviewed: `Step,
  Baratron,Mensor,Omega` with no data rows), plots a linear fit per
  gauge vs. the Baratron with `matplotlib`, and writes fit coefficients
  to a JSON file. Uses `concurrent.futures.ThreadPoolExecutor` to read
  all connected gauges in parallel (`read_all_gauges`, lines 107-130).
  This script directly uses `Modbus/modbus.py`, **not** the connection-
  pooled/locked version in `control_gui.py` — running it at the same
  time as `control_gui.py` risks the same kind of overlapping-connection
  issue `control_gui.py`'s own comments warn about (control_gui.py:113-115).

- **`runGages.py`** — the original, simplest smoke-test script that
  first proved the classes in `baritronMensorClasses.py` could be
  called externally (Donnelly's README: "This program was the first
  program that called the classes... shows basic steps to call
  classes"). Reads Baratron + Mensor once each and prints the delta
  between them. Does not touch OMEGA or relays.

- **`calibration_data_20260721_153802.csv`** — a data artifact (header
  row only in the reviewed version) from a past run of
  `calibrateGauges.py`; not code, safe to ignore/clean up as clutter if
  a future session is doing repo hygiene.

## 6. The `.hardware.lock` file

`2LManualProgram/.hardware.lock` (repo root path:
`2LManualProgram/.hardware.lock`) holds an OS-level advisory byte-range
lock while either program has real hardware open — its text contents are
inert (advisory locks aren't reflected in file *contents*), the file just
needs to exist for both sides to lock a byte range of it.

**Fixed 2026-08-25 — until then `control_gui.py` did not actually take
this lock.** A full-text search of `2LManualProgram/` used to turn up
only the `.hardware.lock` file itself and the *unrelated* in-process
`_relay_lock = threading.Lock()` in `control_gui.py` (control_gui.py:116)
and similar `threading.Lock` usage in
`baritronMensorClasses.py`/`wallaceTiernanGauge.py` (their own internal
serial/camera-access synchronization) — nothing under `2LManualProgram/`
opened, `msvcrt.locking`'d, `fcntl.flock`'d, or in any way acquired
`2LManualProgram/.hardware.lock`, even though
`2LAutomatedProgram/hardware/instance_lock.py`'s own module docstring and
`2LAutomatedProgram/README.md` both stated as fact that it did. The
*design intent* was always mutual exclusion between the two programs via
this shared file; only the automated side actually implemented its half.

**This is now fixed.** `2LManualProgram/GUI/hardware_lock.py` is a new,
small, standalone module — a copy of `instance_lock.py`'s `HardwareLock`/
`HardwareBusyError` classes and locking mechanism (same file path, same
`msvcrt`/`fcntl` byte-range approach), kept standalone rather than
imported from `2LAutomatedProgram` so this program still runs with
nothing from `2LAutomatedProgram` on disk. `control_gui.py`'s
`if __name__ == "__main__":` block now acquires this lock right after
constructing `QApplication` (mirroring `2LAutomatedProgram/main.py`'s
exact pattern: acquire → `QMessageBox.critical` + exit on
`HardwareBusyError` → build and show the window → release in a `finally`
around `app.exec()`). Importing `control_gui` as a module — which
`2LAutomatedProgram/hardware/relay_link.py` does, to reuse
`control_relay()` — does **not** touch the lock; only running
`control_gui.py` as a script (`if __name__ == "__main__":`) does, which
is what avoids the automated program self-deadlocking against its own
lock when its real-hardware relay backend imports `control_gui`.

Verified in `2LAutomatedProgram/hardware/instance_lock.py`:
- `_LOCK_PATH = Path(__file__).resolve().parent.parent.parent /
  "2LManualProgram" / ".hardware.lock"` (instance_lock.py:21) — the
  automated program computes the lock path by walking up from its own
  `hardware/` directory, so it always points at
  `2LManualProgram/.hardware.lock` regardless of what's actually in
  that directory. `2LManualProgram/GUI/hardware_lock.py` computes the
  same absolute path from the other direction (one parent up from
  `GUI/`), so both sides lock the identical file.
- `HardwareLock.acquire()` (instance_lock.py:39-52) opens that path in
  `"a+"` mode and takes an OS byte-range lock (`msvcrt` on Windows,
  `fcntl.flock` on POSIX — `_os_lock`, instance_lock.py:65+), raising
  `HardwareBusyError` with a "hardware already in use" message if the
  lock is already held. `main.py` acquires this lock unless run with
  `--simulate` (`main.py:34`, `main.py:23`); `control_gui.py` acquires it
  unconditionally (it has no simulate mode).

**For future sessions:** if you ever change the locking mechanism on one
side, change it on the other too — `instance_lock.py` and
`hardware_lock.py` are two independent copies of the same protocol by
design (see the standalone-import rationale above), and they only work
as a pair if both agree on how the lock is taken.

## 7. Cross-repo connections (summary — read this before touching either program)

Four concrete couplings exist between `2LAutomatedProgram/` and
`2LManualProgram/`. Breaking any of these will break the *other*
program, often silently (import errors only surface when the relevant
code path actually runs, e.g. non-`--simulate` mode).

1. **Shared hardware lock file — `2LManualProgram/.hardware.lock`**
   - Path is computed in `2LAutomatedProgram/hardware/instance_lock.py:21`
     as three parents up from that file, landing in `2LManualProgram/`.
   - `2LAutomatedProgram/main.py` acquires an OS lock on this file
     before driving live hardware (`main.py`, `HardwareLock().acquire()`).
   - **As of 2026-08-25 (see §6), `2LManualProgram/GUI/control_gui.py`
     also acquires this lock**, via the standalone
     `2LManualProgram/GUI/hardware_lock.py` module — mutual exclusion is
     now actually enforced from both sides, not just documented.
   - If you rename/move `2LManualProgram/`, or delete the lock file,
     `2LAutomatedProgram/hardware/instance_lock.py`'s `_LOCK_PATH` breaks
     (it will just create a new empty file at the computed path, so this
     fails soft, not hard — but silently defeats the locking's purpose if
     the path no longer matches where `2LManualProgram/GUI/hardware_lock.py`
     looks). If you move one side's lock path computation, move the
     other's the same way.

2. **Shared DPT calibration constant — 10.22 mV/psi**
   - Lives in `2LManualProgram/DAQ/dynOverTime.py:3`
     (`SENSITIVITY_MV_PER_PSI = 10.22`) and is duplicated (not
     imported) as `DEFAULT_SENSITIVITY_MV_PER_PSI = 10.22` in
     `2LAutomatedProgram/hardware/dpt.py:58`, explicitly commented there
     as "from `2LManualProgram/DAQ/dynOverTime.py`"
     (dpt.py:9-10, dpt.py:56).
   - Also present (same value) in `2LManualProgram/DAQ/dynam_pres.py`'s
     `PressureSensor.__init__` default parameter — the two manual-side
     DPT scripts agree with each other and with the automated side.
   - **If the physical DPT sensor is ever recalibrated, this constant
     must be updated in `2LAutomatedProgram/hardware/dpt.py` — updating
     only `2LManualProgram/DAQ/dynOverTime.py` (or vice versa) will
     silently desynchronize the two programs' pressure math**, since
     there is no shared import, just a manually-kept-in-sync literal.

3. **Lazy gauge-class import — `baritronMensorClasses.py`**
   - `2LAutomatedProgram/hardware/sensors.py` defines
     `_PRESSURE_SENSORS_DIR = Path(__file__).resolve().parent.parent.parent
     / "2LManualProgram" / "Pressure Sensors"` (sensors.py:23-25) and
     `_import_gauges()` (sensors.py:28-32) inserts that directory onto
     `sys.path` and does `import baritronMensorClasses as g` — a plain
     top-level import of the module by filename, not a package import,
     so `2LManualProgram/Pressure Sensors/` must remain importable as a
     flat module directory (no `__init__.py`, no package rename).
   - This import is **lazy** (only triggered when `SensorHub` builds a
     real, non-simulated gauge — see `_import_gauges` callers in
     `sensors.py`), which is why `--simulate` mode and the automated
     program's config-only tests don't need `pyserial`/`opencv-python`/
     `numpy` installed.
   - `SensorHub`'s `_DEFAULT_CONFIG` (sensors.py:37-41) mirrors
     `control_gui.py`'s `SensorPanel` construction defaults exactly
     (`baritron: port_input=3`, `mensor: port="COM1", address="*",
     native_unit="kpa"`, `omega: camera_index=1`) — the comment at
     sensors.py:35-36 says so explicitly. **If you change
     `control_gui.py`'s default sensor config fields (e.g. default COM
     port), update `SensorHub._DEFAULT_CONFIG` in
     `2LAutomatedProgram/hardware/sensors.py` to match, or the two
     programs will default to different hardware addresses.**
   - Classes actually consumed: `BaratronGauge`, `MensorCPT6100Gauge`,
     `OmegaGauge` — **not** `WallaceTiernanGauge` (that gauge is unused
     by the automated program; see §5).
   - Renaming/moving `baritronMensorClasses.py`, or changing its class
     constructor signatures (`BaratronGauge.__init__`,
     `MensorCPT6100Gauge.__init__`, `OmegaGauge.__init__`,
     `.read_pressure()`, `.read_pressure_torr()`), will break
     `2LAutomatedProgram/hardware/sensors.py` at the point a real gauge
     is first read (not at import time / not in `--simulate`).

4. **Stale `RELAY_LABELS`**
   - `2LManualProgram/GUI/control_gui.py:210-231` defines the relay
     number → name map for ProcedureV2-era wiring (relay 3 = `V3`, no
     entries for 17-28/29-32 minus the ones listed).
   - ProcedureV3 (current) moved relay 3 to `LCV`, added `GCV` (17),
     `HFGV` (18), and provisionally placed unwired `V3`/`V7`/`V8` on
     19-21 — none reflected here. See §2's Staleness paragraph for
     full detail.
   - `2LAutomatedProgram/tests_manual/smoke_check_components_yaml.py`
     parses `RELAY_LABELS` out of this file via `ast` (without
     importing PySide6) and **warns** (not fails) on mismatches against
     `2LAutomatedProgram/components.yaml`'s relay map. This is a
     deliberately-tolerated, tracked discrepancy — **do not silently
     "fix" `RELAY_LABELS` to make the warning go away** without
     understanding both sides' relay maps; a mismatch there is Michael's
     GUI (unmaintained), not a bug to patch reflexively.

## 8. Known issues / stale bits for future cleanup

- ~~`.hardware.lock` is not actually shared in practice~~ **Fixed
  2026-08-25** (§6) — `2LManualProgram/GUI/control_gui.py` now acquires
  the same lock via the new `2LManualProgram/GUI/hardware_lock.py`
  module. Mutual exclusion is enforced from both sides; no longer a gap.
- **`RELAY_LABELS` in `control_gui.py` is stale for ProcedureV3** (§2,
  §7.4) — deliberately tracked via `smoke_check_components_yaml`, not
  yet reconciled.
- **Two competing "dynamic pressure" scripts** (`dynam_pres.py` vs.
  `dynOverTime.py`) with near-identical logic; Donnelly's own README
  says he wasn't sure which was authoritative
  (DonnellyReadME.txt:45-48). The automated program's `dpt.py` cites
  `dynOverTime.py` specifically as its calibration source, which
  functionally answers Donnelly's question — but the two manual-side
  scripts remain undeduplicated.
- **Two OMEGA-gauge implementations**: the OCR-based
  `omegaPSensor.py` (uses `easyocr`) appears to be fully superseded by
  the segment-brightness `OmegaGauge` class in
  `baritronMensorClasses.py`, which is the one actually wired into
  `control_gui.py` and imported by `2LAutomatedProgram`. Nothing in the
  reviewed code imports `omegaPSensor.py`; it's a dependency-adding
  dead file if a future cleanup pass wants to prune it (out of scope
  for this handoff to modify).
- **`WallaceTiernanGauge` is fully implemented but orphaned** — a
  substantial, carefully-commented driver (`wallaceTiernanGauge.py`,
  ~800 lines) with its own calibration wizard and live-view tool, but
  it has no panel in `control_gui.py`'s GUI and is not imported by
  `2LAutomatedProgram/hardware/sensors.py`. Whether the physical
  Wallace & Tiernan gauge is even still in use on the rig was not
  determinable from the code alone.
- **`baritron.py`, `mensornew.py`, `runGages.py`** are all explicitly
  documented by Donnelly as superseded-but-kept-for-reference; they
  duplicate logic now living in `baritronMensorClasses.py` and are safe
  to treat as historical/reference-only, not live code paths.
- **Filename casing discrepancy vs. `DonnellyReadME.txt`**: the README
  refers to `AnalogOutput.py` (capital A); the file on disk is
  `analogOutput.py` (lowercase a). Cosmetic, but a literal
  case-sensitive path lookup based on the README text would fail on
  Linux/macOS (works on Windows, where this repo lives, since NTFS is
  case-insensitive by default).
- **`DonnellyReadME.txt` omits several files entirely** that exist in
  the current tree: `GUI/control_gui.py` (the whole manual GUI, likely
  written/expanded after Donnelly's README was last updated),
  `Modbus/diagnose_modules.py`, `Pressure Sensors/wallaceTiernanGauge.py`,
  `Pressure Sensors/omegaPSensor.py`, `Pressure Sensors/calibrateGauges.py`,
  and the `calibration_data_*.csv` artifact. None of these are
  documented in his handoff note; this document is the more current
  source for them.
- **Hardcoded IPs/ports/COM ports throughout, no config file**:
  `192.168.1.201`/`192.168.1.202`:502 (relay modules, duplicated
  identically in `modbus.py`, `diagnose_modules.py`, and
  `control_gui.py`); `COM1` (Mensor default), `COM4`
  (Baratron, via `port_input=3`); `cDAQ1Mod1..5` (DAQ chassis slots,
  one hardcoded slot per script in `DAQ/`); camera index `1` (OMEGA
  default). Any hardware move/reassignment requires hand-editing
  multiple files in parallel with no single source of truth (contrast
  with `2LAutomatedProgram`, which centralizes this kind of thing in
  `components.yaml`).
- **Tracked `.pyc` files** (known, deliberate quirk — do not touch):
  `2LManualProgram/GUI/__pycache__/*.pyc` and
  `2LManualProgram/Pressure Sensors/__pycache__/*.pyc` are committed to
  git (confirmed via `git ls-files`), including multiple Python-version
  variants (`cpython-311`, `cpython-313`, `cpython-314`) for the same
  source files. This is intentionally left in place pending Michael's
  sign-off to untrack them — not a bug to fix unilaterally.
- **`calibrateGauges.py` bypasses `control_gui.py`'s connection
  pooling/locking** (§5) — it imports `Modbus/modbus.py`'s
  unpooled, per-command-socket `control_relay` directly, so running it
  concurrently with `control_gui.py` risks the same overlapping-
  connection backlog issue `control_gui.py`'s own code comments warn
  about (control_gui.py:113-115). Not observed to fail, just an
  unreconciled inconsistency between the two relay-control code paths.
- **`_archive/2LManualProgram/DAQ/oldDaq.py`** exists as previously-
  archived scratch code, out of scope for this document (per the task
  instructions) but worth knowing it's there if searching for "old"
  DAQ variants.
