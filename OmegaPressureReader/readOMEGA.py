# 6/24/26 Benjamin A. Smith
# reads OMEGA pressure sensor's 14-seg display
# generated with Claude

import cv2
import json
import numpy as np
from datetime import datetime
from pathlib import Path

# 14-segment layout (segments a–n):
#
#      aaa
#   __________
#  |\ k  i  l /|
# f|  \   |  /  |b
#  | k  \ | / l |
#   g         h
#  | n  / | \ m |
# e|  /   |  \  |c
#  |/ n   j   m \|
#   ----------
#      ddd
#
# a  top horizontal
# b  upper-right vertical
# c  lower-right vertical
# d  bottom horizontal
# e  lower-left vertical
# f  upper-left vertical
# g  middle-left horizontal  (left half of middle bar)
# h  middle-right horizontal (right half of middle bar)
# i  upper-center vertical   (top half of vertical cross)
# j  lower-center vertical   (bottom half of vertical cross)
# k  upper-left diagonal     (upper-left corner → center)
# l  upper-right diagonal    (upper-right corner → center)
# m  lower-right diagonal    (center → lower-right corner)
# n  lower-left diagonal     (center → lower-left corner)

# when TRUE, walks through click-to-set calibration for all digit/segment coords
CALIBRATION = False
# when TRUE, loads existing coords and lets you click individual points to move them
CALIBRATION_EDIT = False
# when TRUE, overlays segment sample points and allows cursor click to print coordinates
DEBUG = True

COORDS_FILE = Path(__file__).parent / "segment_coords.json"

_DIGIT_NAMES = ["hundreds", "tens", "ones", "tenths", "hundredths"]
_SEG_LABELS  = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i', 'j', 'k', 'l', 'm', 'n']
NUM_SEGS = 14

# bit encoding: bit 13 = a (MSB) … bit 0 = n (LSB)
# i.e. seg_val |= (1 << (13 - seg_index))
_A, _B, _C, _D, _E, _F = 1<<13, 1<<12, 1<<11, 1<<10, 1<<9, 1<<8
_G, _H, _I, _J         = 1<<7,  1<<6,  1<<5,  1<<4
_K, _L, _M, _N         = 1<<3,  1<<2,  1<<1,  1<<0

# standard 14-seg patterns for 0–9
# digits use only the outer perimeter (a–f) and the split middle bar (g, h)
# adjust here if the specific display uses non-standard encodings
_DIGIT_MAP = {
    _A|_B|_C|_D|_E|_F|_L|_N:        0,
    _I|_J:                          1,
    _A|_B|_D|_E|_G|_H:             2,
    _A|_B|_C|_D|_G|_H:             3,
    _B|_C|_F|_G|_H:                4,
    _A|_D|_F|_G|_M:             5,
    _A|_C|_D|_E|_F|_G|_H:         6,
    _A|_B|_C:                       7,
    _A|_B|_C|_D|_E|_F|_G|_H:      8,
    _A|_B|_C|_D|_F|_G|_H:         9,
}


# fraction of the digit's peak brightness a segment must reach to count as ON
REL_THRESHOLD = 0.35
# if the brightest segment in a digit is below this, the whole digit is off/invalid
MIN_ON_BRIGHTNESS = 30
# half-width of the pixel patch averaged per segment (2 → 5×5 patch)
SAMPLE_RADIUS = 2


def load_coords() -> list:
    if COORDS_FILE.exists():
        with open(COORDS_FILE) as f:
            data = json.load(f)
        return [[tuple(pt) for pt in digit] for digit in data]
    print('setup not calibrated, set CALIBRATION=True')
    raise SystemExit(1)


def save_coords(coords: list):
    with open(COORDS_FILE, 'w') as f:
        json.dump(coords, f, indent=2)
    print(f"Coordinates saved to {COORDS_FILE}")


def _decode_segments(seg_val: int) -> int:
    return _DIGIT_MAP.get(seg_val, -1)


def _sample_segment(gray: np.ndarray, x: int, y: int) -> float:
    h, w = gray.shape
    x0, x1 = max(0, x - SAMPLE_RADIUS), min(w, x + SAMPLE_RADIUS + 1)
    y0, y1 = max(0, y - SAMPLE_RADIUS), min(h, y + SAMPLE_RADIUS + 1)
    return float(gray[y0:y1, x0:x1].mean())


def _read_digit(gray: np.ndarray, digit_coords: list) -> tuple[int, list[float]]:
    brightnesses = [_sample_segment(gray, x, y) for x, y in digit_coords]
    peak = max(brightnesses)
    cutoff = peak * REL_THRESHOLD
    seg_val = 0
    if peak >= MIN_ON_BRIGHTNESS:
        for bit_pos, b in enumerate(brightnesses):
            if b >= cutoff:
                seg_val |= (1 << (NUM_SEGS - 1 - bit_pos))
    return seg_val, brightnesses


