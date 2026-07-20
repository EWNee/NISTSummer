"""Reads a Wallace & Tiernan analog absolute-pressure dial (mmHg scale) live from a
USB webcam pointed at the gauge face.

TILT / PERSPECTIVE
------------------
If the camera isn't perfectly perpendicular to the gauge face, the round dial shows up
as a tilted ellipse, and angles measured off it are wrong (increasingly so the further
a tick sits from the calibration points). This is corrected by an affine "flattening"
warp applied to every frame before anything else runs, so downstream processing always
sees a truly circular dial.

The ellipse that defines the tilt is CLICKED, not auto-detected: during calibration you
click 5+ points around the dial's tick ring and an ellipse is fitted to them. Auto-
detection (Hough + threshold/contour) was unreliable on this gauge - glare, the printed
scale, and the bezel/case edges all compete with the ring - and a bad fit silently
produced a warp that made alignment *worse*. Clicking the ring takes ten seconds, is
exact, and you can see the rectified circle land on the ticks before committing.

On the real dial, the needle pivot sits exactly at the tick ring's center - the needle
turns on the ring's own hub. But the ring points are clicked on camera, and a camera that
isn't perfectly head-on introduces perspective error an affine warp can't fully remove,
so the ellipse fitted to the ring and the needle's true hub can land a few pixels apart
even after flattening. Calibration lets you click the pivot separately from the ring, and
when you do, the flattening warp is rebuilt around your pivot click instead of the
ellipse's own center - so the rectified image always shows the pivot sitting exactly on
the ring's center, matching the physical dial, rather than trusting the ellipse fit to
have gotten it exactly right.

CALIBRATION
-----------
Done once, interactively, and saved to a JSON file next to this script. The view can be
zoomed ('+'/'-' , '0' to reset, centered on the mouse) at every stage for precise clicks.
  1. click points around the tick ring        -> tilt-flattening transform
  2. confirm/adjust the needle PIVOT          -> re-centers the warp on the true hub
  3. set the scan radius                      -> how far out to look for the needle
  4. click reference ticks + type their mmHg  -> angle -> mmHg mapping

There is no attempt to OCR the printed tick values: this dial's numbers are small,
alternate between an inner and outer ring, and are frequently washed out by glare.
Glare and uneven lighting *within* a run are handled automatically every frame:
overexposed pixels are inpainted out, several frames are median-stacked, and the image
is contrast-normalized (flat-fielded + CLAHE) so the thin gray needle stands out.

NEEDLE DETECTION
----------------
Works in polar coordinates around the calibrated pivot. The needle is a thin gray line
running from the pivot outward, so summing 'darker-than-local-background' pixels along
each radial direction (a Radon-style projection) produces a sharp peak at the needle's
angle, while printed numbers and ticks only darken part of a radius. The live viewer
shows the deglared and contrast-enhanced frames next to the actual video so this stage
can be inspected.
"""

import json
import math
from collections import deque
from pathlib import Path

import cv2
import numpy as np

DEFAULT_COORDS_FILE = Path(__file__).resolve().parent / "wallace_tiernan_coords.json"

MIN_RING_POINTS = 5          # cv2.fitEllipse needs at least 5 points
RECOMMENDED_RING_POINTS = 8  # more, spread widely, gives a much steadier fit


# ---------------------------------------------------------------------------
# Geometry: ellipse -> circle rectification
# ---------------------------------------------------------------------------

def _ellipse_axes(ellipse):
    """Normalizes an OpenCV ellipse into ((cx, cy), (semi_major, u_major),
    (semi_minor, u_minor)) with explicit unit direction vectors.

    This exists because cv2.fitEllipse's return convention is a trap: it gives
    ((cx, cy), (width, height), angle_deg) where `width` is usually the MINOR axis - NOT
    (major, minor) as it is very commonly unpacked. The warp matrix itself survives that
    mix-up (the scale factors still pair with the right axes), but any *test* written
    against the mislabeled values is silently inverted - which is how the previous
    version failed: its sanity check compared the semi-MINOR axis against the dial
    radius, so every genuinely tilted dial was rejected as a bad fit and quietly fell
    back to "no tilt correction", while its eccentricity guard could never reject
    anything at all. Hence the explicit, named axes here.

    From OpenCV's RotatedRect definition, with angle t:
        the `width`  axis points along (cos t,  sin t)
        the `height` axis points along (sin t, -cos t)
    """
    (cx, cy), (width, height), angle_deg = ellipse
    t = math.radians(angle_deg)
    u_w = np.array([math.cos(t), math.sin(t)], dtype=np.float64)
    u_h = np.array([math.sin(t), -math.cos(t)], dtype=np.float64)

    if width >= height:
        return (cx, cy), (width / 2.0, u_w), (height / 2.0, u_h)
    return (cx, cy), (height / 2.0, u_h), (width / 2.0, u_w)


