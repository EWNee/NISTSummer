import json
from pathlib import Path

import cv2
import numpy as np
import serial

# The Wallace & Tiernan analog dial reader lives in its own module (it is large and
# self-contained), but is re-exported here so every consumer can pull all gauges from
# a single import, exactly as they do for the serial/OMEGA gauges below.
from wallaceTiernanGauge import (  # noqa: F401
    WallaceTiernanGauge,
    run_dial_calibration,
    run_live_view,
)


class BaratronGauge:
    """Interface for an MKS Baratron pressure gauge via serial communication."""

    def __init__(self, port_input: int):
        """Initializes the Baratron gauge with its specific serial configurations.

        :param port_input: Zero-indexed COM port offset (e.g., 3 maps to COM4)
        """
        self.com_port = f"COM{port_input + 1}"
        self.serial_settings = {
            "port": self.com_port,
            "baudrate": 9600,
            "bytesize": serial.SEVENBITS,
            "parity": serial.PARITY_ODD,
            "stopbits": serial.STOPBITS_ONE,
            "timeout": 5.0,
        }

    def read_pressure(self):
        """Queries the Baratron gauge and returns the float reading in Torr."""
        print(f"[Baratron] Attempting to connect to {self.com_port}...")
        raw_data = ""

        try:
            with serial.Serial(**self.serial_settings) as ser:
                ser.reset_input_buffer()

                command = "?AV1\r"
                ser.write(command.encode("ascii"))

                raw_bytes = ser.read_until(b"\r")

                if raw_bytes:
                    raw_data = raw_bytes.decode("ascii").strip()
                    print(f"[Baratron] Raw string received: '{raw_data}'")
                    return float(raw_data)
                else:
                    print(
                        f"[Baratron] Warning: No response from gauge on {self.com_port} (Timeout)."
                    )
                    return None

        except serial.SerialException as e:
            print(
                f"[Baratron] Serial Error: Could not open {self.com_port}.\nDetails: {e}"
            )
            return None
        except ValueError:
            print(
                f"[Baratron] Parsing Error: Could not convert '{raw_data}' to a decimal number."
            )
            return None


class MensorCPT6100Gauge:
    """Interface for a Mensor CPT6100 pressure transducer via serial communication."""

    # Built-in unit conversion factors to Torr
    TO_TORR_MULTIPLIERS = {
        "psi": 51.714932572,
        "bar": 750.0616827,
        "kpa": 7.500616827,
        "atm": 760.0,
        "torr": 1.0,
    }

    def __init__(self, port: str = "COM1", address: str = "*", native_unit: str = "kpa"):
        """Initializes the Mensor gauge with its hardware configurations."""
        self.port = port
        self.address = address
        self.native_unit = native_unit.lower().strip()
        self.serial_settings = {
            "port": self.port,
            "baudrate": 57600,
            "bytesize": serial.EIGHTBITS,
            "parity": serial.PARITY_NONE,
            "stopbits": serial.STOPBITS_ONE,
            "timeout": 1.5,
        }

    def read_raw(self):
        """Queries the Mensor transducer and returns its raw float reading."""
        print(f"[Mensor] Attempting to connect to {self.port}...")

        try:
            with serial.Serial(**self.serial_settings) as ser:
                ser.reset_input_buffer()
                ser.reset_output_buffer()

                command = f"#{self.address}?\r"
                ser.write(command.encode("ascii"))

                response_bytes = ser.readline()

                if not response_bytes:
                    print(f"[Mensor] Warning: Sensor did not reply on {self.port}.")
                    return None

                response_str = response_bytes.decode("ascii").strip()
                parts = response_str.split()

                if len(parts) >= 2:
                    return float(parts[1])
                else:
                    print(
                        f"[Mensor] Error: Malformed string received: {response_str}"
                    )
                    return None

        except serial.SerialException as se:
            print(f"[Mensor] Serial Connection error: {se}")
            return None
        except ValueError:
            print(f"[Mensor] Parsing Error: Could not convert output to float.")
            return None

    def read_pressure_torr(self):
        """Reads the raw pressure and automatically converts it to Torr."""
        raw_value = self.read_raw()
        if raw_value is None:
            return None

        multiplier = self.TO_TORR_MULTIPLIERS.get(self.native_unit, 1.0)
        return raw_value * multiplier