def readOMEGA(gray: np.ndarray, segment_coords: list) -> float | None:
    digits = []
    for digit_coords in segment_coords:
        seg_val, _ = _read_digit(gray, digit_coords)
        digits.append(_decode_segments(seg_val))

    if -1 in digits:
        return None

    return (digits[0] * 100
            + digits[1] * 10
            + digits[2]
            + digits[3] * 0.1
            + digits[4] * 0.01)


def _draw_debug(frame: np.ndarray, gray: np.ndarray, segment_coords: list) -> np.ndarray:
    overlay = frame.copy()
    for d_idx, digit_coords in enumerate(segment_coords):
        seg_val, brightnesses = _read_digit(gray, digit_coords)
        peak = max(brightnesses)
        for bit_pos, (x, y) in enumerate(digit_coords):
            on = bool(seg_val & (1 << (NUM_SEGS - 1 - bit_pos)))
            color = (0, 255, 0) if on else (0, 0, 255)
            cv2.circle(overlay, (x, y), SAMPLE_RADIUS + 2, color, 1)
            cv2.putText(overlay, f"{_SEG_LABELS[bit_pos]}:{brightnesses[bit_pos]:.0f}",
                        (x + 5, y - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.3, color, 1)

        digit = _decode_segments(seg_val)
        label = str(digit) if digit != -1 else '?'
        cx = digit_coords[0][0]
        cy = digit_coords[0][1] - 15
        cv2.putText(overlay, f"D{d_idx}={label} (pk:{peak:.0f})", (cx, cy),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 0), 1)
    return overlay


def run_calibration(cap: cv2.VideoCapture):
    new_coords = [[None] * NUM_SEGS for _ in range(len(_DIGIT_NAMES))]
    total = len(_DIGIT_NAMES) * NUM_SEGS

    state = {"d": 0, "s": 0, "done": False}

    def on_click(event, x, y, flags, param):
        if event != cv2.EVENT_LBUTTONDOWN or state["done"]:
            return
        d, s = state["d"], state["s"]
        new_coords[d][s] = (x, y)
        print(f"  [{_DIGIT_NAMES[d]}] seg {_SEG_LABELS[s]} → ({x}, {y})")
        s += 1
        if s >= NUM_SEGS:
            s = 0
            d += 1
        if d >= len(_DIGIT_NAMES):
            state["done"] = True
        state["d"], state["s"] = d, s

    win = "readOMEGA — CALIBRATION"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_click)

    print("\nCALIBRATION MODE")
    print("Click the center of each segment when prompted.")
    print(f"Segment order per digit: {' → '.join(_SEG_LABELS)}")
    print(f"Total clicks needed: {total}\n")

    while not state["done"]:
        ret, frame = cap.read()
        if not ret:
            print("Error: Failed to grab frame.")
            break

        frame = cv2.flip(frame, -1)
        overlay = frame.copy()

        d, s = state["d"], state["s"]
        done_count = d * NUM_SEGS + s
        prompt = (f"[{_DIGIT_NAMES[d]}]  seg [{_SEG_LABELS[s]}]"
                  f"  ({done_count}/{total})")

        cv2.rectangle(overlay, (0, 0), (overlay.shape[1], 50), (0, 0, 0), -1)
        cv2.addWeighted(overlay, 0.6, frame, 0.4, 0, overlay)
        cv2.putText(overlay, prompt, (10, 32),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)

        for di in range(len(_DIGIT_NAMES)):
            for si in range(NUM_SEGS):
                pt = new_coords[di][si]
                if pt is not None:
                    cv2.circle(overlay, pt, SAMPLE_RADIUS + 2, (0, 200, 0), -1)

        cv2.imshow(win, overlay)
        if cv2.waitKey(1) & 0xFF in (ord('q'), ord('Q')):
            print("Calibration cancelled.")
            cv2.destroyAllWindows()
            return

    cv2.destroyAllWindows()

    if state["done"]:
        save_coords(new_coords)
        print("\nCalibration complete. Set CALIBRATION = False to use the new coordinates.")


