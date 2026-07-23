"""GUI entrypoint for the automated 2L chamber control program.

    python main.py             # live hardware
    python main.py --simulate  # simulated hardware, no rig, no serial/camera

Acquires the shared hardware lock so it can't run at the same time as
2LManualProgram/control_gui.py (which would corrupt relay state). In --simulate
mode the lock is skipped (no real hardware is touched).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main():
    ap = argparse.ArgumentParser(description="Automated 2L Chamber Control")
    ap.add_argument("--simulate", action="store_true",
                    help="Simulated hardware (no relays/sensors, no hardware lock).")
    args = ap.parse_args()

    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication(sys.argv)

    lock = None
    if not args.simulate:
        from hardware.instance_lock import HardwareLock, HardwareBusyError
        try:
            lock = HardwareLock().acquire()
        except HardwareBusyError as e:
            QMessageBox.critical(None, "Hardware in use", str(e))
            return 1

    from gui.main_window import MainWindow
    window = MainWindow(simulate=args.simulate)
    window.show()

    try:
        return app.exec()
    finally:
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