class OmegaGauge:
    """Interface for an OMEGA static pressure gauge, read via USB camera OCR of its 14-segment display."""

    NUM_SEGS = 14

    # bit encoding: bit 13 = a (MSB) ... bit 0 = n (LSB)
    _A, _B, _C, _D, _E, _F = 1 << 13, 1 << 12, 1 << 11, 1 << 10, 1 << 9, 1 << 8
    _G, _H, _I, _J = 1 << 7, 1 << 6, 1 << 5, 1 << 4
    _K, _L, _M, _N = 1 << 3, 1 << 2, 1 << 1, 1 << 0

    # standard 14-seg patterns for 0-9 (outer perimeter a-f plus split middle bar g, h)
    DIGIT_MAP = {
        _A | _B | _C | _D | _E | _F | _L | _N: 0,
        _I | _J: 1,
        _A | _B | _D | _E | _G | _H: 2,
        _A | _B | _C | _D | _G | _H: 3,
        _B | _C | _F | _G | _H: 4,
        _A | _D | _F | _G | _M: 5,
        _A | _C | _D | _E | _F | _G | _H: 6,
        _A | _B | _C: 7,
        _A | _B | _C | _D | _E | _F | _G | _H: 8,
        _A | _B | _C | _D | _F | _G | _H: 9,
    }

    # fraction of the digit's peak brightness a segment must reach to count as ON
    REL_THRESHOLD = 0.35
    # if the brightest segment in a digit is below this, the whole digit is off/invalid
    MIN_ON_BRIGHTNESS = 30
    # half-width of the pixel patch averaged per segment (2 -> 5x5 patch)
    SAMPLE_RADIUS = 2

    DEFAULT_COORDS_FILE = Path(__file__).resolve().parents[2] / "OmegaPressureReader" / "segment_coords.json"

    def __init__(self, camera_index: int = 1, coords_file: str = None):
        """Initializes the OMEGA gauge's USB display-reading camera and calibration coordinates.

        :param camera_index: OpenCV camera index for the USB camera pointed at the display
        :param coords_file: path to segment_coords.json (defaults to OmegaPressureReader/segment_coords.json)
        """
        self.camera_index = camera_index
        self.coords_file = Path(coords_file) if coords_file else self.DEFAULT_COORDS_FILE
        self.segment_coords, self.sign_coord = self._load_coords()

        self.cap = cv2.VideoCapture(self.camera_index)
        if not self.cap.isOpened():
            self.cap = cv2.VideoCapture(0)

    def _load_coords(self):
        if not self.coords_file.exists():
            print(f"[Omega] Error: calibration file not found at {self.coords_file}.")
            return [], None
        with open(self.coords_file) as f:
            data = json.load(f)

        if isinstance(data, dict):
            digits = [[tuple(pt) for pt in digit] for digit in data.get("digits", [])]
            sign_pt = data.get("sign")
            sign_coord = tuple(sign_pt) if sign_pt else None
            return digits, sign_coord

        # legacy format: bare list of digits, no negative-sign point calibrated yet
        digits = [[tuple(pt) for pt in digit] for digit in data]
        return digits, None

    def _sample_segment(self, gray: np.ndarray, x: int, y: int) -> float:
        h, w = gray.shape
        x0, x1 = max(0, x - self.SAMPLE_RADIUS), min(w, x + self.SAMPLE_RADIUS + 1)
        y0, y1 = max(0, y - self.SAMPLE_RADIUS), min(h, y + self.SAMPLE_RADIUS + 1)
        return float(gray[y0:y1, x0:x1].mean())

    def _read_digit(self, gray: np.ndarray, digit_coords: list) -> int:
        brightnesses = [self._sample_segment(gray, x, y) for x, y in digit_coords]
        peak = max(brightnesses)
        if peak < self.MIN_ON_BRIGHTNESS:
            # all segments dark -> blank digit (e.g. leading-zero blanking), treat as 0
            return 0
        cutoff = peak * self.REL_THRESHOLD
        seg_val = 0
        for bit_pos, b in enumerate(brightnesses):
            if b >= cutoff:
                seg_val |= (1 << (self.NUM_SEGS - 1 - bit_pos))
        return self.DIGIT_MAP.get(seg_val, -1)

    def _read_sign(self, gray: np.ndarray) -> bool:
        """Returns True if the negative-sign segment (left of the display) is lit."""
        if self.sign_coord is None:
            return False
        x, y = self.sign_coord
        return self._sample_segment(gray, x, y) >= self.MIN_ON_BRIGHTNESS

    def read_pressure(self):
        """Grabs a frame from the camera and decodes the OMEGA display into a Torr reading."""
        print(f"[Omega] Attempting to read from camera {self.camera_index}...")

        if not self.segment_coords:
            print("[Omega] Error: no calibration coordinates loaded.")
            return None

        if not self.cap.isOpened():
            print(f"[Omega] Warning: camera {self.camera_index} is not open.")
            return None

        ret, frame = self.cap.read()
        if not ret:
            print("[Omega] Warning: Failed to grab frame from camera.")
            return None

        frame = cv2.flip(frame, -1)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

        digits = [self._read_digit(gray, digit_coords) for digit_coords in self.segment_coords]

        if -1 in digits:
            print("[Omega] Warning: could not decode one or more digits.")
            return None

        value = (digits[0] * 100
                 + digits[1] * 10
                 + digits[2]
                 + digits[3] * 0.1
                 + digits[4] * 0.01)

        if self._read_sign(gray):
            value = -value

        return value

    def release(self):
        """Releases the underlying camera capture."""
        if self.cap.isOpened():
            self.cap.release()