def run_calibration_edit(cap: cv2.VideoCapture):
    coords = load_coords()
    selected = None  # (digit_idx, seg_idx)
    shift = [0, 0]   # cumulative [dx, dy] applied to all points

    # arrow key codes returned by waitKeyEx on Windows
    _KEY_LEFT  = 2424832
    _KEY_RIGHT = 2555904
    _KEY_UP    = 2490368
    _KEY_DOWN  = 2621440

    def shift_all(dx, dy):
        for digit in coords:
            for i, (px, py) in enumerate(digit):
                digit[i] = (px + dx, py + dy)
        shift[0] += dx
        shift[1] += dy
        print(f"  shift all → dx={shift[0]:+d}  dy={shift[1]:+d}")

    def on_click(event, x, y, flags, param):
        nonlocal selected
        if event != cv2.EVENT_LBUTTONDOWN:
            return
        if selected is None:
            best, best_dist = None, float('inf')
            for di, digit in enumerate(coords):
                for si, (px, py) in enumerate(digit):
                    dist = ((x - px) ** 2 + (y - py) ** 2) ** 0.5
                    if dist < best_dist:
                        best_dist, best = dist, (di, si)
            if best_dist < 20:
                selected = best
                di, si = selected
                print(f"Selected [{_DIGIT_NAMES[di]}] seg [{_SEG_LABELS[si]}] — click new position")
        else:
            di, si = selected
            coords[di][si] = (x, y)
            print(f"  [{_DIGIT_NAMES[di]}] seg [{_SEG_LABELS[si]}] → ({x}, {y})")
            selected = None

    win = "readOMEGA — CALIBRATION EDIT"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_click)

    print("\nCALIBRATION EDIT MODE")
    print("Click a point to select it, click again to place it.")
    print("Arrow keys — shift all points 1px  |  s=save  q=quit without saving")

    while True:
        ret, frame = cap.read()
        if not ret:
            print("Error: Failed to grab frame.")
            break

        frame = cv2.flip(frame, -1)
        overlay = frame.copy()

        for di, digit in enumerate(coords):
            for si, (px, py) in enumerate(digit):
                if selected == (di, si):
                    cv2.circle(overlay, (px, py), SAMPLE_RADIUS + 5, (0, 255, 255), 2)
                else:
                    cv2.circle(overlay, (px, py), SAMPLE_RADIUS + 2, (0, 200, 0), -1)
                cv2.putText(overlay, _SEG_LABELS[si], (px + 4, py - 4),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.3, (0, 200, 0), 1)

        if selected is not None:
            di, si = selected
            msg = f"Moving [{_DIGIT_NAMES[di]}] / [{_SEG_LABELS[si]}] — click new position"
            cv2.putText(overlay, msg, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
        else:
            hint = f"click=select  arrows=shift all (dx={shift[0]:+d} dy={shift[1]:+d})  s=save  q=quit"
            cv2.putText(overlay, hint, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (180, 180, 180), 1)

        cv2.imshow(win, overlay)
        key = cv2.waitKeyEx(1)
        if key == _KEY_LEFT:
            shift_all(-1, 0)
        elif key == _KEY_RIGHT:
            shift_all(1, 0)
        elif key == _KEY_UP:
            shift_all(0, -1)
        elif key == _KEY_DOWN:
            shift_all(0, 1)
        elif key & 0xFF in (ord('q'), ord('Q')):
            print("Exiting without saving.")
            break
        elif key & 0xFF in (ord('s'), ord('S')):
            save_coords(coords)
            break

    cv2.destroyAllWindows()


def main():
    cap = cv2.VideoCapture(1)
    if not cap.isOpened():
        cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("Error: Could not open camera.")
        return

    if CALIBRATION:
        run_calibration(cap)
        cap.release()
        return

    if CALIBRATION_EDIT:
        run_calibration_edit(cap)
        cap.release()
        return

    segment_coords = load_coords()

    print("Press 'r' to read pressure | 'q' to quit")
    if DEBUG:
        print("DEBUG mode ON — green = ON, red = OFF | click to print coordinates")

    win = "readOMEGA"
    cv2.imshow(win, np.zeros((100, 100, 3), dtype=np.uint8))
    if DEBUG:
        cv2.setMouseCallback(win, lambda event, x, y, *_:
                             print(f"({x}, {y})") if event == cv2.EVENT_LBUTTONDOWN else None)

    while True:
        ret, frame = cap.read()
        if not ret:
            print("Error: Failed to grab frame.")
            break

        frame = cv2.flip(frame, -1)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        display = frame
        if DEBUG:
            display = _draw_debug(frame, gray, segment_coords)

        cv2.imshow(win, display)

        key = cv2.waitKey(1) & 0xFF
        if key in (ord('q'), ord('Q')):
            break
        elif key in (ord('r'), ord('R')):
            pressure = readOMEGA(gray, segment_coords)
            if pressure is not None:
                print(f"Pressure: {pressure:.2f} Torr")
            else:
                print("Read failed — check coordinates or threshold.")
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                out_path = Path(__file__).parent / "failed_reads" / f"failed_read_{timestamp}.jpg"
                cv2.imwrite(str(out_path), display)
                print(f"Frame saved to {out_path}")

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
