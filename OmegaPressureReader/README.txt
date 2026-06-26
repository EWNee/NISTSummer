Created by Summer Intern, Benjamin A. Smith, on 6/25/2026 for use with OMEGA static pressure sensor in combustion chamber test setup.

USB camera reads the sensor's 14-segment display. A coordinate point is placed on each segment;
brightness is sampled in a patch around that point and compared against a relative threshold to
determine if the segment is ON. ON segments are compiled into a 14-bit pattern and looked up in
a digit map to return a numeric reading (XXX.XX Torr).

Previous program had trouble when segments were partially lit (slow display refresh). Implemented
area-averaging and relative threshold between segments to fix.
Physical fix: remove lighting from camera, place the camera-display apparatus in a dark box.


--- FILES ---

readOMEGA.py      — main sensor reader; set flags at the top and run directly for calibration/debug
mainRoutine.py    — polling loop; imports readOMEGA and logs readings to CSV
segment_coords.json  — calibration data (auto-generated, do not edit by hand)
failed_reads/     — freeze-frames saved when a read fails (timestamped PNGs)
loggedOMEGAReadings/ — CSV output from mainRoutine.py (timestamped files)


--- USAGE ---

STEP 1 — First-time calibration
  Set CALIBRATION = True in readOMEGA.py and run it.
  Click the center of each segment when prompted (70 clicks total: 5 digits × 14 segments).
  Segment order per digit: a → b → c → d → e → f → g → h → i → j → k → l → m → n
  Coordinates are saved to segment_coords.json automatically on completion.
  Set CALIBRATION = False when done.

STEP 2 — Verify with debug mode
  Set DEBUG = True and run readOMEGA.py.
  Green dots = segment detected ON, red = OFF.
  Press 'r' to test a live pressure read.
  Mouse click prints cursor coordinates to the terminal.

STEP 3 — Fine-tune coordinates (optional)
  Set CALIBRATION_EDIT = True to enter edit mode.
  Click a green dot to select it (turns yellow), click again to move it.
  Arrow keys shift ALL points together by 1px per press (useful after repositioning the camera).
  Cumulative shift is shown on screen.
  Press 's' to save, 'q' to quit without saving.

STEP 4 — Log data
  Configure POLL_RATE_HZ and DURATION_S in mainRoutine.py, then run it.
  Output CSV columns:
    timestamp      — ISO 8601 with milliseconds
    pressure_torr  — reading in Torr (XXX.XX)
    carried        — 1 if this value was carried over from a failed read, 0 otherwise
  Press Ctrl+C to stop early; data collected so far is still saved.


--- INPUT PARAMETERS (readOMEGA.py) ---

CALIBRATION       T/F  run full 70-point calibration from scratch
CALIBRATION_EDIT  T/F  tweak individual points or shift all points; CALIBRATION takes priority
DEBUG             T/F  overlay segment dots and decode labels; click to print cursor coords
REL_THRESHOLD     fraction of peak brightness a segment must reach to count as ON (0–1)
MIN_ON_BRIGHTNESS absolute brightness floor; digits below this are ignored entirely
SAMPLE_RADIUS     half-width (px) of the patch averaged per segment point (2 → 5×5 patch)


--- INPUT PARAMETERS (mainRoutine.py) ---

POLL_RATE_HZ      readings per second
DURATION_S        total run time in seconds
