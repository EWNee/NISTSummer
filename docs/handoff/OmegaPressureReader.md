# `OmegaPressureReader/` — Handoff Reference

Standalone, single-purpose tool: reads an OMEGA static pressure gauge's physical
14-segment display via a USB camera and computer-vision segment decoding,
because that gauge exposes no digital/serial output. Not part of either main
GUI codebase's import graph directly — see "Cross-repo connection" below for
how it actually gets consumed.

## 1. What this is and why it exists

Per `OmegaPressureReader/README.txt:1-10` (written by Benjamin A. Smith,
6/25/2026, for the combustion chamber test setup): a USB camera is aimed at
the OMEGA gauge's 14-segment numeric display. A coordinate point is placed on
each segment; brightness in a small patch around that point is compared
against a relative threshold to decide if the segment is lit. The pattern of
lit segments per digit is packed into a 14-bit value and looked up in a
digit-map to recover 0-9. Five digits are combined into an `XXX.XX` Torr
reading.

Two problems drove the design, per the README and the in-code comments:
- The display's refresh was slow enough that segments were sometimes caught
  mid-transition (partially lit). Fixed in software via **area-averaging**
  (`SAMPLE_RADIUS` patch, not a single pixel) and a **relative** threshold
  (fraction of that digit's own peak brightness, not an absolute cutoff) —
  see `REL_THRESHOLD` / `MIN_ON_BRIGHTNESS` in `readOMEGA.py`.
- Ambient lighting / glare made segments hard to distinguish. Fixed
  physically: "remove lighting from camera, place the camera-display
  apparatus in a dark box" (`README.txt:10`). `OMEGACameraMount/` (section 5)
  is the hardware that holds the camera at a fixed offset from the display
  inside that enclosure — calibration coordinates are only valid as long as
  the camera-to-display geometry doesn't shift, which is why there's a whole
  edit-mode / arrow-key-shift workflow for re-aligning after the mount is
  bumped.

The 14-segment layout and each segment's letter (`a`-`n`) are diagrammed in
`readOMEGA.py:11-38` as an ASCII art comment — segments `a-f` are the outer
perimeter, `g`/`h` are the split middle bar, `i/j` the vertical cross bars,
`k/l/m/n` the four corner diagonals. Only `a-f`, `g`, `h` (and `i/j` for the
digit "1") are actually used by `_DIGIT_MAP` — diagonals `k/l/m/n` are
calibrated/sampled but only ever appear in the digit-0 pattern (`_L|_N`) and
are otherwise vestigial for decoding purposes.

## 2. `readOMEGA.py` — core OCR logic

Single-file module, no CLI argparse — **behavior is controlled by module-level
boolean flags edited directly in the source** (`readOMEGA.py:41-45`) before
running `python readOMEGA.py` directly:

| Flag | Default | Effect |
|---|---|---|
| `CALIBRATION` | `False` | Runs `run_calibration()`: click-to-set all 70 points (5 digits x 14 segs) from scratch. |
| `CALIBRATION_EDIT` | `False` | Runs `run_calibration_edit()`: nudge individual points or arrow-key-shift all points together; ignored if `CALIBRATION` is `True`. |
| `DEBUG` | `True` | Overlays green/red dots per segment (on/off) and decoded digit labels; mouse clicks print cursor coords to terminal. |

Tunable constants (`readOMEGA.py:77-81`, documented in README's
`--- INPUT PARAMETERS ---` section and matching the actual code):
- `REL_THRESHOLD = 0.35` — fraction of a digit's peak brightness a segment
  must reach to count as ON.
- `MIN_ON_BRIGHTNESS = 30` — absolute floor; if the brightest segment in a
  digit is below this, the whole digit is treated as off/invalid.
- `SAMPLE_RADIUS = 2` — half-width in px of the averaged patch per segment
  point (2 → 5x5 patch).

Key functions:
- `load_coords() -> list` (`:84`) — reads `COORDS_FILE`
  (`Path(__file__).parent / "segment_coords.json"`) and expects the JSON to
  be **a bare list** of 5 digit-lists, each a list of `[x, y]` pairs; converts
  each pair to a tuple. Raises `SystemExit(1)` if the file doesn't exist.
- `save_coords(coords)` (`:93`) — writes that same bare-list shape back out.
- `readOMEGA(gray, segment_coords) -> float | None` (`:122`) — the main
  decode entry point: samples all segments per digit via `_read_digit`,
  decodes each via `_decode_segments`/`_DIGIT_MAP`, returns `None` if any
  digit fails to decode (`-1` in the digit-map lookup), else combines the 5
  digits into `d0*100 + d1*10 + d2 + d3*0.1 + d4*0.01`.
- `_read_digit(gray, digit_coords) -> tuple[int, list[float]]` (`:110`) —
  samples brightness at all 14 points, applies `REL_THRESHOLD`/
  `MIN_ON_BRIGHTNESS`, returns the packed 14-bit `seg_val` and the raw
  brightness list.
- `_sample_segment(gray, x, y) -> float` (`:103`) — mean brightness of the
  `SAMPLE_RADIUS`-sized patch centered at `(x, y)`.
- `run_calibration(cap)` (`:159`) / `run_calibration_edit(cap)` (`:226`) —
  OpenCV windows driving the click-to-calibrate / click-to-edit workflows
  described in the README's STEP 1/STEP 3.
- `main()` (`:320`) — opens camera index 1, falls back to index 0; dispatches
  to calibration/edit/debug-read mode based on the flags above. On a failed
  read in the interactive `'r'`-key debug flow, saves a timestamped frame to
  `failed_reads/failed_read_<timestamp>.jpg` (`:374-377`).

**IMPORTANT SCHEMA MISMATCH FOUND**: `load_coords()` here expects a bare
5-element list (`[[pt]*14, [pt]*14, ...]`), but the `segment_coords.json`
currently on disk (last written 2026-07-23, see section 4) is a **dict**
`{"digits": [...], "sign": [...]}` — the newer schema produced by the
reimplementation in `2LManualProgram/Pressure Sensors/baritronMensorClasses.py`
(section 6). Feeding today's `segment_coords.json` through this file's
`load_coords()` does not raise cleanly: iterating a dict yields its string
keys (`"digits"`, `"sign"`), so `[tuple(pt) for pt in digit]` iterates
characters of those strings and produces garbage single-character tuples,
which then breaks with a `ValueError` (can't unpack tuple of length 1 into
`x, y`) inside `_sample_segment`'s caller. **`readOMEGA.py` cannot currently
read the live `segment_coords.json` as-is** — see section 7/status.

## 3. `mainRoutine.py` — polling/logging entry point

Imports `readOMEGA` and `load_coords` from `readOMEGA.py` (`mainRoutine.py:11`)
rather than reimplementing decode logic — it is a thin polling wrapper, not an
alternate reader. Same schema mismatch as above applies transitively (it calls
the same `load_coords()`).

Config is again module-level constants, no CLI args (`mainRoutine.py:14-15`):
- `POLL_RATE_HZ = 20` — readings per second.
- `DURATION_S = 20` — total run time in seconds; `n_samples = DURATION_S * POLL_RATE_HZ`.

Loop behavior (`main()`, `:21-86`): opens camera index 1 (falls back to 0),
loads coords once, then for `n_samples` iterations grabs a frame, decodes via
`readOMEGA()`, and:
- On success: records the value, `carried = 0`.
- **On failure** (`readOMEGA()` returns `None` — i.e. any digit's brightness
  pattern didn't match `_DIGIT_MAP`): carries forward `last_value` from the
  previous successful read, `carried = 1`. If there is no previous value yet,
  logs `None` for that row. Unlike `readOMEGA.py`'s interactive debug mode,
  **`mainRoutine.py` does not save anything to `failed_reads/`** — that only
  happens in `readOMEGA.py main()`'s manual `'r'`-key path. Timing is
  maintained with `time.monotonic()` and a sleep to hit `POLL_RATE_HZ`,
  independent of decode failures.
- `Ctrl+C` stops early but still writes out whatever rows were collected
  (`except KeyboardInterrupt` at `:69`, falls through to the CSV write).

Output: `loggedOMEGAReadings/omega_<YYYYMMDD_HHMMSS>.csv`
(`OUTPUT_DIR = Path(__file__).parent / "loggedOMEGAReadings"`, `:18`), columns
`timestamp` (ISO 8601 with milliseconds), `pressure_torr`, `carried` (1 if
carried over from a failed read). This directory does not currently exist in
the repo (archived — see section 7); it is recreated on first successful run
via the plain `open(out_path, 'w', ...)` call, which will raise
`FileNotFoundError` if `loggedOMEGAReadings/` doesn't exist — **note there is
no `mkdir` call anywhere in `mainRoutine.py`**, so the directory must exist
(or be recreated, e.g. `mkdir OmegaPressureReader/loggedOMEGAReadings`) before
running it for the first time after the archive.

## 4. `segment_coords.json` — calibration data

Per README (`:17`): "auto-generated, do not edit by hand." Produced by the
calibration flows and consumed by the decode flows in both this directory and
`2LManualProgram`.

**Actual current schema on disk** (last modified 2026-07-23, per directory
listing) is a JSON object, not the bare list `readOMEGA.py` expects:

```json
{
  "digits": [ [[x,y], ...14 pts...],  // digit 0 = "hundreds"
              [[x,y], ...14 pts...],  // digit 1 = "tens"
              [[x,y], ...14 pts...],  // digit 2 = "ones"
              [[x,y], ...14 pts...],  // digit 3 = "tenths"
              [[x,y], ...14 pts...] ],// digit 4 = "hundredths"
  "sign": [x, y]                      // negative-sign segment, left of display
}
```

Each `[x, y]` pair is a pixel coordinate in the camera frame (after the
`cv2.flip(frame, -1)` 180-degree flip applied by both readers) where one of
the 14 segments (`a`-`n`, in that fixed order per digit) should be sampled.
The `"sign"` key is a single point for a dedicated negative-sign segment to
the left of the numeric digits, used to detect negative readings — this key
is **not present in the legacy bare-list schema** and is only understood by
`baritronMensorClasses.py`, not by `readOMEGA.py`/`mainRoutine.py` (section 2).

Produced by clicking through calibration: `readOMEGA.py`'s own
`run_calibration()`/`run_calibration_edit()` (old bare-list schema, no sign
point — see `_DIGIT_NAMES`/`_SEG_LABELS` at `readOMEGA.py:49-50`), OR the
newer `run_omega_calibration()`/`run_omega_calibration_edit()` in
`baritronMensorClasses.py:330-429`, which additionally prompts for the
`"sign"` point and always writes the dict schema
(`baritronMensorClasses.py:399-402`). `baritronMensorClasses.py` also has an
"auto-calibration" mode (template-based, referenced around
`baritronMensorClasses.py:525-591`, `OMEGA_SEG_TEMPLATE`) that estimates all
70+1 points from a digit pitch/geometry template instead of 71 manual clicks.

Given the file's current dict shape and 2026-07-23 mtime, it was almost
certainly last written by the newer `baritronMensorClasses.py` calibration
code, not by `readOMEGA.py`.

## 5. `OMEGACameraMount/`

Hardware/CAD reference only, no code:
- `Base.SLDPRT`, `CameraMount.SLDPRT`, `TopClamp.SLDPRT`, `OMEGABlockModel.SLDPRT`
  — SolidWorks part files.
- `MountAssembly.SLDASM` — SolidWorks assembly tying the parts together.
- `STLFiles/` — printable exports: `Base.STL`, `CameraMount.STL`, `TopClamp.STL`
  (no STL for `OMEGABlockModel`, which is presumably a reference/fixture model
  of the OMEGA gauge body rather than a printed part).

This is the physical mount that holds the USB camera at a fixed
position/angle relative to the OMEGA gauge's display, inside the dark-box
enclosure mentioned in section 1. Its main relevance to future code changes:
calibration (`segment_coords.json`) is tied to this exact physical geometry —
if the mount design changes (reprinted, repositioned), existing coordinates
go stale and need recalibration or an arrow-key shift.

## 6. Cross-repo connection (do not break this)

`2LManualProgram/Pressure Sensors/baritronMensorClasses.py` defines
`OmegaGauge` (`:135-312`), a from-scratch reimplementation of the segment
decode logic (same `DIGIT_MAP`, same bit-encoding scheme, same
`REL_THRESHOLD`/`MIN_ON_BRIGHTNESS`/`SAMPLE_RADIUS` — but `REL_THRESHOLD` was
retuned to `0.15` there per a detailed comment at `:159-166` explaining the
old `0.35` was cutting off real segments on a live "2" reading — **this
retuning was never back-ported to `readOMEGA.py`, which still has `0.35`**).

The hardcoded default calibration path is:

```python
DEFAULT_COORDS_FILE = Path(__file__).resolve().parents[2] / "OmegaPressureReader" / "segment_coords.json"
```
(`baritronMensorClasses.py:172`, used as the fallback in `OmegaGauge.__init__`
at `:174-182` when no `coords_file` is passed explicitly.)

`Path(__file__)` here is
`2LManualProgram/Pressure Sensors/baritronMensorClasses.py`; `.parents[2]` walks
up past `Pressure Sensors/` and `2LManualProgram/` to the repo root, then back
down into `OmegaPressureReader/segment_coords.json`. **Do not move, rename, or
restructure `OmegaPressureReader/` or `segment_coords.json` without updating
this exact line** — nothing else notifies you of the breakage; it fails
silently to `[]`/`None` coordinates at runtime (`_load_coords()` prints
`"[Omega] Error: calibration file not found..."` and returns `([], None)`,
which then makes `read_pressure()` return `None` forever, not a hard crash).

`OmegaGauge._load_coords()` (`baritronMensorClasses.py:188-203`) is
schema-tolerant: it checks `isinstance(data, dict)` and reads the
`"digits"`/`"sign"` keys if so, else falls back to treating `data` as the
legacy bare list with `sign_coord = None`. This is the **only** one of the
three readers (`readOMEGA.py`, `mainRoutine.py`, `baritronMensorClasses.py`)
that correctly handles both schemas — see section 2's schema-mismatch note.

**Confirmed: `2LAutomatedProgram` does NOT depend on `OmegaPressureReader/`
at all**, directly or indirectly. `2LAutomatedProgram/hardware/sensors.py`'s
`_import_gauges()` (`:27-30`) inserts
`2LManualProgram/Pressure Sensors` onto `sys.path` and does
`import baritronMensorClasses as g`, then constructs `g.OmegaGauge(**params)`
(`sensors.py:77-78`) — i.e. it reaches into `2LManualProgram`'s module, which
in turn (only if no explicit `coords_file` override is passed — and
`sensors.py`'s default param dict at `:40`, `{"camera_index": 1}`, passes none)
reaches into `OmegaPressureReader/segment_coords.json` via
`DEFAULT_COORDS_FILE`. No file inside `2LAutomatedProgram/` mentions
`OmegaPressureReader` or `readOMEGA` (grep across the whole subtree returned
no matches). So the dependency chain is:

```
2LAutomatedProgram/hardware/sensors.py
   -> imports 2LManualProgram/Pressure Sensors/baritronMensorClasses.py (OmegaGauge)
        -> reads OmegaPressureReader/segment_coords.json (DEFAULT_COORDS_FILE)
```

`OmegaPressureReader/readOMEGA.py` and `mainRoutine.py` themselves are not in
this chain at all — only the JSON data file they (used to) produce is.

## 7. Current status

Dormant as an actively-run tool, but **its data artifact is a live runtime
dependency**. Evidence:
- `git log -1 --format=%ai -- OmegaPressureReader` → `2026-08-24 11:06:53 -0400`,
  but that commit only touched the compiled `.pyc`/archival housekeeping
  around the repo, not this folder's own `.py` files — the `.py` files
  (`readOMEGA.py`, `mainRoutine.py`) are unchanged since `2026-06-26`, while
  `segment_coords.json` was last written `2026-07-23 10:00:38 -0400` (commit
  message "idk man") — the same commit/timestamp as the last change to
  `baritronMensorClasses.py`, reinforcing that the JSON was regenerated by
  the newer calibration code in `2LManualProgram`, not by this folder's own
  scripts.
- `OmegaPressureReader/failed_reads/` and `OmegaPressureReader/loggedOMEGAReadings/`
  do not exist in the working tree — they were archived to
  `_archive/OmegaPressureReader/` (old run-output data, out of scope for this
  doc). A fresh run of `readOMEGA.py` (debug 'r' key) or `mainRoutine.py`
  would recreate `failed_reads/` (via `cv2.imwrite`, which creates files but
  not missing parent directories — the folder would need to exist first) and
  would need `loggedOMEGAReadings/` to already exist (`mainRoutine.py` has no
  `mkdir`, see section 3).
- Given the schema mismatch in section 2, **running `readOMEGA.py` or
  `mainRoutine.py` directly against today's `segment_coords.json` will error
  out** — they would need either a schema fix (mirror
  `OmegaGauge._load_coords()`'s dict/list tolerance) or a legacy-format
  coordinates file to function as-is.

Net assessment: this folder is best described as **"used indirectly via the
calibration file it produced/produces"** — the actual OCR reading in both
`2LManualProgram` (manual GUI) and `2LAutomatedProgram` (automated GUI) goes
through `OmegaGauge` in `baritronMensorClasses.py`, which is a superset
reimplementation (adds sign detection, blank-digit-as-zero handling, a
`debug_frame()` diagnostic method, auto-calibration, and a retuned
`REL_THRESHOLD`). `OmegaPressureReader/readOMEGA.py` / `mainRoutine.py` appear
to be the original prototype that is no longer kept in sync with the
production reader, but `segment_coords.json` — the calibration artifact —
remains load-bearing at its current path.

## 8. Dependencies

`readOMEGA.py` imports: `cv2` (opencv-python), `json`, `numpy as np`,
`datetime`, `pathlib.Path`. `mainRoutine.py` imports: `cv2`, `csv`, `time`,
`numpy as np`, `datetime`, `pathlib.Path`, plus `readOMEGA.readOMEGA`/
`load_coords`.

`2LAutomatedProgram/README.md:25` lists `opencv-python` + `numpy` as needed
"for the Omega camera OCR gauge" — confirmed accurate, but indirectly: per
section 6, `2LAutomatedProgram` never imports `cv2`/`numpy` itself; it pulls
in `baritronMensorClasses.py` (which imports `cv2 as cv2` and `numpy as np`
for its `OmegaGauge` class) lazily via `_import_gauges()`. `numpy` is used
only for `np.ndarray` type hints / array ops on camera frames in both
`readOMEGA.py` and `baritronMensorClasses.py` — not for any heavier numerical
work.
