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
import time
import unittest
from pathlib import Path
from threading import Event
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

    def _preview_walkthrough(self, points=1):
        w = self.window
        w.tabs.setCurrentIndex(1)
        panel = w.sweep_builder
        fuel = next(row for row in panel._fuel_rows if row.valve == "V2")
        fuel.combo.setCurrentText("METHANE")
        fuel.frac.setValue(1.0)
        panel.phi_steps.setValue(points)
        panel.p_steps.setValue(1)
        panel.preview_btn.click()
        self.assertEqual(panel.table.rowCount(), points)
        return panel

    def _wait_until(self, predicate, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.005)
        self.fail(f"Walkthrough did not reach expected state: "
                  f"{self.window.sweep_builder.walkthrough_status.text()}")

    def test_walkthrough_paces_queued_overrides_without_reading_pressure(self):
        w = self.window
        panel = self._preview_walkthrough()
        panel.walkthrough_speed.setValue(20.0)
        fields = w.timing_overrides._fields
        # Change timings AFTER Preview. Only the queued values should be used.
        for (_, key), (field, _) in fields.items():
            if key.endswith(("duration_sec", "settle_sec", "purge_sec", "evac_sec",
                             "fill_wait_sec", "log_interval_sec")):
                field.setText("0")
        fields["evacuate_chamber_with_mixing_pump", "mp32_settle_sec"][0].setText("3")
        fields["add_gas_reactants", "log_interval_sec"][0].setText("1")
        fields["global", "motor_valve_open_sec"][0].setText("1")
        fields["global", "motor_valve_close_sec"][0].setText("2")
        fields["ignition_post_ignition", "daq_head_start_ms"][0].setText("200")
        fields["ignition_circuit", "discharge_pulse_ms"][0].setText("400")
        ctx = w.engine.ctx
        events = []
        w.engine.on_job_status.append(lambda _, state, detail: events.append((state, detail)))
        with patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok), \
             patch.object(ctx, "sleep", wraps=ctx.sleep) as sleeps, \
             patch.object(ctx, "pause_for_actuation", wraps=ctx.pause_for_actuation) as travel, \
             patch.object(w.hw["SPT"], "read", side_effect=AssertionError("pressure read")) as read, \
             patch.object(w._stack.dpt_recorder, "arm", side_effect=AssertionError("DPT arm")) as arm:
            start = time.monotonic()
            panel.queue_btn.click()
            panel.walkthrough_speed.setValue(1.0)  # changing the form doesn't alter queued jobs
            self._wait_until(lambda: panel.walkthrough_status.text().startswith("Running"))
            self.assertIn("20×", panel.walkthrough_status.text())
            self._wait_until(lambda: panel.walkthrough_status.text().startswith("Complete"))
            self.assertGreaterEqual(time.monotonic() - start, 0.15)  # 3 s settle / 20×
            self.assertIn(0.05, [call.args[0] for call in travel.call_args_list])
            self.assertIn(0.1, [call.args[0] for call in travel.call_args_list])
            delays = [call.args[0] for call in sleeps.call_args_list]
            self.assertIn(3, delays)
            self.assertGreaterEqual(delays.count(1), 9)  # 2 settles + leak window per gas
            self.assertIn(0.2, delays)  # ignition head start
            self.assertIn(0.4, delays)  # ignition pulse
            read.assert_not_called()
            arm.assert_not_called()
        self.assertEqual(sum(state == "running" for state, _ in events), 12)
        self.assertFalse(w.engine.queued_jobs())
        self.assertEqual(w.hub.read("mensor"), 760.0)  # no simulated pressure changes
        self.assertIsNone(ctx.walkthrough_speed)
        self.assertTrue(ctx.skip_waits)  # unrelated virtual actions unchanged

    def test_walkthrough_abort_interrupts_a_long_configured_wait(self):
        w = self.window
        panel = self._preview_walkthrough()
        panel.walkthrough_speed.setValue(1.0)
        fields = w.timing_overrides._fields
        fields["global", "motor_valve_open_sec"][0].setText("0")
        fields["evacuate_chamber_with_mixing_pump", "mp32_settle_sec"][0].setText("300")
        ctx = w.engine.ctx
        entered_wait = Event()
        sleep = ctx.sleep

        def mark_sleep(seconds):
            if seconds == 300:
                entered_wait.set()
            sleep(seconds)

        with patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok), \
             patch.object(ctx, "sleep", side_effect=mark_sleep):
            panel.queue_btn.click()
            self._wait_until(lambda: entered_wait.is_set()
                             and "1×" in panel.walkthrough_status.text(), timeout=2)
            w.engine.abort_current_subprocess()
            self._wait_until(lambda: "1 stopped" in panel.walkthrough_status.text(), timeout=2)
        self.assertFalse(w.engine.is_running)
        self.assertTrue(ctx.skip_waits)

    def test_walkthrough_shows_pause_and_stopped_jobs(self):
        w = self.window
        panel = self._preview_walkthrough(points=2)
        w.hw["MFGV"].open()  # non-default state blocks the first step
        with patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok):
            panel.queue_btn.click()
        self._wait_until(lambda: "Default-state check failed" in panel.walkthrough_status.text())
        self.assertTrue(panel.walkthrough_status.text().startswith("Paused"))
        self.assertIn("MFGV", panel.walkthrough_status.text())
        self.assertEqual(w.tabs.currentWidget().widget(), panel)
        panel.walkthrough_controls_btn.click()
        self.assertEqual(w.tabs.currentIndex(), 0)
        w.engine.abort_current_subprocess()
        self._wait_until(lambda: "queue halted" in panel.walkthrough_status.text())
        self.assertIn("1 stopped", panel.walkthrough_status.text())
        remaining, = w.engine.queued_jobs()
        w.engine.remove_job(remaining.id)
        self._wait_until(lambda: panel.walkthrough_status.text().startswith("Finished"))
        self.assertIn("1 removed", panel.walkthrough_status.text())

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
