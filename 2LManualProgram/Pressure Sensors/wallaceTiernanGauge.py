"""Reads a Wallace & Tiernan analog absolute-pressure dial (mmHg scale) live from a
USB webcam pointed at the gauge face.

If the camera isn't perfectly perpendicular to the gauge face, the round bezel shows
up as a slightly squashed ellipse, which skews angle measurements a little more the
further a tick is from the calibration points. To correct this, the dial is first
located accurately as a circle (Hough transform); an ellipse is then fitted to the
bezel ring right around that circle to measure the slight tilt, and a small affine
"flattening" transform warps it back to a true circle. The tilt correction is only
applied when it's mild and well-formed (concentric, correctly sized, not too
eccentric) - otherwise the dial is used as a plain circle - so a bad detection can
never produce a wild warp that throws the dial off-screen. Every frame is put through
this transform before anything else runs, so downstream processing always sees a
properly circular dial regardless of minor camera angle or repositioning between
sessions.

Geometric calibration is done once, interactively: click the needle's PIVOT (the hub
it rotates around - importantly this is NOT necessarily the center of the round
bezel), click a point on the tick-mark ring to set the scan radius, then click a
handful of reference ticks and type in the mmHg value printed at each. The pivot and
the bezel center are stored separately: every angle is measured from the pivot, while
the bezel circle is used only for the tilt flattening. That mapping is saved to a
JSON file next to this script and reloaded automatically on every subsequent run.

There is no attempt to auto-read the printed tick values via OCR: this dial's
numbers are small, alternate between an inner and outer ring, and are frequently
washed out by glare, which makes OCR unreliable compared to a one-time manual
calibration. Glare and uneven lighting *within* a run are handled automatically every
frame: overexposed pixels are inpainted out, several frames are median-stacked, and
the image is contrast-normalized (flat-fielded + CLAHE) so the thin gray needle
stands out consistently before it's located.

Needle detection works in polar coordinates around the calibrated pivot. The needle
is a thin gray line running from the pivot outward, so summing 'darker-than-local-
background' pixels along each radial direction (a Radon-style projection) produces a
sharp peak at the needle's angle, while printed numbers and ticks only darken part of
a radius and don't accumulate as much. The live viewer shows the deglared and
contrast-enhanced frames next to the actual video so this stage can be inspected.
"""


import json
import math
from collections import deque
from pathlib import Path

import cv2
import numpy as np

DEFAULT_COORDS_FILE = Path(__file__).resolve().parent / "wallace_tiernan_coords.json"


# A slight camera tilt only bends the round bezel into a *mildly* elliptical shape.
# These bounds define "mild": anything outside them is treated as a bad detection and
# the tilt correction is skipped (the dial is used as a plain circle) rather than
# applying a wild warp that throws the dial off-screen.
_MIN_AXIS_RATIO = 0.85       # minor/major must be >= this (>~32 deg tilt is rejected)
_MAX_CENTER_OFFSET = 0.20    # ellipse center must sit within this * radius of the Hough circle
                             # (a loose sanity bound - Hough's own center is imprecise on a
                             #  tilted ellipse, so the fitted ellipse's center is trusted instead)
_AXIS_RADIUS_LOW = 0.80      # ellipse semi-major must be within
_AXIS_RADIUS_HIGH = 1.25     #   [low, high] * the detected circle radius


def _detect_bezel_circle(gray, expected_center=None, expected_radius=None):
    """Finds the dial's outer bezel circle via a Hough transform (accurate, and the
    primary anchor for where the dial is).

    If `expected_center`/`expected_radius` are given, searches near them (used to
    re-anchor geometry on startup); otherwise returns the largest circle found.
    Returns (cx, cy, radius) or None.
    """
    h, w = gray.shape
    blurred = cv2.medianBlur(gray, 5)

    if expected_radius:
        min_r = max(10, int(expected_radius * 0.85))
        max_r = int(expected_radius * 1.15)
    else:
        min_r = int(min(h, w) * 0.25)
        max_r = int(min(h, w) * 0.5)

    circles = cv2.HoughCircles(
        blurred, cv2.HOUGH_GRADIENT, dp=1.5, minDist=max(h, w),
        param1=100, param2=60, minRadius=min_r, maxRadius=max_r,
    )
    if circles is None:
        return None

    circles = circles[0]
    if expected_center is not None:
        ex, ey = expected_center
        best = min(circles, key=lambda c: (c[0] - ex) ** 2 + (c[1] - ey) ** 2)
    else:
        best = max(circles, key=lambda c: c[2])
    return float(best[0]), float(best[1]), float(best[2])


