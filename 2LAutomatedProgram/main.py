"""GUI entrypoint for the automated 2L chamber control program.

    python main.py             # live hardware (default); toggle Virtual mode in the GUI
    python main.py --simulate  # optional shortcut to start virtual, no rig/serial/camera

Acquires the shared hardware lock so it can't run at the same time as
2LManualProgram/control_gui.py (which would corrupt relay state). In --simulate
mode the lock is skipped (no real hardware is touched). The GUI can switch modes
while idle by closing the old stack and rebuilding the window; modes never share
hardware objects or replay actuator states.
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

    from gui.main_window import MainWindow
    from hardware.instance_lock import HardwareLock, HardwareBusyError

    simulate = args.simulate  # live remains the default on every normal launch
    switching = False
    geometry = None
    while True:
        lock = None
        try:
            if not simulate:
                lock = HardwareLock().acquire()
            window = MainWindow(simulate=simulate)
        except Exception as e:
            if lock is not None:
                lock.release()
            title = "Hardware in use" if isinstance(e, HardwareBusyError) else "Could not start hardware"
            QMessageBox.critical(None, title, str(e))
            if switching and not simulate:
                # A failed attempt to enter live mode must not leave the UI live.
                simulate = True
                continue
            return 1

        if geometry is not None:
            window.restoreGeometry(geometry)
        window.show()
        try:
            result = app.exec()
        finally:
            if lock is not None:
                lock.release()
        requested = window.requested_simulate
        geometry = window.saveGeometry()
        window.deleteLater()
        if requested is None:
            return result
        simulate = requested
        switching = True


if __name__ == "__main__":
    raise SystemExit(main())