# ---------------------------------------------------------------------------
# OMEGA calibration (interactive, click-to-set segment coordinates)
# ---------------------------------------------------------------------------
_OMEGA_DIGIT_NAMES = ["hundreds", "tens", "ones", "tenths", "hundredths"]
_OMEGA_SEG_LABELS = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i', 'j', 'k', 'l', 'm', 'n']
_OMEGA_SIGN_LABEL = "sign"


def _open_omega_camera(camera_index: int) -> "cv2.VideoCapture":
    cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        cap = cv2.VideoCapture(0)
    return cap


def run_omega_calibration(camera_index: int, coords_file: Path) -> bool:
    """Interactive click-to-set calibration for a fresh segment_coords.json.

    Opens its own camera window; click the center of each segment in the
    order prompted (5 digits x 14 segments, then the negative-sign segment
    to the left of the display). Press 'q' to cancel.
    Returns True if a full set of coordinates was captured and saved.
    """
    cap = _open_omega_camera(camera_index)
    if not cap.isOpened():
        print(f"[Omega] Calibration error: could not open camera {camera_index}.")
        return False

    num_segs = OmegaGauge.NUM_SEGS
    item_names = _OMEGA_DIGIT_NAMES + [_OMEGA_SIGN_LABEL]
    segs_per_item = [num_segs] * len(_OMEGA_DIGIT_NAMES) + [1]
    new_coords = [[None] * n for n in segs_per_item]
    total = sum(segs_per_item)
    state = {"d": 0, "s": 0, "done": False}

    def on_click(event, x, y, flags, param):
        if event != cv2.EVENT_LBUTTONDOWN or state["done"]:
            return
        d, s = state["d"], state["s"]
        new_coords[d][s] = (x, y)
        s += 1
        if s >= segs_per_item[d]:
            s = 0
            d += 1
        if d >= len(item_names):
            state["done"] = True
        state["d"], state["s"] = d, s

    win = "OMEGA Calibration"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_click)

    try:
        while not state["done"]:
            ret, frame = cap.read()
            if not ret:
                break
            frame = cv2.flip(frame, -1)
            overlay = frame.copy()

            d, s = state["d"], state["s"]
            done_count = sum(segs_per_item[:d]) + s
            seg_label = _OMEGA_SIGN_LABEL if item_names[d] == _OMEGA_SIGN_LABEL else _OMEGA_SEG_LABELS[s]
            prompt = f"[{item_names[d]}] seg [{seg_label}] ({done_count}/{total})"
            cv2.rectangle(overlay, (0, 0), (overlay.shape[1], 50), (0, 0, 0), -1)
            cv2.addWeighted(overlay, 0.6, frame, 0.4, 0, overlay)
            cv2.putText(overlay, prompt, (10, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)

            for di in range(len(item_names)):
                for si in range(segs_per_item[di]):
                    pt = new_coords[di][si]
                    if pt is not None:
                        cv2.circle(overlay, pt, OmegaGauge.SAMPLE_RADIUS + 2, (0, 200, 0), -1)

            cv2.imshow(win, overlay)
            if cv2.waitKey(1) & 0xFF in (ord('q'), ord('Q')):
                break
    finally:
        cv2.destroyWindow(win)
        cap.release()

    if not state["done"]:
        return False

    digits_out = new_coords[:len(_OMEGA_DIGIT_NAMES)]
    sign_out = new_coords[len(_OMEGA_DIGIT_NAMES)][0]
    with open(coords_file, 'w') as f:
        json.dump({"digits": digits_out, "sign": sign_out}, f, indent=2)
    return True


def run_omega_calibration_edit(camera_index: int, coords_file: Path) -> bool:
    """Interactive edit of an existing segment_coords.json.

    Click a point to select it, click again to place it. Arrow keys shift
    every point by 1px (useful if the camera/display shifted uniformly).
    Press 's' to save, 'q' to quit without saving.
    Returns True if changes were saved.
    """
    if not coords_file.exists():
        print(f"[Omega] Calibration edit error: no existing coords at {coords_file}.")
        return False

    with open(coords_file) as f:
        data = json.load(f)

    if isinstance(data, dict):
        digits = [[tuple(pt) for pt in digit] for digit in data.get("digits", [])]
        sign_pt = data.get("sign")
        sign = tuple(sign_pt) if sign_pt else None
    else:
        # legacy format: bare list of digits, no negative-sign point calibrated yet
        digits = [[tuple(pt) for pt in digit] for digit in data]
        sign = None

    if sign is None and digits:
        # seed a starting point for the negative-sign segment, left of the first digit
        fx, fy = digits[0][0]
        sign = (max(0, fx - 60), fy)

    coords = digits + [[sign]]
    sign_index = len(digits)

    cap = _open_omega_camera(camera_index)
    if not cap.isOpened():
        print(f"[Omega] Calibration error: could not open camera {camera_index}.")
        return False

    selected = None
    saved = False

    # arrow key codes returned by waitKeyEx on Windows
    _KEY_LEFT, _KEY_RIGHT, _KEY_UP, _KEY_DOWN = 2424832, 2555904, 2490368, 2621440

    def shift_all(dx, dy):
        for digit in coords:
            for i, (px, py) in enumerate(digit):
                digit[i] = (px + dx, py + dy)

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
        else:
            di, si = selected
            coords[di][si] = (x, y)
            selected = None

    win = "OMEGA Calibration Edit"
    cv2.namedWindow(win)
    cv2.setMouseCallback(win, on_click)

    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            frame = cv2.flip(frame, -1)
            overlay = frame.copy()

            for di, digit in enumerate(coords):
                for si, (px, py) in enumerate(digit):
                    if selected == (di, si):
                        cv2.circle(overlay, (px, py), OmegaGauge.SAMPLE_RADIUS + 5, (0, 255, 255), 2)
                    else:
                        cv2.circle(overlay, (px, py), OmegaGauge.SAMPLE_RADIUS + 2, (0, 200, 0), -1)
                    label = _OMEGA_SIGN_LABEL if di == sign_index else _OMEGA_SEG_LABELS[si]
                    cv2.putText(overlay, label, (px + 4, py - 4),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.3, (0, 200, 0), 1)

            hint = "click=select/place  arrows=shift all  s=save  q=quit"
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
                break
            elif key & 0xFF in (ord('s'), ord('S')):
                saved = True
                break
    finally:
        cv2.destroyWindow(win)
        cap.release()

    if saved:
        digits_out = coords[:sign_index]
        sign_out = coords[sign_index][0]
        with open(coords_file, 'w') as f:
            json.dump({"digits": digits_out, "sign": sign_out}, f, indent=2)
    return saved


# ==========================================
# EXECUTION BLOCK
# ==========================================
if __name__ == "__main__":
    print("--- Starting Gauge Readings (Class-Based) ---\n")

    # 1. Initialize and read from the Baratron Gauge (COM4)
    baratron = BaratronGauge(port_input=3)
    baratron_pressure = baratron.read_pressure()

    if baratron_pressure is not None:
        print(f"-> Baratron Success! Pressure (Torr): {baratron_pressure}\n")
    else:
        print("-> Baratron reading failed.\n")

    print("-" * 40)

    # 2. Initialize and read from the Mensor CPT6100 Gauge (COM1)
    mensor = MensorCPT6100Gauge(port="COM1", address="*", native_unit="kpa")
    mensor_pressure_torr = mensor.read_pressure_torr()

    if mensor_pressure_torr is not None:
        print(f"-> Mensor Success! Pressure (Torr): {mensor_pressure_torr:.4f}\n")
    else:
        print("-> Mensor reading failed.\n")

    print("-" * 40)

    # 3. Initialize and read from the OMEGA Gauge (USB display-reading camera)
    omega = OmegaGauge(camera_index=1)
    omega_pressure = omega.read_pressure()
    omega.release()

    if omega_pressure is not None:
        print(f"-> Omega Success! Pressure (Torr): {omega_pressure:.2f}\n")
    else:
        print("-> Omega reading failed.\n")

    print("-" * 40)

    # 4. Initialize and read from the Wallace & Tiernan dial (USB camera reading the
    #    analog needle). Needs a saved calibration; skip gracefully if none exists.
    try:
        wallace = WallaceTiernanGauge()
        wallace_pressure = wallace.read_pressure()
        wallace.release()

        if wallace_pressure is not None:
            print(f"-> Wallace & Tiernan Success! Pressure (mmHg): {wallace_pressure:.2f}\n")
        else:
            print("-> Wallace & Tiernan reading failed.\n")
    except FileNotFoundError as e:
        print(f"-> Wallace & Tiernan not calibrated, skipping: {e}\n")

    print("--- Readings Completed ---")