def _build_flatten_matrix(ellipse, frame_shape, target_center=None, target_radius=None):
    """Builds the 2x3 affine matrix that warps `ellipse` into a perfect circle.

    The warp is a pure anisotropic stretch along the ellipse's own axes: it scales the
    semi-minor axis up (and the semi-major axis not at all, where possible) so the
    ellipse becomes a circle, while keeping the ellipse's center pinned in place. That
    keeps the dial where it is on screen and never shrinks it, so no detail is lost.

    The target radius defaults to the semi-major axis, but is reduced if a circle that
    big would push the dial off the edge of the frame.

    Passing `target_center`/`target_radius` explicitly warps onto that specific circle
    instead - used on reload, so a re-fitted ellipse lands on the exact geometry the
    saved calibration's reference ticks were measured against.

    Returns (matrix, center, radius) describing the resulting circle.
    """
    (ex, ey), (semi_major, u_major), (semi_minor, u_minor) = _ellipse_axes(ellipse)
    if semi_minor <= 1e-6 or semi_major <= 1e-6:
        raise ValueError("Degenerate ellipse - cannot build a flattening transform.")

    if target_center is None:
        target_center = (ex, ey)
    if target_radius is None:
        h, w = frame_shape[:2]
        cx, cy = target_center
        # largest circle centered here that still fits in frame, with a little margin
        fits = min(cx, cy, w - cx, h - cy) / 1.05
        target_radius = max(min(semi_major, fits), 20.0)

    # linear = Q @ scale @ Q.T, with Q's columns the ellipse's own (orthonormal) axes
    q = np.column_stack([u_major, u_minor])
    scale = np.diag([target_radius / semi_major, target_radius / semi_minor])
    linear = q @ scale @ q.T

    translation = np.array(target_center, dtype=np.float64) - linear @ np.array([ex, ey])
    matrix = np.hstack([linear, translation.reshape(2, 1)])
    return matrix, (float(target_center[0]), float(target_center[1])), float(target_radius)


def _fit_ring_ellipse(points):
    """Fits an ellipse to the points clicked around the dial's tick ring."""
    if len(points) < MIN_RING_POINTS:
        return None
    pts = np.array(points, dtype=np.float32).reshape(-1, 1, 2)
    return cv2.fitEllipse(pts)


def _angular_spread(points, center):
    """Widest angular gap left uncovered by the clicked points, in degrees. An ellipse
    fitted to points bunched into a short arc is wildly under-constrained, so this is
    used to warn when the clicks don't go far enough around the ring."""
    cx, cy = center
    angs = sorted(math.degrees(math.atan2(y - cy, x - cx)) % 360 for x, y in points)
    gaps = [(angs[(i + 1) % len(angs)] - angs[i]) % 360 for i in range(len(angs))]
    return 360.0 - max(gaps)


def _transform_point(matrix, point):
    """Maps a point through a 2x3 affine matrix."""
    p = np.array([point[0], point[1], 1.0], dtype=np.float64)
    out = np.asarray(matrix, dtype=np.float64) @ p
    return float(out[0]), float(out[1])


