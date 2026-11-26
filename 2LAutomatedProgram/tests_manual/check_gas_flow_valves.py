"""Three-branch routing and Fill Testing regression (no physical hardware).

Run from 2LAutomatedProgram: python -m tests_manual.check_gas_flow_valves
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from core import fill_scheme_prefs, pulse_characterization_log, relay_map
from core.fill_control import build_controller
from core.fill_plant_sim import SimulatedFillPlant
from core.fill_test_runner import (FillTestConfig, FillTestError, FillTestResult,
                                   PulseCharacterizationConfig)
from core.gas_flow import GAS_FLOW_VALVES
from gui.fill_test_chart import FillTestChart
from gui.fill_test_panel import FillTestPanel
from gui.gas_flow_manual_control_panel import GasFlowManualControlPanel
from gui.sweep_builder_panel import SweepBuilderPanel
from gui import pnid_flow, pnid_scene
from hardware.registry import Hardware
from hardware.relay_link import SimulatedRelayBackend
from procedures.appendix import add_gas_reactants, check_solenoid_actuation, evacuate_manifold
from procedures.engine import ProcedureEngine
from procedures.fill_test_job import FillTestJobRunner
from procedures.jobs import RecipeParams, build_experiment_job
from procedures.pulse_characterization_job import PulseCharacterizationJobRunner


class RecordingBackend(SimulatedRelayBackend):
    def __init__(self):
        super().__init__()
        self.writes = []

    def set(self, relay, on):
        self.writes.append((relay, on))
        return super().set(relay, on)


class GasFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.backend = RecordingBackend()
        self.hw = Hardware(self.backend, apply_overrides=False)
        self.engine = ProcedureEngine(self.hw, {}, simulate=True, skip_waits=True)

    def assign_low_branch(self):
        self.hw.apply_map({"LFGV": 24}, {})  # fixture relay only

    def opened_branches(self):
        return {label for label in GAS_FLOW_VALVES
                if (self.hw[label].relay_num, True) in self.backend.writes}

    def make_fill(self, label, *, gain=10.0):
        cfg = FillTestConfig("V6", 1.0, period_sec=0.1, settle_periods=1,
                             timeout_sec=0.3, manifold_fill_wait_sec=0.0,
                             flow_valve=label)
        plant = SimulatedFillPlant(fill_gain_torr_per_sec=gain, lag_tau_sec=0.0,
                                  noise_std_torr=0.0)
        return FillTestJobRunner(cfg, build_controller("bang_bang"), plant=plant)

    def test_old_relay_overrides_follow_the_medium_valve(self):
        path = self.root / "relay_map.yaml"
        relay_map.save({"GCV": 24}, {}, path)
        hw = Hardware(self.backend, overrides_path=path)
        self.assertNotIn("GCV", hw)
        self.assertEqual(hw["MFGV"].relay_num, 24)
        relay_map.save({"GCV": 24, "MFGV": 17, "LFGV": 24}, {}, path)
        self.assertEqual(Hardware(self.backend, overrides_path=path)["MFGV"].relay_num, 17)
        for invalid in (17, 32):
            relay_map.save({"LFGV": invalid}, {}, path)
            with self.assertRaises(relay_map.RelayMapError):
                Hardware(self.backend, overrides_path=path)

    def test_unassigned_or_unisolated_branch_fails_before_gas_path_opens(self):
        with self.assertRaisesRegex(ValueError, "no assigned relay"):
            self.hw["LFGV"].open()
        with self.assertRaisesRegex(FillTestError, "no assigned relay"):
            self.make_fill("LFGV").prepare(self.hw, self.engine.ctx)
        self.assertFalse(self.backend.writes)
        self.assign_low_branch()
        self.hw["HFGV"].open()
        self.backend.writes.clear()
        with self.assertRaisesRegex(FillTestError, "Close.*HFGV"):
            self.make_fill("LFGV").prepare(self.hw, self.engine.ctx)
        self.assertFalse(self.backend.writes)

    def test_each_fill_drives_only_the_selected_branch(self):
        self.assign_low_branch()
        for label in GAS_FLOW_VALVES:
            with self.subTest(label=label):
                self.backend.writes.clear()
                job = self.make_fill(label)
                job.prepare(self.hw, self.engine.ctx)
                job.dose(self.hw, self.engine.ctx)
                job.finish(self.hw, self.engine.ctx)
                self.assertTrue(job.result.ok)
                self.assertEqual(self.opened_branches(), {label})
                self.assertFalse(self.backend.get(self.hw[label].relay_num))

    def test_pressure_ceiling_cleans_up_selected_branch(self):
        self.assign_low_branch()
        job = self.make_fill("LFGV", gain=6000.0)
        job.prepare(self.hw, self.engine.ctx)
        with self.assertRaisesRegex(FillTestError, "LFGV.*closed"):
            job.dose(self.hw, self.engine.ctx)
        self.assertEqual(job.result.stopped_reason, "ceiling_breach")
        self.assertEqual(self.opened_branches(), {"LFGV"})
        self.assertFalse(any(self.hw[v].is_elevated for v in ("LFGV", "V6", "GIV", "SPTV")))

    def test_pulse_sweep_route_and_csv(self):
        self.assign_low_branch()
        cfg = PulseCharacterizationConfig("V6", [0.1, 0.2], flow_valve="LFGV",
                                          manifold_fill_wait_sec=0.0)
        path = self.root / "pulses.csv"
        runner = PulseCharacterizationJobRunner(cfg, plant=SimulatedFillPlant(),
                                                skip_waits=True, csv_path=path)
        runner.prepare(self.hw, self.engine.ctx)
        runner.characterize(self.hw, self.engine.ctx)
        runner.finish(self.hw, self.engine.ctx)
        self.assertEqual(self.opened_branches(), {"LFGV"})
        self.assertFalse(self.hw["LFGV"].is_elevated)
        self.assertEqual([r["flow_valve"] for r in pulse_characterization_log.read_rows(path)],
                         ["LFGV", "LFGV"])

    def test_appendices_include_low_branch_once_assigned(self):
        self.assign_low_branch()
        ctx = self.engine.ctx
        # These tests invoke the appendices directly without an operator GUI.
        ctx.timings = {"evacuate_manifold": {"mvv_evac_sec": 0, "vrv_relief_duration_sec": 0}}
        ctx.prompt = lambda *args: None
        evacuate_manifold.run(self.hw, ctx)
        self.assertEqual(self.opened_branches(), set(GAS_FLOW_VALVES))
        self.assertNotIn((self.hw["GIV"].relay_num, True), self.backend.writes)
        self.backend.writes.clear()
        check_solenoid_actuation.run(self.hw, ctx)
        self.assertEqual(self.opened_branches(), set(GAS_FLOW_VALVES))
        self.assertFalse(any(self.hw[label].is_elevated for label in GAS_FLOW_VALVES))

    def test_sweep_selection_reaches_every_gas_step_and_is_frozen_when_queued(self):
        self.assign_low_branch()
        panel = SweepBuilderPanel(self.engine, self.hw)
        self.addCleanup(panel.close)
        self.assertEqual(panel.flow_combo.currentData(), "MFGV")
        self.assertEqual([panel.flow_combo.itemData(i) for i in range(panel.flow_combo.count())],
                         list(GAS_FLOW_VALVES))
        row = next(r for r in panel._fuel_rows if r.valve == "V2")
        row.combo.setCurrentText("METHANE")
        row.frac.setValue(1.0)
        panel.phi_steps.setValue(1)
        panel.p_steps.setValue(1)
        for label in GAS_FLOW_VALVES:
            with self.subTest(label=label):
                panel.flow_combo.setCurrentIndex(panel.flow_combo.findData(label))
                panel._preview()
                self.assertTrue(panel.queue_btn.isEnabled())
                self.assertEqual(panel.first_recipe().flow_valve, label)
                # This fixture has no ignition table; exercise branch queueing
                # independently of the ignition-data confirmation dialog.
                with patch.object(panel, "_nodata_count", return_value=0):
                    panel._queue()
                job = self.engine.queued_jobs()[-1]
                self.assertEqual(job.params["flow_valve"], label)
                gas_steps = [s for s in job.steps if s.ref == "G"]
                self.assertEqual(len(gas_steps), 3)  # fuel, O2, N2
                self.assertTrue(all(s.params["flow_valve"] == label for s in gas_steps))
                self.assertTrue(all(label in s.name for s in gas_steps))
        panel.flow_combo.setCurrentIndex(panel.flow_combo.findData("MFGV"))
        self.assertFalse(panel.queue_btn.isEnabled())
        self.assertIsNone(panel.first_recipe())
        self.assertEqual(self.engine.queued_jobs()[-1].params["flow_valve"], "LFGV")

    def test_sweep_rejects_unavailable_branch_and_refreshes_relay_map(self):
        panel = SweepBuilderPanel(self.engine, self.hw)
        self.addCleanup(panel.close)
        panel.flow_combo.setCurrentIndex(panel.flow_combo.findData("LFGV"))
        panel._preview()
        self.assertIn("no assigned relay", panel.status_label.text())
        self.assertFalse(panel.queue_btn.isEnabled())
        self.assertIsNone(panel.first_recipe())
        self.assign_low_branch()
        panel.refresh_valves()
        self.assertEqual(panel.flow_combo.currentData(), "LFGV")
        self.assertNotIn("unavailable", panel.flow_combo.currentText())
        self.assertFalse(panel.queue_btn.isEnabled())

    def test_recipe_without_explicit_branch_keeps_medium_default(self):
        recipe = RecipeParams(gas_targets=[{"gas_valve": "V6", "target_pressure_torr": 10.0}])
        job = build_experiment_job(recipe)
        self.assertEqual(job.params["flow_valve"], "MFGV")
        self.assertEqual(next(s for s in job.steps if s.ref == "G").params["flow_valve"], "MFGV")

    def test_automated_dosing_controls_selected_branch_only(self):
        self.assign_low_branch()
        ctx = self.engine.ctx
        ctx.simulate = False  # exercise the real dosing loop, on in-memory hardware
        ctx.timings = {"add_gas_reactants": {
            "steady_threshold_torr_per_min": 1, "log_interval_sec": 0,
            "manifold_fill_wait_sec": 0, "dose_tolerance_torr": 0.01,
            "dose_timeout_sec": 10}}
        for label in GAS_FLOW_VALVES:
            with self.subTest(label=label):
                self.backend.writes.clear()
                relay = self.hw[label].relay_num
                # Synthetic pressure rises once the selected branch is commanded open.
                with patch.object(self.hw["SPT"], "read", side_effect=lambda: (
                        1.0 if (relay, True) in self.backend.writes else 0.0)), \
                     patch("core.fill_scheme_prefs.load", return_value=fill_scheme_prefs.fallback()), \
                     patch("core.sensing.wait_until_steady", return_value=1.0), \
                     patch("core.sensing.measure_leak_rate", return_value=0.0), \
                     patch.object(evacuate_manifold, "run") as evacuate:
                    add_gas_reactants.run(self.hw, ctx, gas_valve="V6",
                                          target_pressure_torr=1.0, flow_valve=label)
                self.assertEqual(self.opened_branches(), {label})
                self.assertFalse(any(self.hw[v].is_elevated
                                     for v in (label, "V6", "GIV", "SPTV")))
                evacuate.assert_called_once_with(self.hw, ctx)

    def test_automated_dosing_rejects_unmapped_or_open_branch_before_actuation(self):
        for label in ("LFGV", "GIV"):
            with self.subTest(label=label), self.assertRaises(ValueError):
                add_gas_reactants.run(self.hw, self.engine.ctx, gas_valve="V6",
                                      target_pressure_torr=10, flow_valve=label)
            self.assertFalse(self.backend.writes)
        self.assign_low_branch()
        self.hw["HFGV"].open()
        self.backend.writes.clear()
        with self.assertRaisesRegex(ValueError, "Close.*HFGV"):
            add_gas_reactants.run(self.hw, self.engine.ctx, gas_valve="V6",
                                  target_pressure_torr=10, flow_valve="LFGV")
        self.assertFalse(self.backend.writes)

    def test_schematic_branches_are_parallel(self):
        self.assign_low_branch()
        network = pnid_flow.FlowNetwork(pnid_scene.load())
        branches = [d for d in network.devices if d.tag in GAS_FLOW_VALVES]
        self.assertEqual(len(branches), 3)
        self.assertEqual(len({tuple(d.ports.items()) for d in branches}), 1)
        self.hw["V6"].open()
        self.hw["GIV"].open()
        for label in GAS_FLOW_VALVES:
            with self.subTest(label=label):
                self.hw[label].open()
                state = network.solve(self.hw)
                self.assertTrue(state.chamber_is_sink)
                # Closed branches' pipes may still be pressurized; only the
                # selected valve itself connects the two sides.
                self.assertEqual(state.components.intersection(GAS_FLOW_VALVES), {label})
                self.hw[label].close()
        self.assertFalse(network.solve(self.hw).chamber_is_sink)

    def test_fill_testing_ui_captures_selection_and_displays_it_on_chart(self):
        panel = FillTestPanel(self.hw, self.engine, scheme_path=self.root / "scheme.yaml")
        manual = GasFlowManualControlPanel(self.hw, self.engine)
        chart = FillTestChart()
        for widget in (panel, manual, chart):
            self.addCleanup(widget.close)
        panel.run_started.connect(lambda target, tol, label: chart.start_run(
            target_torr=target, tolerance_torr=tol, flow_valve=label))
        for picker in (panel.flow_combo, manual.flow_combo):
            self.assertEqual(picker.currentData(), "MFGV")
            self.assertEqual([picker.itemData(i) for i in range(picker.count())],
                             list(GAS_FLOW_VALVES))
            picker.setCurrentIndex(picker.findData("LFGV"))
        self.assertFalse(panel.start_btn.isEnabled())
        self.assertFalse(manual.pulse_start_btn.isEnabled())
        self.assign_low_branch()
        panel.refresh_flow_valves()
        manual.refresh_flow_valves()
        self.assertTrue(panel.start_btn.isEnabled())
        self.assertTrue(manual.pulse_start_btn.isEnabled())
        self.assertFalse(panel.save_active_btn.isEnabled())
        panel._start()
        self.assertEqual(self.engine.queued_jobs()[0].params["flow_valve"], "LFGV")
        panel.flow_combo.setCurrentIndex(panel.flow_combo.findData("HFGV"))
        self.assertEqual(chart.ax_duty.get_ylabel(), "LFGV duty")
        with patch("core.run_artifacts.save_fill_test_run", return_value={}) as save:
            panel._save_artifacts(FillTestResult(stopped_reason="settled"))
            self.assertEqual(save.call_args.args[0]["flow_valve"], "LFGV")
        self.assertFalse(panel.start_btn.isEnabled())
        self.engine.clear_queue()
        panel.on_engine_queue_changed()
        self.assertTrue(panel.start_btn.isEnabled())


if __name__ == "__main__":
    unittest.main()
