# 6/24/26 Benjamin A. Smith
# reads OMEGA pressure sensor's 7-seg display
# generated with Claude

import cv2
import numpy as np

# Segment layout — coords order per digit: [a, b, c, d, e, f, g]
#
#   aaa
#  f   b
#  f   b
#   ggg
#  e   c
#  e   c
#   ddd

SEGMENT_COORDS = [
    # hundreds
    [(0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0)],
    # tens
    [(0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0)],
    # ones
    [(0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0)],
    # tenths
    [(0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0)],
    # hundredths
    [(0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0), (0, 0)],
]

# fraction of the digit's peak brightness a segment must reach to count as ON
REL_THRESHOLD = 0.5
# if the brightest segment in a digit is below this, the whole digit is considered off/invalid
MIN_ON_BRIGHTNESS = 30
# half-width of the pixel patch averaged per segment (2 → 5x5 patch)
SAMPLE_RADIUS = 2
# when TRUE, overlays segmant sample points and allows cursor click to print coordinates
DEBUG = True

# bit 6 = segment a (top), bit 0 = segment g (middle)
_DIGIT_MAP = {
    0b1111110: 0,
    0b0110000: 1,
    0b1101101: 2,
    0b1111001: 3,
    0b0110011: 4,
    0b1011011: 5,
    0b1011111: 6,
    0b1110000: 7,
    0b1111111: 8,
    0b1111011: 9,
}

_SEG_LABELS = ['a', 'b', 'c', 'd', 'e', 'f', 'g']


# maps a 7-bit segment pattern to its digit (0-9), or -1 if unrecognised
def _decode_segments(seg_val: int) -> int:
    return _DIGIT_MAP.get(seg_val, -1)


# returns average brightness of a pixel patch centered at (x, y)
def _sample_segment(gray: np.ndarray, x: int, y: int) -> float:
    h, w = gray.shape
    x0, x1 = max(0, x - SAMPLE_RADIUS), min(w, x + SAMPLE_RADIUS + 1)
    y0, y1 = max(0, y - SAMPLE_RADIUS), min(h, y + SAMPLE_RADIUS + 1)
    return float(gray[y0:y1, x0:x1].mean())


# samples all 7 segments of a digit and returns its segment pattern and raw brightnesses
def _read_digit(gray: np.ndarray, digit_coords: list) -> tuple[int, list[float]]:
    brightnesses = [_sample_segment(gray, x, y) for x, y in digit_coords]
    peak = max(brightnesses)
    cutoff = peak * REL_THRESHOLD
    seg_val = 0
    if peak >= MIN_ON_BRIGHTNESS:
        for bit_pos, b in enumerate(brightnesses):
            if b >= cutoff:
                seg_val |= (1 << (6 - bit_pos))
    return seg_val, brightnesses


# captures a frame and returns the pressure reading in Torr, or None on failure
def readOMEGA(cap: cv2.VideoCapture) -> float | None:
    ret, frame = cap.read()
    if not ret:
        return None

    frame = cv2.flip(frame, -1)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    digits = []
    for digit_coords in SEGMENT_COORDS:
        seg_val, _ = _read_digit(gray, digit_coords)
        digits.append(_decode_segments(seg_val))

    if -1 in digits:
        return None

    return (digits[0] * 100
            + digits[1] * 10
            + digits[2]
            + digits[3] * 0.1
            + digits[4] * 0.01)


# overlays segment sample points and decoded digit labels onto the frame
def _draw_debug(frame: np.ndarray, gray: np.ndarray) -> np.ndarray:
    overlay = frame.copy()
    for d_idx, digit_coords in enumerate(SEGMENT_COORDS):
        seg_val, brightnesses = _read_digit(gray, digit_coords)
        peak = max(brightnesses)
        for bit_pos, (x, y) in enumerate(digit_coords):
            on = bool(seg_val & (1 << (6 - bit_pos)))
            color = (0, 255, 0) if on else (0, 0, 255)
            cv2.circle(overlay, (x, y), SAMPLE_RADIUS + 2, color, 1)
            cv2.putText(overlay, f"{_SEG_LABELS[bit_pos]}:{brightnesses[bit_pos]:.0f}",
                        (x + 5, y - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.3, color, 1)

        digit = _decode_segments(seg_val)
        label = str(digit) if digit != -1 else '?'
        if digit_coords[0] != (0, 0):
            cx = digit_coords[0][0]
            cy = digit_coords[0][1] - 15
            cv2.putText(overlay, f"D{d_idx}={label} (pk:{peak:.0f})", (cx, cy),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 0), 1)
    return overlay


# opens the camera and runs the live display loop
def main():
    cap = cv2.VideoCapture(1)
    if not cap.isOpened():
        cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("Error: Could not open camera.")
        return

    print("Press 'r' to read pressure | 'q' to quit")
    if DEBUG:
        print("DEBUG mode ON — green dots = segment ON, red = OFF | click to print coordinates")

    cv2.imshow("readOMEGA", np.zeros((100, 100, 3), dtype=np.uint8))
    if DEBUG:
        cv2.setMouseCallback("readOMEGA", lambda event, x, y, *_:
                             print(f"({x}, {y})") if event == cv2.EVENT_LBUTTONDOWN else None)

    while True:
        ret, frame = cap.read()
        if not ret:
            print("Error: Failed to grab frame.")
            break

        frame = cv2.flip(frame, -1)
        display = frame
        if DEBUG:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            display = _draw_debug(frame, gray)

        cv2.imshow("readOMEGA", display)

        key = cv2.waitKey(1) & 0xFF
        if key in (ord('q'), ord('Q')):
            break
        elif key in (ord('r'), ord('R')):
            pressure = readOMEGA(cap)
            if pressure is not None:
                print(f"Pressure: {pressure:.2f} Torr")
            else:
                print("Read failed — check coordinates or threshold.")

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
