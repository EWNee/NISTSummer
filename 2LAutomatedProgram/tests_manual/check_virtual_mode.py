"""Offscreen virtual-mode regression checks; never opens real hardware.

Run: python -m tests_manual.check_virtual_mode
"""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

from core import run_artifacts
from gui.main_window import MainWindow
from hardware.relay_link import SimulatedRelayBackend
from procedures.jobs import Job

_ROOT = Path(__file__).resolve().parent.parent


class VirtualModeChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # Any accidental real-device construction fails the check immediately.
        self.guards = [
            patch("hardware.relay_link._import_control_gui", side_effect=AssertionError("real relays")),
            patch("hardware.sensors._import_gauges", side_effect=AssertionError("real gauges")),
            patch("hardware.dpt._import_nidaqmx", side_effect=AssertionError("real DPT")),
            patch("hardware.hvps_ignition_stub._import_nidaqmx", side_effect=AssertionError("real ignition")),
        ]
        for guard in self.guards:
            guard.start()
            self.addCleanup(guard.stop)
        self.window = MainWindow(simulate=True)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)

    def test_virtual_controls_and_configuration(self):
        w = self.window
        self.assertTrue(w.virtual_toggle.isChecked())
        self.assertIn("NO HARDWARE I/O", w.windowTitle())
        self.assertIsInstance(w._backend, SimulatedRelayBackend)
        self.assertEqual(w.hub.read("mensor"), 760.0)
        self.assertIsNotNone(w._stack.dpt.read())
        w.hw["MFGV"].open()
        self.assertTrue(w._backend.get(w.hw["MFGV"].relay_num))
        w.ignition.set_charge_voltage(1.0)
        self.assertTrue(w._stack.dpt_recorder._data_dir.name == "virtual")
        config_dir = w._stack.timings_path.parent
        self.assertNotEqual(config_dir, _ROOT / "config")
        self.assertEqual(w.hw.overrides_path.parent, config_dir)
        self.assertEqual(w.hw.spt_gauge_path.parent, config_dir)
        self.assertEqual(w.fill_test._scheme_path.parent, config_dir)
        self.assertEqual(w._stack.fuels_gamma_path.parent, config_dir)
        live_timings = (_ROOT / "config" / "timings.yaml").read_bytes()
        w._stack.timings_path.write_text("virtual edit", encoding="utf-8")
        self.assertEqual((_ROOT / "config" / "timings.yaml").read_bytes(), live_timings)

    def test_switch_disabled_for_queue_and_workers(self):
        w = self.window
        w.engine.abort_current_subprocess()  # halt queue so test work cannot start
        w.engine.enqueue_job(Job(name="pending", steps=[]))
        w._refresh_mode_toggle()
        self.assertFalse(w.virtual_toggle.isEnabled())
        w.engine.clear_queue()
        for panel in (w.actuation, w.terminal, w.ignition_voltage_panel):
            with patch.object(type(panel), "is_running", new=property(lambda _: True)):
                self.assertTrue(w._mode_switch_busy())
        with patch.object(type(w.sensor_deck), "is_capturing", new=property(lambda _: True)):
            self.assertTrue(w._mode_switch_busy())
        w.hw.actuation_lock.acquire()
        try:
            self.assertTrue(w._mode_switch_busy())
        finally:
            w.hw.actuation_lock.release()
        w._refresh_mode_toggle()
        self.assertTrue(w.virtual_toggle.isEnabled())

    def test_confirmation_cancel_keeps_actual_mode(self):
        w = self.window
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            w.virtual_toggle.setChecked(False)
        self.assertIsNone(w.requested_simulate)
        self.assertTrue(w.virtual_toggle.isChecked())
        self.assertFalse(w.engine._shutdown.is_set())

    def test_confirmed_switch_stops_old_stack(self):
        w = self.window
        settings = w._stack.timings_path.parent
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            w.virtual_toggle.setChecked(False)
        self.assertIs(w.requested_simulate, False)
        self.assertFalse(w.sensor_deck._thread.is_alive())
        self.assertFalse(w.watchdog._thread.is_alive())
        self.assertFalse(w.engine._worker.is_alive())
        self.assertFalse(settings.exists())

    def test_unfinished_sensor_read_cancels_switch(self):
        w = self.window
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
             patch.object(QMessageBox, "warning"), \
             patch.object(w.sensor_deck, "stop", return_value=False):
            w.virtual_toggle.setChecked(False)
        self.assertIsNone(w.requested_simulate)
        self.assertTrue(w.virtual_toggle.isChecked())
        self.assertFalse(w.engine._shutdown.is_set())

    def test_virtual_artifacts_are_separate_and_marked(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(run_artifacts, "FILL_TEST_DIR", Path(directory)), \
                 patch.object(run_artifacts, "MIXING_VOLUME_DIR", Path(directory)):
                for save in (run_artifacts.save_fill_test_run, run_artifacts.save_mixing_volume_run):
                    out = save({"simulate": True}, label="virtual-check")
                    self.assertIsNone(out["error"])
                    self.assertEqual(out["json"].parent, Path(directory) / "virtual")
                    self.assertTrue(json.loads(out["json"].read_text())["simulate"])

    def test_superseded_manual_moves_still_block_switch(self):
        controller = self.window.actuation
        controller._pending.update((1, 2))
        controller._busy_gen["MFGV"] = 2
        controller._on_result("MFGV", 1, True, True, "")
        self.assertTrue(controller.is_running)
        controller._on_result("MFGV", 2, True, True, "")
        self.assertFalse(controller.is_running)

    def test_failed_live_lock_returns_to_virtual(self):
        code = r'''
from unittest.mock import patch
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget
from hardware.instance_lock import HardwareBusyError
import main
calls = []
class Lock:
    def acquire(self):
        calls.append("busy")
        raise HardwareBusyError("test lock busy")
class Window(QWidget):
    count = 0
    def __init__(self, *, simulate=False):
        super().__init__()
        assert simulate
        calls.append(simulate)
        Window.count += 1
        self.requested_simulate = False if Window.count == 1 else None
        QTimer.singleShot(0, self.close)
with patch("hardware.instance_lock.HardwareLock", Lock), patch("gui.main_window.MainWindow", Window), patch("PySide6.QtWidgets.QMessageBox.critical"), patch("sys.argv", ["main.py", "--simulate"]):
    assert main.main() == 0
assert calls == [True, "busy", True], calls
'''
        result = subprocess.run([sys.executable, "-c", code], cwd=_ROOT,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_entrypoint_defaults_live_and_rebuilds_with_lock_handoff(self):
        # Separate QApplication/event loop, but fake window and lock: no live I/O.
        code = r'''
from unittest.mock import patch
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget
import main
calls = []
class Lock:
    def acquire(self):
        calls.append("acquire")
        return self
    def release(self):
        calls.append("release")
class Window(QWidget):
    modes = iter([True, False, None])
    def __init__(self, *, simulate=False):
        super().__init__()
        calls.append(simulate)
        self.requested_simulate = next(self.modes)
        QTimer.singleShot(0, self.close)
with patch("hardware.instance_lock.HardwareLock", Lock), patch("gui.main_window.MainWindow", Window), patch("sys.argv", ["main.py"]):
    assert main.main() == 0
assert calls == ["acquire", False, "release", True, "acquire", False, "release"], calls
'''
        result = subprocess.run([sys.executable, "-c", code], cwd=_ROOT,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