def _flatten_frame(frame, flatten_matrix):
    if flatten_matrix is None:
        return frame
    # Replicate the edge pixels (the light dial background) into any area the warp
    # leaves empty, rather than the default black fill - a black border would read as a
    # large dark region and could skew the contrast normalization.
    return cv2.warpAffine(frame, flatten_matrix, (frame.shape[1], frame.shape[0]),
                          flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


# ---------------------------------------------------------------------------
# Image conditioning
# ---------------------------------------------------------------------------

def _remove_glare(gray):
    """Inpaints blown-out/specular highlight pixels so they don't get mistaken for (or
    break up) the dark needle line."""
    _, highlight_mask = cv2.threshold(gray, 235, 255, cv2.THRESH_BINARY)
    coverage = cv2.countNonZero(highlight_mask) / highlight_mask.size
    if coverage == 0:
        return gray
    if coverage > 0.2:
        # too much of the frame is blown out for this to be localized glare (more likely
        # general overexposure) - inpainting a region this large fabricates more than it
        # fixes, so leave the frame alone and let contrast enhancement handle it
        return gray
    highlight_mask = cv2.dilate(highlight_mask, np.ones((5, 5), np.uint8), iterations=2)
    return cv2.inpaint(gray, highlight_mask, 7, cv2.INPAINT_TELEA)


def _enhance_contrast(gray, clahe):
    """Flattens uneven illumination across the dial face - divides out a heavily blurred
    version of the image, so a shadow/glow gradient doesn't wash out the needle on one
    side - then applies CLAHE for a further local-contrast boost."""
    background = cv2.GaussianBlur(gray, (0, 0), sigmaX=25)
    background = np.where(background == 0, 1, background).astype(np.uint8)
    flattened = cv2.divide(gray, background, scale=255)
    return clahe.apply(flattened)


def _fit_calibration(ref_points, center):
    """Fits angle (degrees, clockwise from the first point) -> mmHg value.

    Handles the wraparound at the dial's dead zone by unwrapping every reference point's
    angle relative to the lowest-value point, walking clockwise.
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


# ---------------------------------------------------------------------------
# Camera selection
# ---------------------------------------------------------------------------

def find_camera_index(max_index=10):
    """Interactively cycles through camera indices so you can identify which one is the
    gauge webcam - index numbers depend on OS enumeration order and aren't stable across
    devices, so guessing risks grabbing whichever camera another script already claimed.

    Press 'y'/Enter to use the previewed camera, any other key for the next, 'q' to
    cancel. Returns the chosen index, or None.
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


# ---------------------------------------------------------------------------
# Calibration wizard
# ---------------------------------------------------------------------------

def _prompt_tick_value(index, total):
    while True:
        raw = input(f"  Enter the mmHg value printed at tick {index}/{total}: ").strip()
        try:
            return float(raw)
        except ValueError:
            print("  Please enter a number.")


_STAGE_HINTS = {
    "ring": ("Click {n}+ points around the TICK RING (spread all the way around). "
             "u=undo  r=reset  ENTER=accept"),
    "pivot": ("Click the NEEDLE PIVOT where the hub actually is - the warp re-centers onto "
              "it - or ENTER to accept the ring center.  b=redo ring"),
    "radius": ("Click a point on the TICK RING to set the scan radius, or ENTER for the "
               "ring radius.  b=redo ring"),
    "points": "Click reference tick {k} (type its mmHg value in the console).  b=redo ring",
    "done": "Calibration complete.",
}

ZOOM_STEP = 1.6
ZOOM_MAX = 8.0


def _zoom_rect(frame_shape, zoom, center):
    """The (x0, y0, width, height) crop of `frame_shape` that a given zoom level and
    center shows, clamped so the crop never runs off the edge of the frame."""
    h, w = frame_shape[:2]
    if zoom <= 1.0 or center is None:
        return 0.0, 0.0, float(w), float(h)
    cw, ch = w / zoom, h / zoom
    cx, cy = center
    x0 = min(max(cx - cw / 2, 0.0), w - cw)
    y0 = min(max(cy - ch / 2, 0.0), h - ch)
    return x0, y0, cw, ch


def _zoom_to_display(frame, zoom, center):
    """Crops `frame` to the current zoom rect and resizes it back up to the original
    frame size, so the calibration window stays a fixed size while showing a close-up."""
    if zoom <= 1.0:
        return frame
    h, w = frame.shape[:2]
    x0, y0, cw, ch = _zoom_rect(frame.shape, zoom, center)
    crop = frame[int(round(y0)):int(round(y0 + ch)), int(round(x0)):int(round(x0 + cw))]
    return cv2.resize(crop, (w, h), interpolation=cv2.INTER_LINEAR)


def _display_to_frame_point(point, frame_shape, zoom, center):
    """Maps a click/hover position in the (possibly zoomed) display back to the
    underlying frame's own coordinates - the coordinate space all calibration state is
    kept in, so the rest of the wizard never needs to know zoom is happening."""
    if zoom <= 1.0:
        return point
    h, w = frame_shape[:2]
    x0, y0, cw, ch = _zoom_rect(frame_shape, zoom, center)
    dx, dy = point
    return x0 + dx * (cw / w), y0 + dy * (ch / h)


def _zoom_focus_point(state):
    """Frame-coordinate point a zoom step should center on: the last hovered position,
    or the frame center if the mouse hasn't moved over the window yet."""
    h, w = state["frame_shape"][:2]
    mouse = state.get("mouse_pos") or (w / 2.0, h / 2.0)
    return _display_to_frame_point(mouse, state["frame_shape"], state["zoom"], state["zoom_center"])


def _zoom_in(state):
    center = _zoom_focus_point(state)
    state["zoom"] = min(state["zoom"] * ZOOM_STEP, ZOOM_MAX)
    state["zoom_center"] = center


def _zoom_out(state):
    if state["zoom"] <= 1.0:
        return
    center = _zoom_focus_point(state)
    state["zoom"] /= ZOOM_STEP
    if state["zoom"] <= 1.0:
        state["zoom"] = 1.0
        state["zoom_center"] = None
    else:
        state["zoom_center"] = center


def _draw_calibration_overlay(frame, state):
    stage = state["stage"]
    if stage == "ring":
        msg = _STAGE_HINTS["ring"].format(n=MIN_RING_POINTS)
        msg += f"   [{len(state['ring_points'])} clicked]"
    elif stage == "points":
        msg = _STAGE_HINTS["points"].format(k=len(state["ref_points"]) + 1)
    else:
        msg = _STAGE_HINTS[stage]

    if state["zoom"] > 1.0:
        msg += f"   zoom {state['zoom']:.1f}x (0=reset)"
    else:
        msg += "   +/- to zoom in"

    if stage == "ring":
        # the raw (unflattened) view: show the clicks and the ellipse they imply
        for p in state["ring_points"]:
            cv2.circle(frame, (int(p[0]), int(p[1])), 4, (0, 255, 255), -1)
        if state["ring_ellipse"] is not None:
            cv2.ellipse(frame, state["ring_ellipse"], (0, 255, 255), 1)
    else:
        # the flattened view: the rectified ring should now be a true circle sitting
        # right on the tick marks - this is the check that the tilt correction worked
        cx, cy = state["ring_center"]
        cv2.circle(frame, (int(cx), int(cy)), int(state["ring_radius"]), (0, 255, 255), 1)
        cv2.drawMarker(frame, (int(cx), int(cy)), (0, 255, 255), cv2.MARKER_TILTED_CROSS, 10, 1)

    if state["pivot"] is not None:
        px, py = state["pivot"]
        cv2.drawMarker(frame, (int(px), int(py)), (0, 0, 255), cv2.MARKER_CROSS, 14, 2)
        if state["radius"] is not None:
            cv2.circle(frame, (int(px), int(py)), int(state["radius"]), (255, 0, 0), 1)

    for p in state["ref_points"]:
        cv2.circle(frame, (int(p["point"][0]), int(p["point"][1])), 4, (0, 255, 0), -1)

    cv2.rectangle(frame, (0, 0), (frame.shape[1], 40), (0, 0, 0), -1)
    cv2.putText(frame, msg, (10, 27), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (0, 255, 255), 1)


def run_dial_calibration(camera_index=1, coords_file=None, num_points=5):
    """Interactive click-to-calibrate wizard; saves the tilt-flattening transform, the
    needle pivot, scan radius, angle->mmHg mapping, and camera index.

    Stages (press 'q' at any point to cancel):
      1. RING   - click at least 5 (ideally ~8) points spread right around the dial's
                  tick ring. An ellipse is fitted to them; that ellipse is what tells
                  the code how the camera is tilted. 'u' undoes the last click, 'r'
                  resets, ENTER accepts. From here on the view is flattened, and the
                  rectified ring is drawn as a yellow circle - it should sit on the
                  ticks. If it doesn't, press 'b' to redo the ring.
      2. PIVOT  - the hub the needle rotates about. Defaults to the ring center (ENTER
                  accepts it). If the needle's real hub looks even a little off-center in
                  the flattened preview - which perspective can cause even after a good
                  ring fit - click it: the flattening warp is rebuilt so that click is
                  exactly the ring's center, since that's what's physically true on the
                  dial. Every angle is measured from here. 'b' redoes the ring.
      3. RADIUS - how far out from the pivot to scan for the needle. ENTER uses the ring
                  radius.
      4. TICKS  - click `num_points` reference ticks, typing each printed mmHg value.

    At every stage, '+'/'=' zooms in and '-' zooms out (centered on the mouse), '0'
    resets to the full frame - useful for placing ring/tick clicks precisely.

    Defaults to camera index 1. Pass `camera_index=None` to pick the webcam
    interactively via `find_camera_index()`.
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

    state = {
        "stage": "ring",
        "ring_points": [],      # clicks on the raw frame
        "ring_ellipse": None,   # fitted to those clicks, in raw-frame coords
        "ring_center": None,    # rectified ring, in flattened coords
        "ring_radius": None,
        "pivot": None,          # the needle's real-world hub; forced == ring_center on set
        "radius": None,
        "ref_points": [],
        "click": None,
        "zoom": 1.0,
        "zoom_center": None,   # frame-coords point the zoom is centered on; None = full frame
        "mouse_pos": None,     # last hover position, in DISPLAY coords
        "frame_shape": None,   # set each loop iteration; needed to un-zoom click coords
    }
    flatten_matrix = None

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_MOUSEMOVE:
            state["mouse_pos"] = (x, y)
        elif event == cv2.EVENT_LBUTTONDOWN:
            state["mouse_pos"] = (x, y)
            state["click"] = _display_to_frame_point(
                (float(x), float(y)), state["frame_shape"], state["zoom"], state["zoom_center"])

    def reset_ring():
        state.update(stage="ring", ring_points=[], ring_ellipse=None, ring_center=None,
                     ring_radius=None, pivot=None, radius=None, ref_points=[])

    win = "Wallace & Tiernan Dial Calibration"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_mouse)

    print(f"[WallaceTiernan] Click at least {MIN_RING_POINTS} points "
          f"(~{RECOMMENDED_RING_POINTS} is better) around the dial's tick ring, "
          "spread all the way around it. Then press ENTER.")

    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                break

            if state["stage"] != "ring":
                frame = _flatten_frame(frame, flatten_matrix)
            state["frame_shape"] = frame.shape

            overlay = frame.copy()
            _draw_calibration_overlay(overlay, state)
            cv2.imshow(win, _zoom_to_display(overlay, state["zoom"], state["zoom_center"]))
            key = cv2.waitKey(1) & 0xFF

            if key in (ord('q'), ord('Q')):
                return False

            if key in (ord('+'), ord('=')):
                _zoom_in(state)
                continue
            if key in (ord('-'), ord('_')):
                _zoom_out(state)
                continue
            if key == ord('0'):
                state["zoom"], state["zoom_center"] = 1.0, None
                continue

            # --- ring stage: build/accept the tilt ellipse ---
            if state["stage"] == "ring":
                if key in (ord('u'), ord('U'), 8) and state["ring_points"]:
                    state["ring_points"].pop()
                    state["ring_ellipse"] = _fit_ring_ellipse(state["ring_points"])
                elif key in (ord('r'), ord('R')):
                    reset_ring()
                elif key in (13, 10):
                    if state["ring_ellipse"] is None:
                        print(f"[WallaceTiernan] Need at least {MIN_RING_POINTS} ring points.")
                        continue
                    spread = _angular_spread(state["ring_points"], state["ring_ellipse"][0])
                    if spread < 180:
                        print(f"[WallaceTiernan] Ring points only span ~{spread:.0f} deg of the "
                              "circle; an ellipse fit that narrow is unreliable. Add points on "
                              "the far side of the dial (press 'r' to start over).")
                        continue
                    try:
                        flatten_matrix, center, radius = _build_flatten_matrix(
                            state["ring_ellipse"], frame.shape)
                    except ValueError as exc:
                        print(f"[WallaceTiernan] {exc} Press 'r' and re-click the ring.")
                        continue

                    (_, _), (semi_major, _), (semi_minor, _) = _ellipse_axes(state["ring_ellipse"])
                    tilt = math.degrees(math.acos(min(1.0, semi_minor / semi_major)))
                    state["ring_center"] = center
                    state["ring_radius"] = radius
                    state["pivot"] = center   # default: assume the hub sits exactly at the ring center
                    state["stage"] = "pivot"
                    print(f"[WallaceTiernan] Ring fitted (implied camera tilt ~{tilt:.1f} deg). "
                          "The yellow circle should now sit on the ticks - if it doesn't, press "
                          "'b' to redo the ring.\n"
                          "  Now click the NEEDLE PIVOT if its hub looks off-center, or press "
                          "ENTER to accept the ring center.")
                    continue

            elif key in (ord('b'), ord('B')):
                flatten_matrix = None
                reset_ring()
                print("[WallaceTiernan] Restarting the ring click.")
                continue

            # --- ENTER accepts the default for pivot / radius ---
            if key in (13, 10):
                if state["stage"] == "pivot":
                    state["stage"] = "radius"
                    print(f"[WallaceTiernan] Pivot = ring center "
                          f"({state['pivot'][0]:.0f}, {state['pivot'][1]:.0f}). "
                          "Now click the tick ring to set the scan radius, or ENTER for the "
                          "ring radius.")
                elif state["stage"] == "radius":
                    state["radius"] = state["ring_radius"]
                    state["stage"] = "points"
                    print(f"[WallaceTiernan] Scan radius = {state['radius']:.1f}px. "
                          f"Now click {num_points} reference ticks on the mmHg scale.")

            # --- clicks ---
            if state["click"] is not None:
                x, y = state["click"]
                state["click"] = None

                if state["stage"] == "ring":
                    state["ring_points"].append((x, y))
                    state["ring_ellipse"] = _fit_ring_ellipse(state["ring_points"])

                elif state["stage"] == "pivot":
                    # The click is where the hub visually sits in the current (ellipse-
                    # centered) flattened preview. Physically the pivot IS the ring
                    # center, so rebuild the warp to match: re-anchor its fixed point at
                    # the raw-frame location behind this click instead of the ellipse's
                    # own center, which pins this exact click to the ring center from now
                    # on - the ellipse-fit error, if any, moves elsewhere instead of
                    # sitting between the pivot and the ring.
                    inv = cv2.invertAffineTransform(np.asarray(flatten_matrix, dtype=np.float32))
                    pivot_raw = _transform_point(inv, (x, y))
                    linear = np.asarray(flatten_matrix, dtype=np.float64)[:, :2]
                    target = np.array(state["ring_center"], dtype=np.float64)
                    translation = target - linear @ np.array(pivot_raw, dtype=np.float64)
                    flatten_matrix = np.hstack([linear, translation.reshape(2, 1)])
                    state["pivot"] = state["ring_center"]
                    state["stage"] = "radius"
                    print(f"[WallaceTiernan] Needle pivot re-centered onto the ring "
                          f"({state['pivot'][0]:.0f}, {state['pivot'][1]:.0f}). "
                          "Now click a point on the tick ring to set the scan radius.")

                elif state["stage"] == "radius":
                    px, py = state["pivot"]
                    state["radius"] = math.hypot(x - px, y - py)
                    state["stage"] = "points"
                    print(f"[WallaceTiernan] Scan radius set to {state['radius']:.1f}px. "
                          f"Now click {num_points} reference ticks on the mmHg scale.")

                elif state["stage"] == "points":
                    value = _prompt_tick_value(len(state["ref_points"]) + 1, num_points)
                    state["ref_points"].append({"point": [x, y], "value": value})
                    print(f"  -> point {len(state['ref_points'])}/{num_points} recorded: {value} mmHg")
                    if len(state["ref_points"]) >= num_points:
                        state["stage"] = "done"

            if state["stage"] == "done":
                break
    finally:
        cv2.destroyWindow(win)
        cap.release()

    if state["stage"] != "done" or state["pivot"] is None or not state["radius"]:
        print("[WallaceTiernan] Calibration incomplete; not saved.")
        return False

    a0, slope, intercept, max_delta = _fit_calibration(state["ref_points"], state["pivot"])

    (rx, ry), (rw, rh), rang = state["ring_ellipse"]
    data = {
        "camera_index": camera_index,
        "flatten_matrix": np.asarray(flatten_matrix).tolist(),
        # the ellipse the warp was built from, in RAW camera coords (kept so the tilt
        # correction can be inspected or rebuilt without re-clicking)
        "ring_ellipse": {"center": [rx, ry], "axes": [rw, rh], "angle": rang},
        "ring_points": [list(p) for p in state["ring_points"]],
        # the rectified ring, in FLATTENED coords - the fixed target of the warp
        "flatten_center": list(state["ring_center"]),
        "flatten_radius": float(state["ring_radius"]),
        # needle geometry, also in flattened coords
        "pivot": list(state["pivot"]),
        "scan_radius": float(state["radius"]),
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


# ---------------------------------------------------------------------------
# Gauge
# ---------------------------------------------------------------------------

class WallaceTiernanGauge:
    """Interface for a Wallace & Tiernan analog absolute-pressure dial, read via a USB
    camera pointed at the gauge face. Returns mmHg readings off the dial's inner scale."""

    # The needle's peak dark-count (above the surrounding baseline) must reach this
    # fraction of the scan span to count as a confident detection. Lower it if a faint
    # gray needle is being missed; raise it if numbers/ticks trigger false positives.
    NEEDLE_SCORE_FRACTION = 0.12
    SMOOTHING_FRAMES = 5      # frames median-stacked per reading

    def __init__(self, camera_index=None, coords_file=None):
        """Opens the gauge camera and loads the saved calibration.

        :param camera_index: OpenCV camera index. If omitted, uses the index saved by
            `run_dial_calibration()`, so this never silently falls back to whatever
            camera another script already has open.
        :param coords_file: path to the calibration JSON (defaults next to this script)
        :raises FileNotFoundError: if no calibration exists yet.
        :raises RuntimeError: if the camera index can't be opened.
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
                f"Could not open camera index {self.camera_index}. It may be in use by "
                "another script or disconnected - run find_camera_index() to re-identify it."
            )

        self._clahe = cv2.createCLAHE(clipLimit=4.0, tileGridSize=(8, 8))

    def _load_calibration(self):
        with open(self.coords_file, encoding="utf-8") as f:
            data = json.load(f)
        self._saved_camera_index = data.get("camera_index")
        self.flatten_matrix = np.array(
            data.get("flatten_matrix", [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]), dtype=np.float64
        )
        # The rectified ring: the circle the tilt warp maps the dial onto. Used for the
        # overlay and as the fixed target if the transform is ever rebuilt.
        self.flatten_center = tuple(data.get("flatten_center", data.get("center")))
        self.flatten_radius = float(data.get("flatten_radius", data.get("radius")))
        # Needle pivot + scan radius: the polar center for needle detection and the
        # reference for all angle math.
        self.pivot = tuple(data.get("pivot", data.get("center")))
        self.scan_radius = float(data.get("scan_radius", data.get("radius")))
        self.ref_angle = float(data["ref_angle"])
        self.slope = float(data["slope"])
        self.intercept = float(data["intercept"])
        self.max_delta = float(data["max_delta"])

    def _flatten(self, frame):
        return _flatten_frame(frame, self.flatten_matrix)

    def _needle_polar_mask(self, gray):
        """Unwraps the frame into polar coordinates around the needle PIVOT and returns a
        (360, span) binary mask of 'darker-than-local-background' pixels."""
        px, py = self.pivot
        r = int(self.scan_radius)
        hub = int(0.12 * r)
        polar = cv2.warpPolar(gray, (r, 360), (float(px), float(py)), float(r),
                              cv2.INTER_LINEAR + cv2.WARP_POLAR_LINEAR)

        # Adaptive (local) threshold: a gray needle only has to be darker than the dial
        # face right around it, so this catches a faint needle that a global threshold
        # tuned for a black needle would miss.
        block_size = max(11, int(0.20 * r) | 1)
        mask = cv2.adaptiveThreshold(polar, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                     cv2.THRESH_BINARY_INV, block_size, 8)
        mask[:, :hub] = 0  # ignore the hub / pivot-screw cluster
        return mask, hub

    def _needle_score(self, mask, hub):
        """Turns the polar dark-mask into a per-angle 'how much of a radial line is dark'
        score (a Radon projection). The needle, dark along its whole length, makes a sharp
        peak; printed numbers/ticks only darken part of a radius."""
        dark_per_angle = mask[:, hub:].sum(axis=1).astype(np.float64) / 255.0
        pad = 5
        kernel = np.ones(2 * pad + 1) / (2 * pad + 1)
        wrapped = np.concatenate([dark_per_angle[-pad:], dark_per_angle, dark_per_angle[:pad]])
        smooth = np.convolve(wrapped, kernel, mode="same")[pad:-pad]
        return smooth - np.median(smooth)

    def _measure_needle_angle(self, gray):
        """Locates the needle around the calibrated pivot. Returns (angle_degrees,
        confidence), or (None, confidence) if nothing stands out enough to be the needle."""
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
        """Grabs a short burst of frames, median-stacks them, and returns the mmHg reading
        off the dial's inner scale (or None if the needle can't be confidently located or
        its angle falls in the dial's dead zone)."""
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


# ---------------------------------------------------------------------------
# Live view
# ---------------------------------------------------------------------------

def _label_panel(bgr, title):
    """Draws a title bar across the top of a panel (in place) and returns it."""
    cv2.rectangle(bgr, (0, 0), (bgr.shape[1], 34), (0, 0, 0), -1)
    cv2.putText(bgr, title, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    return bgr


def _draw_needle_overlay(bgr, gauge, angle, show_ring=False):
    """Draws the pivot marker, scan circle, the rectified tick ring, and (if detected)
    the needle line onto a BGR panel in place."""
    if show_ring:
        cx, cy = gauge.flatten_center
        cv2.circle(bgr, (int(cx), int(cy)), int(gauge.flatten_radius), (0, 255, 255), 1)

    px, py = int(gauge.pivot[0]), int(gauge.pivot[1])
    r = int(gauge.scan_radius)
    cv2.circle(bgr, (px, py), r, (255, 0, 0), 1)
    cv2.drawMarker(bgr, (px, py), (0, 0, 255), cv2.MARKER_CROSS, 12, 2)
    if angle is not None:
        rad = math.radians(angle)
        tip = (int(px + r * math.cos(rad)), int(py + r * math.sin(rad)))
        cv2.line(bgr, (px, py), tip, (0, 255, 0), 2)


def run_live_view(camera_index=1, coords_file=None):
    """Opens a live annotated video feed of the dial with the current mmHg reading, shown
    alongside the deglared and contrast-enhanced views the detector actually works on.
    Runs the calibration wizard automatically first if no saved calibration is found.
    Press 'c' to recalibrate, 'q' to quit."""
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

            if angle is not None:
                value, delta = gauge._angle_to_value(angle)
                if delta > gauge.max_delta * 1.05:
                    text, color = f"Out of range (delta={delta:.1f} deg)", (0, 0, 255)
                else:
                    text, color = f"{value:.1f} mmHg", (0, 255, 0)
            else:
                text, color = f"Needle not detected (score={confidence:.1f})", (0, 0, 255)

            actual = frame.copy()
            _draw_needle_overlay(actual, gauge, angle, show_ring=True)
            cv2.rectangle(actual, (0, 0), (actual.shape[1], 34), (0, 0, 0), -1)
            cv2.putText(actual, text, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)

            deglared_panel = _label_panel(cv2.cvtColor(deglared, cv2.COLOR_GRAY2BGR), "deglared")
            contrast_panel = cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR)
            _draw_needle_overlay(contrast_panel, gauge, angle)
            _label_panel(contrast_panel, "contrast (detector input)")

            combined = np.hstack([actual, deglared_panel, contrast_panel])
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