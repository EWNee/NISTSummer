# 6/26/26 Benjamin A. Smith
# polls OMEGA pressure sensor at a fixed rate for a set duration, logs to CSV

import cv2
import csv
import time
import numpy as np
from datetime import datetime
from pathlib import Path

from readOMEGA import readOMEGA, load_coords

# --- configuration ---
POLL_RATE_HZ = 20     # readings per second
DURATION_S   = 20    # total run time in seconds
# ---------------------

OUTPUT_DIR = Path(__file__).parent / "loggedOMEGAReadings"


def main():
    segment_coords = load_coords()

    cap = cv2.VideoCapture(1)
    if not cap.isOpened():
        cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        print("Error: Could not open camera.")
        return

    poll_interval = 1.0 / POLL_RATE_HZ
    n_samples = int(DURATION_S * POLL_RATE_HZ)

    print(f"Logging {n_samples} samples over {DURATION_S}s at {POLL_RATE_HZ} Hz — press Ctrl+C to stop early.")

    rows = []
    last_value = None

    try:
        for i in range(n_samples):
            t_start = time.monotonic()

            ret, frame = cap.read()
            pressure = None
            if ret:
                frame = cv2.flip(frame, -1)
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                pressure = readOMEGA(gray, segment_coords)

            if pressure is not None:
                last_value = pressure
                carried = 0
                print(f"  [{i+1}/{n_samples}] {pressure:.2f} Torr")
            else:
                carried = 1
                pressure = last_value
                if pressure is not None:
                    print(f"  [{i+1}/{n_samples}] read failed — carrying {pressure:.2f} Torr")
                else:
                    print(f"  [{i+1}/{n_samples}] read failed — no previous value")

            rows.append([datetime.now().isoformat(timespec='milliseconds'), pressure, carried])

            elapsed = time.monotonic() - t_start
            sleep_for = poll_interval - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)

    except KeyboardInterrupt:
        print("\nStopped early.")

    cap.release()

    if not rows:
        print("No data collected.")
        return

    timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = OUTPUT_DIR / f"omega_{timestamp_str}.csv"
    with open(out_path, 'w', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp", "pressure_torr", "carried"])
        writer.writerows(rows)

    total_carried = sum(r[2] for r in rows)
    print(f"Saved {len(rows)} rows ({total_carried} carried) → {out_path}")


if __name__ == "__main__":
    main()