def _detect_bezel_ellipse(gray, center, radius):
    """Fits an ellipse to the bezel ring *near an already-known circle*, to measure
    slight camera tilt. Searches only within an annulus around that circle (so it
    can't lock onto unrelated dark stuff elsewhere in frame) and rejects any fit
    that isn't mild, concentric, and correctly sized. Returns the ellipse
    ((cx, cy), (major, minor), angle_deg) or None (meaning: don't tilt-correct).
    """
    h, w = gray.shape
    cx, cy, r = int(center[0]), int(center[1]), int(radius)

    roi = np.zeros((h, w), np.uint8)
    cv2.circle(roi, (cx, cy), int(r * 1.25), 255, -1)
    cv2.circle(roi, (cx, cy), int(r * 0.55), 0, -1)  # annulus straddling the bezel ring

    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    _, dark = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    dark = cv2.bitwise_and(dark, roi)
    dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))

    contours, _ = cv2.findContours(dark, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = [c for c in contours if len(c) >= 5]
    if not candidates:
        return None

    (ex, ey), (major, minor), angle_deg = cv2.fitEllipse(max(candidates, key=cv2.contourArea))
    if minor <= 0 or major <= 0:
        return None
    if minor / major < _MIN_AXIS_RATIO:
        return None
    if math.hypot(ex - cx, ey - cy) > _MAX_CENTER_OFFSET * r:
        return None
    if not (_AXIS_RADIUS_LOW * r <= major / 2.0 <= _AXIS_RADIUS_HIGH * r):
        return None
    return (ex, ey), (major, minor), angle_deg


def _locate_and_flatten(gray, target_center=None, target_radius=None,
                        expected_center=None, expected_radius=None):
    """Locates the dial and returns (matrix, center, radius): an affine transform that
    maps the current (possibly slightly tilted) bezel onto a true circle.

    The circle is found first with the accurate Hough transform. A mild, concentric,
    correctly-sized ellipse near it is then used to correct slight camera tilt; if no
    such ellipse is found the bezel is treated as a plain circle (a pure
    translate + uniform-scale), so the warp is always bounded and can't throw the dial
    off-screen.

    - `target_center`/`target_radius`: warp the bezel onto THIS circle. Used on reload
      so the flattened dial lands exactly where the saved calibration measured its
      ticks. If omitted, the detected circle is the target (fresh calibration).
    - `expected_center`/`expected_radius`: bias the Hough search to the dial's last
      known position.

    Returns None if the dial can't be found at all.
    """
    circle = _detect_bezel_circle(gray, expected_center, expected_radius)
    if circle is None:
        return None
    cx, cy, r = circle

    ellipse = _detect_bezel_ellipse(gray, (cx, cy), r)
    if ellipse is None:
        # No usable ellipse -> treat the dial as the plain Hough circle (a pure
        # translate + uniform scale onto the target; no tilt correction).
        ellipse = ((cx, cy), (2.0 * r, 2.0 * r), 0.0)
    # For a fresh calibration (no target given) _build_flatten_matrix defaults the
    # target to the *ellipse's own* center and mean radius - the ellipse fit is more
    # accurate than Hough's center on a tilted dial - so the flattened circle is
    # centered correctly.
    return _build_flatten_matrix(ellipse, target_center, target_radius)


def _build_flatten_matrix(ellipse, target_center=None, target_radius=None):
    """Builds the 2x3 affine matrix that warps `ellipse` into a perfect circle.

    With no target given, the ellipse is flattened to a circle at its own center
    (used for a fresh calibration). Passing `target_center`/`target_radius` instead
    warps it to that specific circle - used to re-anchor a new session's ellipse
    (which may have shifted or be viewed from a slightly different angle) back onto
    the exact geometry the saved calibration's ref points were measured against.

    Returns (matrix, center, radius) - `center`/`radius` describe the resulting circle.
    """
    (ex, ey), (major, minor), angle_deg = ellipse
    if target_radius is None:
        target_radius = (major + minor) / 4.0
    if target_center is None:
        target_center = (ex, ey)

    theta = math.radians(angle_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    rot = np.array([[cos_t, -sin_t], [sin_t, cos_t]])
    rot_back = np.array([[cos_t, sin_t], [-sin_t, cos_t]])
    scale = np.diag([target_radius / (major / 2.0), target_radius / (minor / 2.0)])
    linear = rot @ scale @ rot_back

    src_center = np.array([ex, ey])
    dst_center = np.array(target_center, dtype=np.float64)
    translation = dst_center - linear @ src_center
    matrix = np.hstack([linear, translation.reshape(2, 1)])
    return matrix, tuple(dst_center), target_radius


def _flatten_frame(frame, flatten_matrix):
    if flatten_matrix is None:
        return frame
    # Replicate the edge pixels (the light dial background) into any area the warp
    # leaves empty, rather than the default black fill - a black border would read as
    # a large dark region and could confuse bezel re-detection on the flattened frame.
    return cv2.warpAffine(frame, flatten_matrix, (frame.shape[1], frame.shape[0]),
                          borderMode=cv2.BORDER_REPLICATE)


def _remove_glare(gray):
    """Inpaints blown-out/specular highlight pixels so they don't get mistaken for
    (or break up) the dark needle line."""
    _, highlight_mask = cv2.threshold(gray, 235, 255, cv2.THRESH_BINARY)
    coverage = cv2.countNonZero(highlight_mask) / highlight_mask.size
    if coverage == 0:
        return gray
    if coverage > 0.2:
        # too much of the frame is blown out for this to be localized glare (more
        # likely general overexposure) - inpainting a region this large fabricates
        # more than it fixes, so leave the frame alone and let contrast enhancement
        # handle it instead
        return gray
    highlight_mask = cv2.dilate(highlight_mask, np.ones((5, 5), np.uint8), iterations=2)
    return cv2.inpaint(gray, highlight_mask, 7, cv2.INPAINT_TELEA)


def _enhance_contrast(gray, clahe):
    """Flattens uneven illumination across the dial face - divides out a heavily
    blurred version of the image, so a shadow/glow gradient doesn't wash out the
    needle on one side - then applies CLAHE for a further local-contrast boost. This
    is what makes the thin gray needle stand out clearly and consistently regardless
    of where on the dial it's pointing."""
    background = cv2.GaussianBlur(gray, (0, 0), sigmaX=25)
    background = np.where(background == 0, 1, background).astype(np.uint8)
    flattened = cv2.divide(gray, background, scale=255)
    return clahe.apply(flattened)


def _fit_calibration(ref_points, center):
    """Fits angle (degrees, clockwise from the first point) -> mmHg value.

    Handles the wraparound at the dial's dead zone by unwrapping every reference
    point's angle relative to the lowest-value point, walking clockwise.
    """
    cx, cy = center
    pts = sorted(ref_points, key=lambda p: p["value"])

    angles = [math.degrees(math.atan2(p["point"][1] - cy, p["point"][0] - cx)) % 360 for p in pts]
    a0 = angles[0]
    deltas = [(a - a0) % 360 for a in angles]
    values = [p["value"] for p in pts]

    if len(pts) == 2:
        slope = (values[1] - values[0]) / (deltas[1] - deltas[0])
        intercept = values[0] - slope * deltas[0]
    else:
        slope, intercept = np.polyfit(deltas, values, 1)

    return float(a0), float(slope), float(intercept), float(deltas[-1])


def find_camera_index(max_index=10):
    """Interactively cycles through camera indices so you can identify which one is
    the new USB webcam - index numbers depend on OS enumeration order and aren't
    obvious or stable across devices, so guessing a number risks grabbing whichever
    camera another script (e.g. the Omega reader) already claimed.

    For each open-able index, shows a live preview labeled with that index. Press
    'y'/Enter to use it, any other key to try the next index, 'q' to cancel.
    Returns the chosen index, or None if cancelled / nothing found.
    """
    win = "Select camera - 'y'/Enter=use this one, any key=next, 'q'=cancel"
    cv2.namedWindow(win)
    try:
        for index in range(max_index):
            cap = cv2.VideoCapture(index)
            if not cap.isOpened():
                cap.release()
                continue

            print(f"[WallaceTiernan] Previewing camera index {index}... "
                  "press 'y'/Enter to use this one, any other key for the next.")
            selected = None
            while True:
                ret, frame = cap.read()
                if not ret:
                    break
                overlay = frame.copy()
                cv2.rectangle(overlay, (0, 0), (overlay.shape[1], 40), (0, 0, 0), -1)
                cv2.putText(overlay, f"camera index {index}", (10, 27),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)
                cv2.imshow(win, overlay)
                key = cv2.waitKey(1) & 0xFF
                if key in (ord('y'), ord('Y'), 13):
                    selected = index
                    break
                if key in (ord('q'), ord('Q')):
                    cap.release()
                    return None
                if key != 255:
                    break
            cap.release()
            if selected is not None:
                return selected
    finally:
        cv2.destroyWindow(win)

    print("[WallaceTiernan] No camera selected.")
    return None


def _prompt_tick_value(index, total):
    while True:
        raw = input(f"  Enter the mmHg value printed at tick {index}/{total}: ").strip()
        try:
            return float(raw)
        except ValueError:
            print("  Please enter a number.")


def _draw_calibration_hint(frame, state):
    stage = state["stage"]
    if stage == "pivot":
        msg = "Click the NEEDLE PIVOT (the hub the needle rotates around)."
    elif stage == "edge":
        msg = "Click a point on the outer tick-mark ring to set the needle scan radius."
    elif stage == "points":
        msg = f"Click reference tick {len(state['ref_points']) + 1} (type its mmHg value in the console)."
    else:
        msg = "Calibration complete."

    cv2.rectangle(frame, (0, 0), (frame.shape[1], 40), (0, 0, 0), -1)
    cv2.putText(frame, msg, (10, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)

    if state["pivot"] is not None:
        cv2.drawMarker(frame, (int(state["pivot"][0]), int(state["pivot"][1])),
                        (0, 0, 255), cv2.MARKER_CROSS, 14, 2)
    if state["radius"] is not None and state["pivot"] is not None:
        cv2.circle(frame, (int(state["pivot"][0]), int(state["pivot"][1])),
                    int(state["radius"]), (255, 0, 0), 1)
    for p in state["ref_points"]:
        cv2.circle(frame, (int(p["point"][0]), int(p["point"][1])), 4, (0, 255, 0), -1)


def run_dial_calibration(camera_index=1, coords_file=None, num_points=5):
    """Interactive click-to-calibrate wizard; saves the needle pivot, scan radius,
    angle->mmHg mapping, tilt-flattening transform, and camera index.

    The dial is auto-located and tilt-flattened in the background (no action needed).
    You then click, on the flattened view:
      1. the NEEDLE PIVOT - the hub the needle actually rotates around (this is NOT
         necessarily the center of the round bezel, and it's what every angle is
         measured from, so click it carefully);
      2. a point on the outer tick ring, to set how far out to scan for the needle;
      3. `num_points` reference ticks, typing each one's printed mmHg value.

    Defaults to camera index 1. Pass `camera_index=None` to pick the webcam
    interactively via `find_camera_index()`. Press 'q' at any point to cancel.
    """
    coords_file = Path(coords_file) if coords_file else DEFAULT_COORDS_FILE

    if camera_index is None:
        camera_index = find_camera_index()
        if camera_index is None:
            print("[WallaceTiernan] Calibration cancelled: no camera selected.")
            return False

    cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        print(f"[WallaceTiernan] Calibration error: could not open camera {camera_index}.")
        return False

    state = {"stage": "pivot", "pivot": None, "radius": None, "ref_points": [], "click": None}

    def on_click(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN:
            state["click"] = (x, y)

    win = "Wallace & Tiernan Dial Calibration"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_click)

    flatten_matrix = None
    flatten_center = None
    flatten_radius = None
    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                break

            # Auto-locate + tilt-flatten the dial each frame until the user starts
            # clicking (the pivot step); then the transform is left locked so the
            # points they click stay in the flattened coordinate frame.
            if state["stage"] == "pivot":
                result = _locate_and_flatten(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
                if result is not None:
                    flatten_matrix, flatten_center, flatten_radius = result

            frame = _flatten_frame(frame, flatten_matrix)
            overlay = frame.copy()
            if flatten_center is not None and state["stage"] == "pivot":
                # show the detected bezel circle for reference (NOT the pivot)
                cv2.circle(overlay, (int(flatten_center[0]), int(flatten_center[1])),
                           int(flatten_radius), (0, 255, 255), 1)
            _draw_calibration_hint(overlay, state)

            cv2.imshow(win, overlay)
            key = cv2.waitKey(1) & 0xFF

            if key in (ord('q'), ord('Q')):
                return False

            if state["click"] is not None:
                cx_click, cy_click = state["click"]
                state["click"] = None

                if state["stage"] == "pivot":
                    state["pivot"] = (cx_click, cy_click)
                    state["stage"] = "edge"
                    print(f"[WallaceTiernan] Needle pivot set to {state['pivot']}. "
                          "Now click a point on the outer tick-mark ring.")

                elif state["stage"] == "edge":
                    px, py = state["pivot"]
                    r = math.hypot(cx_click - px, cy_click - py)
                    state["radius"] = r
                    state["stage"] = "points"
                    print(f"[WallaceTiernan] Scan radius set to {r:.1f}px. "
                          f"Now click {num_points} reference tick marks on the mmHg scale.")

                elif state["stage"] == "points":
                    value = _prompt_tick_value(len(state["ref_points"]) + 1, num_points)
                    state["ref_points"].append({"point": [cx_click, cy_click], "value": value})
                    print(f"  -> point {len(state['ref_points'])}/{num_points} recorded: {value} mmHg")
                    if len(state["ref_points"]) >= num_points:
                        state["stage"] = "done"

            if state["stage"] == "done":
                break
    finally:
        cv2.destroyWindow(win)
        cap.release()

    if state["stage"] != "done" or state["pivot"] is None or state["radius"] is None:
        print("[WallaceTiernan] Calibration incomplete; not saved.")
        return False

    a0, slope, intercept, max_delta = _fit_calibration(state["ref_points"], state["pivot"])

    if flatten_matrix is None:
        print("[WallaceTiernan] Warning: could not auto-detect the dial; "
              "no tilt correction will be applied (raw camera geometry used as-is).")
        flatten_matrix = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
        flatten_center = list(state["pivot"])
        flatten_radius = state["radius"]

    data = {
        "camera_index": camera_index,
        "flatten_matrix": flatten_matrix.tolist(),
        "flatten_center": list(flatten_center),
        "flatten_radius": float(flatten_radius),
        "pivot": list(state["pivot"]),
        "scan_radius": state["radius"],
        "ref_angle": a0,
        "slope": slope,
        "intercept": intercept,
        "max_delta": max_delta,
        "ref_points": state["ref_points"],
    }
    with open(coords_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    print(f"[WallaceTiernan] Calibration saved to {coords_file} (camera index {camera_index}).")
    return True


class WallaceTiernanGauge:
    """Interface for a Wallace & Tiernan analog absolute-pressure dial, read via a
    USB camera pointed at the gauge face. Returns mmHg readings off the dial's
    inner scale."""

    # The needle's peak dark-count (above the surrounding baseline) must reach this
    # fraction of the scan span to count as a confident detection. Lower it if a faint
    # gray needle is being missed; raise it if numbers/ticks trigger false positives.
    NEEDLE_SCORE_FRACTION = 0.12
    SMOOTHING_FRAMES = 5      # frames median-stacked per reading, to smooth transient glare/noise

    def __init__(self, camera_index=None, coords_file=None):
        """Opens the gauge camera and loads/re-anchors the saved calibration.

        :param camera_index: OpenCV camera index for the USB camera pointed at the dial.
            If omitted, uses the index saved by `run_dial_calibration()` - the webcam
            that was actually identified/confirmed for this gauge, so this never
            silently falls back to whatever camera another script (e.g. the Omega
            reader) already has open.
        :param coords_file: path to the calibration JSON (defaults next to this script)
        :raises FileNotFoundError: if no calibration exists yet - run
            `run_dial_calibration()` first.
        :raises RuntimeError: if the resolved camera index can't be opened.
        """
        self.coords_file = Path(coords_file) if coords_file else DEFAULT_COORDS_FILE
        if not self.coords_file.exists():
            raise FileNotFoundError(
                f"No calibration file at {self.coords_file}. Run run_dial_calibration() first."
            )
        self._load_calibration()

        self.camera_index = camera_index if camera_index is not None else self._saved_camera_index
        if self.camera_index is None:
            raise ValueError(
                "No camera_index given and none saved in the calibration file; "
                "re-run run_dial_calibration() or pass camera_index explicitly."
            )

        self.cap = cv2.VideoCapture(self.camera_index)
        if not self.cap.isOpened():
            raise RuntimeError(
                f"Could not open camera index {self.camera_index}. "
                "It may be in use by another script (e.g. the Omega reader) or disconnected - "
                "run find_camera_index() to re-identify the correct webcam."
            )

        self._clahe = cv2.createCLAHE(clipLimit=4.0, tileGridSize=(8, 8))
        self._auto_realign()

    def _load_calibration(self):
        with open(self.coords_file, encoding="utf-8") as f:
            data = json.load(f)
        self._saved_camera_index = data.get("camera_index")
        self.flatten_matrix = np.array(
            data.get("flatten_matrix", [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
        )
        # Bezel geometry: used only as the fixed target for re-flattening on reload.
        # Falls back to legacy "center"/"radius" fields for old calibration files.
        self.flatten_center = tuple(data.get("flatten_center", data.get("center")))
        self.flatten_radius = float(data.get("flatten_radius", data.get("radius")))
        # Needle pivot + scan radius: the polar center for needle detection and the
        # reference for all angle math. Distinct from the bezel center on this gauge.
        self.pivot = tuple(data.get("pivot", data.get("center")))
        self.scan_radius = float(data.get("scan_radius", data.get("radius")))
        self.ref_angle = float(data["ref_angle"])
        self.slope = float(data["slope"])
        self.intercept = float(data["intercept"])
        self.max_delta = float(data["max_delta"])

    def _flatten(self, frame):
        return _flatten_frame(frame, self.flatten_matrix)

    def _auto_realign(self):
        """Re-locates the dial on startup and rebuilds the flattening transform so the
        current bezel is warped back onto the exact circle the saved calibration
        measured against - so minor camera/gauge movement or a slightly different
        viewing angle between sessions doesn't require a full recalibration. The saved
        bezel geometry and needle pivot are the fixed targets and never change here;
        only the transform is updated."""
        ret, frame = self.cap.read()
        if not ret:
            return
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        result = _locate_and_flatten(
            gray,
            target_center=self.flatten_center, target_radius=self.flatten_radius,
            expected_center=self.flatten_center, expected_radius=self.flatten_radius,
        )
        if result is None:
            print("[WallaceTiernan] Could not re-locate the dial on startup; "
                  "using the saved transform as-is.")
            return

        self.flatten_matrix, _, _ = result
        print("[WallaceTiernan] Re-aligned dial to the calibrated geometry.")

    def _needle_polar_mask(self, gray):
        """Unwraps the frame into polar coordinates around the needle PIVOT and returns
        a (360, span) binary mask of 'darker-than-local-background' pixels - the raw
        material both the angle measurement and the debug view are built from."""
        px, py = self.pivot
        r = int(self.scan_radius)
        hub = int(0.12 * r)
        polar = cv2.warpPolar(gray, (r, 360), (float(px), float(py)), float(r),
                               cv2.INTER_LINEAR + cv2.WARP_POLAR_LINEAR)

        # Adaptive (local) threshold: a gray needle only has to be darker than the
        # dial face right around it, so this catches a faint needle that a global
        # threshold tuned for a black needle would miss.
        block_size = max(11, int(0.20 * r) | 1)
        mask = cv2.adaptiveThreshold(polar, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                      cv2.THRESH_BINARY_INV, block_size, 8)
        mask[:, :hub] = 0  # ignore the hub / pivot-screw cluster
        return mask, hub

    def _needle_score(self, mask, hub):
        """Turns the polar dark-mask into a per-angle 'how much of a radial line is
        dark' score (a Radon projection). The needle, dark along its whole length,
        makes a sharp peak; printed numbers/ticks only darken part of a radius."""
        dark_per_angle = mask[:, hub:].sum(axis=1).astype(np.float64) / 255.0
        # circular smoothing (the needle spans a few degrees), then subtract the
        # baseline so a broad band of numbers can't masquerade as the peak.
        pad = 5
        kernel = np.ones(2 * pad + 1) / (2 * pad + 1)
        wrapped = np.concatenate([dark_per_angle[-pad:], dark_per_angle, dark_per_angle[:pad]])
        smooth = np.convolve(wrapped, kernel, mode="same")[pad:-pad]
        return smooth - np.median(smooth)

    def _measure_needle_angle(self, gray):
        """Locates the needle around the calibrated pivot. Returns (angle_degrees,
        confidence), or (None, confidence) if nothing stands out enough from the
        background to be the needle."""
        mask, hub = self._needle_polar_mask(gray)
        score = self._needle_score(mask, hub)

        peak = int(np.argmax(score))
        confidence = float(score[peak])
        span = int(self.scan_radius) - hub
        if confidence < self.NEEDLE_SCORE_FRACTION * span:
            return None, confidence

        return self._refine_peak(np.clip(score, 0.0, None), peak), confidence

    @staticmethod
    def _refine_peak(weights_360, peak, window=5):
        offsets = np.arange(-window, window + 1)
        idxs = (peak + offsets) % 360
        weights = weights_360[idxs].astype(float)
        if weights.sum() <= 0:
            return float(peak)
        centroid_offset = float((offsets * weights).sum() / weights.sum())
        return (peak + centroid_offset) % 360

    def _angle_to_value(self, angle_deg):
        delta = (angle_deg - self.ref_angle) % 360
        return self.slope * delta + self.intercept, delta

    def read_pressure(self):
        """Grabs a short burst of frames, median-stacks them, and returns the mmHg
        reading off the dial's inner scale (or None if the needle can't be confidently
        located or its angle falls in the dial's dead zone)."""
        if not self.cap.isOpened():
            print("[WallaceTiernan] Camera not open.")
            return None

        frames = []
        for _ in range(self.SMOOTHING_FRAMES):
            ret, frame = self.cap.read()
            if ret:
                frames.append(cv2.cvtColor(self._flatten(frame), cv2.COLOR_BGR2GRAY))
        if not frames:
            print("[WallaceTiernan] Failed to grab any frames.")
            return None

        stacked = np.median(np.stack(frames), axis=0).astype(np.uint8)
        gray = _enhance_contrast(_remove_glare(stacked), self._clahe)

        angle, confidence = self._measure_needle_angle(gray)
        if angle is None:
            print(f"[WallaceTiernan] Needle not confidently detected (score {confidence:.1f}).")
            return None

        value, delta = self._angle_to_value(angle)
        if delta > self.max_delta * 1.05:
            print(f"[WallaceTiernan] Needle angle outside calibrated range (delta={delta:.1f} deg).")
            return None
        return value

    def release(self):
        """Releases the underlying camera capture."""
        if self.cap.isOpened():
            self.cap.release()


def _label_panel(bgr, title):
    """Draws a title bar across the top of a panel (in place) and returns it."""
    cv2.rectangle(bgr, (0, 0), (bgr.shape[1], 34), (0, 0, 0), -1)
    cv2.putText(bgr, title, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    return bgr


def _draw_needle_overlay(bgr, gauge, angle, value=None, delta=None):
    """Draws the pivot marker, scan circle, and (if detected) the needle line onto a
    BGR panel in place."""
    px, py = int(gauge.pivot[0]), int(gauge.pivot[1])
    r = int(gauge.scan_radius)
    cv2.circle(bgr, (px, py), r, (255, 0, 0), 1)
    cv2.drawMarker(bgr, (px, py), (0, 0, 255), cv2.MARKER_CROSS, 12, 2)
    if angle is not None:
        rad = math.radians(angle)
        tip = (int(px + r * math.cos(rad)), int(py + r * math.sin(rad)))
        cv2.line(bgr, (px, py), tip, (0, 255, 0), 2)


def run_live_view(camera_index=1, coords_file=None):
    """Opens a live annotated video feed of the dial with the current mmHg reading,
    shown alongside the deglared and contrast-enhanced views the detector actually
    works on (handy for diagnosing why a reading is off). Runs the calibration wizard
    automatically first if no saved calibration is found, then reuses that same saved
    camera on every later run. Press 'c' to recalibrate, 'q' to quit."""
    coords_file = Path(coords_file) if coords_file else DEFAULT_COORDS_FILE

    if not coords_file.exists():
        print("[WallaceTiernan] No calibration found; starting calibration wizard...")
        if not run_dial_calibration(camera_index, coords_file):
            print("[WallaceTiernan] Calibration was not completed. Exiting.")
            return

    gauge = WallaceTiernanGauge(camera_index=camera_index, coords_file=coords_file)
    frame_buffer = deque(maxlen=WallaceTiernanGauge.SMOOTHING_FRAMES)
    win = "Wallace & Tiernan Dial Reader  (actual | deglared | contrast)"
    cv2.namedWindow(win)
    print("[WallaceTiernan] Live view running. Press 'c' to recalibrate, 'q' to quit.")

    try:
        while True:
            ret, frame = gauge.cap.read()
            if not ret:
                print("[WallaceTiernan] Failed to grab frame.")
                break
            frame = gauge._flatten(frame)

            frame_buffer.append(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
            stacked = np.median(np.stack(frame_buffer), axis=0).astype(np.uint8)
            deglared = _remove_glare(stacked)
            enhanced = _enhance_contrast(deglared, gauge._clahe)
            angle, confidence = gauge._measure_needle_angle(enhanced)

            value = delta = None
            if angle is not None:
                value, delta = gauge._angle_to_value(angle)
                if delta > gauge.max_delta * 1.05:
                    text, color = f"Out of range (delta={delta:.1f} deg)", (0, 0, 255)
                else:
                    text, color = f"{value:.1f} mmHg", (0, 255, 0)
            else:
                text, color = f"Needle not detected (score={confidence:.1f})", (0, 0, 255)

            # --- build the three side-by-side panels ---
            actual = frame.copy()
            _draw_needle_overlay(actual, gauge, angle, value, delta)
            cv2.rectangle(actual, (0, 0), (actual.shape[1], 34), (0, 0, 0), -1)
            cv2.putText(actual, text, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)

            deglared_panel = _label_panel(cv2.cvtColor(deglared, cv2.COLOR_GRAY2BGR), "deglared")
            contrast_panel = cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR)
            _draw_needle_overlay(contrast_panel, gauge, angle)
            _label_panel(contrast_panel, "contrast (detector input)")

            combined = np.hstack([actual, deglared_panel, contrast_panel])
            # scale the (now triple-width) canvas down to fit a typical screen
            max_w = 1600
            if combined.shape[1] > max_w:
                s = max_w / combined.shape[1]
                combined = cv2.resize(combined, (max_w, int(combined.shape[0] * s)))

            cv2.imshow(win, combined)
            key = cv2.waitKey(1) & 0xFF

            if key in (ord('q'), ord('Q')):
                break

            if key in (ord('c'), ord('C')):
                cv2.destroyWindow(win)
                same_camera = gauge.camera_index
                gauge.release()
                if run_dial_calibration(same_camera, coords_file):
                    gauge = WallaceTiernanGauge(camera_index=same_camera, coords_file=coords_file)
                    frame_buffer.clear()
                    cv2.namedWindow(win)
                else:
                    break
    finally:
        cv2.destroyWindow(win)
        gauge.release()


if __name__ == "__main__":
    run_live_view()
