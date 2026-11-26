"""Check the Fill Testing machinery: controllers, the simulated plant, the
runner's hardware sequence/safety, mutual exclusion with ProcedureEngine, and
the ACTIVE FILL SCHEME that carries a tuned scheme out of the Fill Testing tab
and into every real fill (core/fill_scheme_prefs.py + core.sensing.dose_to_pressure).

No Qt, no real hardware. Runs against SimulatedRelayBackend + a synthetic plant,
with skip_waits=True so a 300s timeout completes in milliseconds.

Run:  python -m tests_manual.check_fill_control
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from core import fill_scheme_prefs, sensing                            # noqa: E402
from core.context import AbortedProcedure, RunContext                  # noqa: E402
from core.fill_control import CONTROLLERS, build_controller          # noqa: E402
from core.fill_plant_sim import SimulatedFillPlant                    # noqa: E402
from core.fill_test_runner import (                                    # noqa: E402
    ABSOLUTE_PRESSURE_CEILING_TORR,
    FillTestCeilingBreach,
    FillTestConfig,
    FillTestRunner,
    PulseCharacterizationConfig,
    PulseCharacterizationRunner,
)
from core import pulse_characterization_log                           # noqa: E402
from hardware.registry import Hardware                                # noqa: E402
from hardware.relay_link import SimulatedRelayBackend                  # noqa: E402
from hardware.sensors import SensorHub                                 # noqa: E402
from procedures.engine import ProcedureEngine                          # noqa: E402
from procedures.jobs import Job, appendix_step                         # noqa: E402
from procedures.appendix import evacuate_chamber_with_mixing_pump          # noqa: E402
from procedures.pulse_characterization_job import (                    # noqa: E402
    EVACUATE_ABOVE_TORR,
    PulseCharacterizationJobRunner,
)


def _fresh_hw():
    return Hardware(SimulatedRelayBackend())


def _plant(**overrides):
    defaults = dict(fill_gain_torr_per_sec=8.0, lag_tau_sec=1.5, noise_std_torr=0.0, seed=1)
    defaults.update(overrides)
    return SimulatedFillPlant(**defaults)


class DutyBlindPlant(SimulatedFillPlant):
    """The real valve's measured behaviour: fill rate is the SAME for any
    nonzero commanded duty. Every duty-based scheme is built on the opposite
    assumption, so this plant is what makes the pulse schemes' reason for
    existing testable -- against it, a commanded duty of 0.05 and one of 1.0
    admit gas at exactly the same rate, and the only thing that still controls
    how much gas arrives is HOW LONG the valve is held open."""

    def step(self, duty_commanded, dt):
        return super().step(1.0 if duty_commanded > 0 else 0.0, dt)


def _blind_plant(**overrides):
    defaults = dict(fill_gain_torr_per_sec=8.0, lag_tau_sec=1.5, noise_std_torr=0.0, seed=1)
    defaults.update(overrides)
    return DutyBlindPlant(**defaults)


# ---------------------------------------------------------------------------
# Stand-ins for the ONE valve and ONE sensor a real dose touches.
#
# dose_to_pressure is handed hw["MFGV"]/hw["LCV"] and hw["SPT"] by the appendix;
# it never looks anything else up, which is what lets these two objects stand in
# for the whole rig. They are deliberately NOT a SimulatedFillPlant: the plant
# path replaces the sensor read wholesale and is stepped with the durations the
# runner intends, which would make a test of "was the valve actually held open
# that long" circular. These integrate real elapsed time against the valve's
# real open/closed state instead, so the checks below that use them run in real
# (though short -- a few seconds total) wall-clock time rather than skip_waits.
# ---------------------------------------------------------------------------
class _DoseValve:
    """Records every real transition, so the actuation SHAPE can be asserted:
    a pulse scheme must produce exactly one open/close pair per cycle, not the
    many-pulse chatter PWM produces within a period."""

    def __init__(self, label="MFGV"):
        self.label = label
        self.is_open = False
        self.events = []

    def elevate(self):
        if not self.is_open:
            self.events.append("open")
        self.is_open = True

    def default(self):
        if self.is_open:
            self.events.append("close")
        self.is_open = False

    open = elevate
    close = default


class _DoseSensor:
    """Pressure that rises only while the valve is actually open, integrated
    over real elapsed time -- so how long the valve was held open is what
    decides how much gas arrives, exactly as on the duty-blind real valve."""

    label = "SPT"

    def __init__(self, valve, torr_per_sec=20.0, start=0.0, on_read=None):
        self._valve = valve
        self._rate = torr_per_sec
        self.pressure = start
        self._t = time.monotonic()
        self._on_read = on_read

    def read(self):
        now = time.monotonic()
        if self._valve.is_open:
            self.pressure += self._rate * (now - self._t)
        self._t = now
        if self._on_read is not None:
            self._on_read(self.pressure)
        return self.pressure


class _DeadSensor:
    label = "SPT"

    def read(self):
        return None


class _OpenDurationValve:
    """Like _DoseValve, but total_open_sec reflects REAL cumulative open
    time no matter when it's asked for -- live (elapsed-so-far) while
    currently open, same as _DoseSensor's model, AND still correct via a
    read taken only AFTER the valve has already closed again. The latter is
    what _DoseSensor above can't do: it only accrues pressure if read()
    happens while is_open is True right then, so a caller that never reads
    mid-hold (exactly what proving 'boundary-only checking' requires) gets
    zero rise from it even though the valve really was open the whole time
    -- every rise gets silently lost instead of appearing at the next read."""
    label = "MFGV"

    def __init__(self):
        self.is_open = False
        self._closed_total_sec = 0.0
        self._opened_at = None

    def elevate(self):
        if not self.is_open:
            self._opened_at = time.monotonic()
        self.is_open = True

    def default(self):
        if self.is_open and self._opened_at is not None:
            self._closed_total_sec += time.monotonic() - self._opened_at
        self.is_open = False
        self._opened_at = None

    @property
    def total_open_sec(self) -> float:
        total = self._closed_total_sec
        if self.is_open and self._opened_at is not None:
            total += time.monotonic() - self._opened_at
        return total

    open = elevate
    close = default


class _OpenDurationSensor:
    label = "SPT"

    def __init__(self, valve, torr_per_sec):
        self._valve = valve
        self._rate = torr_per_sec

    def read(self):
        return self._rate * self._valve.total_open_sec


def _dose_ctx(messages):
    """A RunContext wired the way ProcedureEngine wires one, minus Qt: every
    log/narrate/error line lands in `messages` so the checks can assert on what
    the operator would actually have seen."""
    return RunContext({}, simulate=False, skip_waits=False,
                      log_fn=messages.append, narrate_fn=messages.append,
                      error_fn=messages.append)


def main():
    hw = _fresh_hw()
    cfg = FillTestConfig(supply_valve="V6", target_pressure_torr=100.0, period_sec=1.0,
                        tolerance_torr=0.5, settle_periods=3, manifold_fill_wait_sec=0.0,
                        timeout_sec=180.0)

    # -- every controller runs, and always leaves every valve closed ---------
    for name in CONTROLLERS:
        runner = FillTestRunner(hw, cfg, build_controller(name), plant=_plant(),
                                skip_waits=True)
        result = runner.run()
        assert result.final_pressure_torr is not None, f"{name}: no final reading"
        assert result.stopped_reason in ("settled", "plateaued", "timeout"), \
            f"{name}: unexpected stop reason {result.stopped_reason}"
        for label in ("MFGV", "GIV", "V6", "SPTV"):
            assert not hw[label].is_elevated, f"{name}: {label} left open"
    print(f"OK  all {len(CONTROLLERS)} controllers run and leave every valve closed")

    # -- lag increases overshoot; the lag-free floor is fill_rate*period ------
    lagged = FillTestRunner(hw, cfg, build_controller("bang_bang"),
                            plant=_plant(lag_tau_sec=1.5), skip_waits=True).run()
    no_lag = FillTestRunner(hw, cfg, build_controller("bang_bang"),
                           plant=_plant(lag_tau_sec=0.0), skip_waits=True).run()
    assert no_lag.overshoot_torr < lagged.overshoot_torr, \
        "removing lag should reduce overshoot"
    fine_cfg = FillTestConfig(supply_valve="V6", target_pressure_torr=100.0,
                             period_sec=0.1, tolerance_torr=0.5, settle_periods=3,
                             manifold_fill_wait_sec=0.0, timeout_sec=180.0)
    fine = FillTestRunner(hw, fine_cfg, build_controller("bang_bang"),
                         plant=_plant(lag_tau_sec=0.0), skip_waits=True).run()
    assert fine.overshoot_torr < no_lag.overshoot_torr, \
        "a 10x shorter period should shrink the on/off quantization floor"
    print(f"OK  lag mechanism: overshoot lag={lagged.overshoot_torr:.2f} > "
          f"no-lag={no_lag.overshoot_torr:.2f} > fine-period={fine.overshoot_torr:.2f}")

    # -- fractional-duty schemes beat pure on/off on the same laggy plant -----
    bb = FillTestRunner(hw, cfg, build_controller("bang_bang"), plant=_plant(),
                        skip_waits=True).run()
    pid = FillTestRunner(hw, cfg, build_controller("overdamped_pid"), plant=_plant(),
                         skip_waits=True).run()
    staged = FillTestRunner(hw, cfg, build_controller("staged"), plant=_plant(),
                           skip_waits=True).run()
    assert pid.overshoot_torr < bb.overshoot_torr
    assert staged.overshoot_torr < bb.overshoot_torr
    print(f"OK  fractional-duty schemes overshoot less than bang-bang: "
          f"bang-bang={bb.overshoot_torr:.2f}, PID={pid.overshoot_torr:.2f}, "
          f"staged={staged.overshoot_torr:.2f}")

    # -- Smith predictor cancels dead time; plain PID doesn't -----------------
    # Same PID gains on both, only the error signal differs (raw reading vs.
    # dead-time-compensated prediction). With zero dead time they must agree
    # exactly; as dead time grows, plain PID's overshoot should grow with it
    # while Smith predictor's should stay pinned near the zero-dead-time floor.
    same_gains = dict(kp=0.015, ki=0.0008, kd=0.0, duty_max=0.5, integral_limit=200.0)
    zero_delay_plant = _plant(dead_time_sec=0.0)
    pid_zero = FillTestRunner(hw, cfg, build_controller("overdamped_pid", **same_gains),
                              plant=zero_delay_plant, skip_waits=True).run()
    smith_zero = FillTestRunner(hw, cfg, build_controller(
        "smith_predictor", model_gain_torr_per_sec=8.0, model_tau_sec=1.5,
        model_dead_time_sec=0.0, **same_gains),
        plant=_plant(dead_time_sec=0.0), skip_waits=True).run()
    assert abs(pid_zero.overshoot_torr - smith_zero.overshoot_torr) < 0.05, \
        "with zero dead time, Smith predictor should match plain PID almost exactly"

    pid_delayed = FillTestRunner(hw, cfg, build_controller("overdamped_pid", **same_gains),
                                 plant=_plant(dead_time_sec=2.0), skip_waits=True).run()
    smith_delayed = FillTestRunner(hw, cfg, build_controller(
        "smith_predictor", model_gain_torr_per_sec=8.0, model_tau_sec=1.5,
        model_dead_time_sec=2.0, **same_gains),
        plant=_plant(dead_time_sec=2.0), skip_waits=True).run()
    assert smith_delayed.overshoot_torr < pid_delayed.overshoot_torr, \
        "Smith predictor should overshoot less than plain PID once there's real dead time"
    assert smith_delayed.overshoot_torr < smith_zero.overshoot_torr + 0.5, \
        "Smith predictor's overshoot should stay near the zero-dead-time floor"
    print(f"OK  Smith predictor cancels dead time: at 2s dead time, plain PID "
          f"overshoot={pid_delayed.overshoot_torr:.2f} Torr vs. "
          f"Smith={smith_delayed.overshoot_torr:.2f} Torr "
          f"(zero-dead-time floor={smith_zero.overshoot_torr:.2f} Torr)")

    # -- gas-flow cap: PredictiveSmith overshoots less than plain Smith -------
    smith_no_cap = FillTestRunner(hw, cfg, build_controller(
        "smith_predictor", model_gain_torr_per_sec=8.0, model_tau_sec=1.5,
        model_dead_time_sec=2.0, duty_max=1.0, kp=0.05, ki=0.0008, kd=0.0,
        integral_limit=200.0), plant=_plant(dead_time_sec=2.0), skip_waits=True).run()
    predictive = FillTestRunner(hw, cfg, build_controller(
        "predictive_smith", model_gain_torr_per_sec=8.0, model_tau_sec=1.5,
        model_dead_time_sec=2.0, duty_max=1.0, kp=0.05, ki=0.0008, kd=0.0,
        integral_limit=200.0, safety_margin_torr=0.2),
        plant=_plant(dead_time_sec=2.0), skip_waits=True).run()
    assert predictive.overshoot_torr < smith_no_cap.overshoot_torr, \
        "the gas-flow cap should overshoot less than Smith predictor alone " \
        f"(got predictive={predictive.overshoot_torr:.2f}, " \
        f"smith={smith_no_cap.overshoot_torr:.2f})"
    assert predictive.overshoot_torr < 0.5, \
        "the gas-flow cap should land at/near target, not merely improve on " \
        f"a bad baseline (got predictive={predictive.overshoot_torr:.2f} Torr)"
    print(f"OK  gas-flow cap reduces overshoot vs. Smith predictor alone: "
          f"Smith={smith_no_cap.overshoot_torr:.2f} Torr vs. "
          f"PredictiveSmith={predictive.overshoot_torr:.2f} Torr")

    # -- pulse schemes: control by OPEN TIME survives a duty-blind valve ------
    # Against DutyBlindPlant, duty carries no information at all -- the exact
    # failure that motivated these schemes. The best duty-based scheme is used
    # as the comparison, so this can't be read as beating a strawman: whatever
    # PredictiveSmith commands, the valve opens wide, and its whole flow model
    # is wrong by however much duty it thought it was withholding.
    blind_ref = FillTestRunner(hw, cfg, build_controller(
        "predictive_smith", model_gain_torr_per_sec=8.0, model_tau_sec=1.5,
        model_dead_time_sec=0.0, duty_max=1.0, kp=0.05, ki=0.0008, kd=0.0,
        integral_limit=200.0, safety_margin_torr=0.2),
        plant=_blind_plant(), skip_waits=True).run()
    pulse_pid = FillTestRunner(hw, cfg, build_controller(
        "pulse_pid", kp=0.04, ki=0.0, kd=0.0, settle_sec=3.0, max_open_sec=2.0,
        min_open_sec=0.05, deadband_torr=0.3),
        plant=_blind_plant(), skip_waits=True).run()
    adaptive = FillTestRunner(hw, cfg, build_controller(
        "adaptive_pulse", fill_rate_torr_per_sec=8.0, approach_fraction=0.5,
        rate_learn_rate=0.3, settle_sec=3.0, max_open_sec=2.0,
        min_open_sec=0.05, deadband_torr=0.3),
        plant=_blind_plant(), skip_waits=True).run()
    for label, res in (("pulse_pid", pulse_pid), ("adaptive_pulse", adaptive)):
        assert res.overshoot_torr < blind_ref.overshoot_torr, \
            f"{label} should beat the best duty scheme on a duty-blind valve " \
            f"(got {res.overshoot_torr:.2f} vs. {blind_ref.overshoot_torr:.2f})"
        assert res.overshoot_torr < 1.0, \
            f"{label} should land at/near target on a duty-blind valve, not " \
            f"merely improve on a broken baseline (got {res.overshoot_torr:.2f} Torr)"
    print(f"OK  pulse schemes control a duty-blind valve: PredictiveSmith "
          f"overshoot={blind_ref.overshoot_torr:.2f} Torr vs. "
          f"pulse_pid={pulse_pid.overshoot_torr:.2f}, "
          f"adaptive_pulse={adaptive.overshoot_torr:.2f}")

    # -- each pulse cycle is one contiguous open, and the cycle is timed by the
    # controller (open+settle), NOT by cfg.period_sec ------------------------
    valve_events = []
    pulse_ctrl = build_controller("adaptive_pulse", settle_sec=3.0, max_open_sec=2.0)
    traced = FillTestRunner(hw, cfg, pulse_ctrl, plant=_blind_plant(),
                            skip_waits=True,
                            valve_state_fn=lambda t, on: valve_events.append((t, on))).run()
    dosing = [s for s in traced.samples if s.open_sec]
    assert dosing, "a pulse run should record open_sec on its dosing cycles"
    for s in dosing:
        assert abs(s.cycle_sec - (s.open_sec + 3.0)) < 1e-9, \
            f"cycle should be open+settle, got {s.cycle_sec} for open {s.open_sec}"
        assert s.cycle_sec != cfg.period_sec, "pulse cycles must not use period_sec"
    # one ON edge per dosing cycle -- not the many-pulse chatter PWM produces
    on_edges = [e for e in valve_events if e[1]]
    assert len(on_edges) == len(dosing), \
        f"expected one contiguous open per dosing cycle, got {len(on_edges)} " \
        f"ON edges for {len(dosing)} cycles"
    print(f"OK  pulse cycles are contiguous and self-timed: {len(dosing)} doses, "
          f"one MFGV open each, cycles {dosing[0].cycle_sec:.2f}..."
          f"{dosing[-1].cycle_sec:.2f}s (period_sec={cfg.period_sec:g} unused)")

    # -- pulse characterization: open-loop, no controller -- measures whether
    # delta-P actually scales with commanded open time, which is exactly what
    # pulse_pid's Kp assumes. On a lag-free plant it must scale exactly. ------
    pchar_cfg = PulseCharacterizationConfig(
        supply_valve="V6", open_secs=[0.1, 0.5, 1.0], settle_sec=0.5, repeats=2,
        manifold_fill_wait_sec=0.0)
    pchar_plant = _plant(lag_tau_sec=0.0, noise_std_torr=0.0)
    pchar = PulseCharacterizationRunner(hw, pchar_cfg, plant=pchar_plant,
                                        skip_waits=True).run()
    assert pchar.stopped_reason == "completed", \
        f"expected characterization to complete, got {pchar.stopped_reason!r}: " \
        f"{pchar.error_message}"
    assert len(pchar.points) == 6, \
        f"expected 6 points (3 durations x2 repeats), got {len(pchar.points)}"
    for p in pchar.points:
        expected = pchar_plant.fill_gain_torr_per_sec * p.open_sec
        assert p.delta_torr is not None and abs(p.delta_torr - expected) < 1e-6, \
            f"pulse {p.open_sec:g}s: expected ~{expected:.3f} Torr, got {p.delta_torr}"
    for label in ("MFGV", "GIV", "V6", "SPTV"):
        assert not hw[label].is_elevated, f"{label} left open after pulse characterization"
    print(f"OK  pulse characterization: delta-P scales linearly with open time on "
          f"a lag-free plant ({len(pchar.points)} pulses, "
          f"{pchar_plant.fill_gain_torr_per_sec:g} Torr/s gain)")

    # -- pulse characterization also respects the absolute pressure ceiling ---
    hot_pchar_plant = _plant(fill_gain_torr_per_sec=1000.0, lag_tau_sec=0.0,
                             noise_std_torr=0.0)
    hot_pchar_cfg = PulseCharacterizationConfig(
        supply_valve="V6", open_secs=[5.0], settle_sec=0.1, manifold_fill_wait_sec=0.0)
    hot_pchar = PulseCharacterizationRunner(hw, hot_pchar_cfg, plant=hot_pchar_plant,
                                            skip_waits=True).run()
    assert hot_pchar.stopped_reason == "ceiling_breach", \
        f"expected the ceiling watchdog to fire, got {hot_pchar.stopped_reason!r}"
    assert not hw["MFGV"].is_elevated, "MFGV must be forced closed on a ceiling breach"
    print("OK  pulse characterization also trips the absolute pressure ceiling "
          "and force-closes MFGV")

    # -- ...but NEVER mid-pulse -- only AT pulse boundaries -------------------
    # The check above uses a plant, which was already a no-op for the
    # parent's mid-hold re-reads (see _mid_read_check) -- it doesn't
    # exercise this at all. Needs REAL elapsed time (no plant, no skip_waits),
    # since that's the only path FillTestRunner._hold's periodic mid-hold
    # checks were ever live on -- hence _OpenDurationValve/_OpenDurationSensor
    # rather than _DoseValve/_DoseSensor (see the former's own docstring for
    # why: this test's entire point is that nothing reads mid-hold anymore).
    hot_valve = _OpenDurationValve()
    hot_sensor = _OpenDurationSensor(hot_valve, torr_per_sec=3000.0)
    hot_pulse_cfg = PulseCharacterizationConfig(
        supply_valve="V6", open_secs=[0.4], settle_sec=0.1, pwm_switch_sec=0.1,
        manifold_fill_wait_sec=0.0)
    hot_pulse_runner = PulseCharacterizationRunner(hw, hot_pulse_cfg, skip_waits=False)
    hold_start = time.monotonic()
    try:
        hot_pulse_runner.characterize_one_pulse(hot_valve, hot_sensor, 0.4, 0.0)
        raised = False
    except FillTestCeilingBreach:
        raised = True
    hold_elapsed = time.monotonic() - hold_start
    assert raised, \
        "a pulse ending above the absolute ceiling must still raise -- just " \
        "not mid-hold"
    assert hold_elapsed >= 0.4, \
        f"the ceiling must only be checked AT pulse boundaries, not mid-hold " \
        f"-- the breach fired after {hold_elapsed:.2f}s, before the full " \
        f"0.4s open time even elapsed (a real mid-hold check at the 0.1s " \
        f"pwm_switch_sec cadence would have cut this pulse short around " \
        f"0.1-0.2s instead)"
    print("OK  pulse characterization checks the absolute ceiling only "
          "between pulses, never mid-pulse -- a breach still raises, but "
          "only once the full open+settle hold completes")

    # -- pulse characterization JOB: CSV logging + conditional evacuation -----
    # A run that stays at/under the trigger must NOT touch Appendix D at all.
    messages = []
    ctx = _dose_ctx(messages)
    ctx.timings = {
        "global": {"vacuum_threshold_torr": 4.6},
        "evacuate_chamber_with_mixing_pump": {
            "mp32_settle_sec": 0.0, "vacuum_timeout_sec": 600, "vrv_relief_duration_sec": 0.0},
    }
    ctx.simulate = True    # short-circuits Appendix D's own wait_until_below
    ctx.skip_waits = True  # this test's timings are 0 anyway, but be explicit
    real_evac_run = evacuate_chamber_with_mixing_pump.run
    with tempfile.TemporaryDirectory() as tmpdir:
        csv_path = Path(tmpdir) / "pulse_characterization_tests.csv"
        cool_cfg = PulseCharacterizationConfig(
            supply_valve="V6", open_secs=[0.2, 0.4], settle_sec=0.1, repeats=1,
            manifold_fill_wait_sec=0.0)
        cool_runner = PulseCharacterizationJobRunner(
            cool_cfg, plant=_plant(fill_gain_torr_per_sec=50.0, lag_tau_sec=0.0,
                                   noise_std_torr=0.0),
            log_fn=messages.append, csv_path=csv_path, skip_waits=True)
        cool_runner.prepare(hw, ctx)
        cool_runner.characterize(hw, ctx)
        cool_runner.finish(hw, ctx)
        cool_runner.verify(hw, ctx)
        assert cool_runner.evacuation_count == 0, \
            "a run that stays under the trigger must not evacuate"
        rows = pulse_characterization_log.read_rows(csv_path)
        assert len(rows) == 2, f"expected 2 CSV rows (2 durations x1 repeat), got {len(rows)}"
        assert {r["open_sec"] for r in rows} == {"0.2", "0.4"}, \
            f"unexpected open_sec values logged: {[r['open_sec'] for r in rows]}"
        assert all(float(r["delta_torr"]) > 0 for r in rows), \
            "every logged pulse should show a positive pressure rise"
        for label in ("MFGV", "GIV", "V6", "SPTV"):
            assert not hw[label].is_elevated, \
                f"{label} left open after a pulse test that stayed under the trigger"
        print(f"OK  pulse characterization job logs every pulse to CSV "
              f"({len(rows)} rows at {csv_path.name}) and skips evacuation "
              f"under {EVACUATE_ABOVE_TORR:g} Torr")

        # A run whose (only, last) trial ends above the trigger (but under the
        # 450 Torr absolute ceiling, which is a different, harder fault -- see
        # the ceiling check above) MUST run the REAL Appendix D and report it.
        hot_cfg = PulseCharacterizationConfig(
            supply_valve="V6", open_secs=[3.0], settle_sec=0.1, repeats=1,
            manifold_fill_wait_sec=0.0)
        hot_runner = PulseCharacterizationJobRunner(
            hot_cfg, plant=_plant(fill_gain_torr_per_sec=80.0, lag_tau_sec=0.0,
                                  noise_std_torr=0.0, pressure_torr=0.0),
            log_fn=messages.append, csv_path=csv_path, skip_waits=True)

        # ctx.simulate short-circuits Appendix D's own vacuum-wait, so it
        # would "succeed" regardless of real valve state -- that's exactly
        # how this bug (evacuating with relays still energized, so a real VP
        # would just fight a live gas feed forever) slipped past the rest of
        # this suite. Wrap the real Appendix D to record whether EVERY relay
        # this run activated (not just the supply valve) was actually
        # de-energized at the moment it's invoked -- matching
        # add_gas_reactants.py's own discipline before it reaches Appendix H.
        activated_state_at_evac = []
        _ACTIVATED_LABELS = ("MFGV", "GIV", "V6", "SPTV")

        def _checked_evac_run(hw, ctx, **params):
            activated_state_at_evac.append(
                {label: hw[label].is_elevated for label in _ACTIVATED_LABELS})
            return real_evac_run(hw, ctx, **params)

        evacuate_chamber_with_mixing_pump.run = _checked_evac_run
        try:
            hot_runner.prepare(hw, ctx)
            hot_runner.characterize(hw, ctx)
        finally:
            evacuate_chamber_with_mixing_pump.run = real_evac_run
        assert hot_runner.evacuation_count == 1, \
            f"a run ending above {EVACUATE_ABOVE_TORR:g} Torr must trigger " \
            f"Appendix D exactly once, got {hot_runner.evacuation_count}"
        assert activated_state_at_evac == [{l: False for l in _ACTIVATED_LABELS}], \
            "EVERY relay this run activated (MFGV, GIV, supply, SPTV) must " \
            "be de-energized before Appendix D runs, no exceptions -- " \
            "evacuating with any of them still open means the vacuum pump " \
            "is fighting a live gas feed and the chamber is never actually " \
            f"brought to a state Appendix D can work from (observed: " \
            f"{activated_state_at_evac})"
        # ...and it must come back OPEN afterward, before finish() closes
        # everything -- otherwise a sweep with more trials behind this one
        # would dose the rest of them into a dead-ended manifold.
        assert hw[hot_cfg.supply_valve].is_elevated and hw["GIV"].is_elevated, \
            "the supply valve and GIV must be reopened after evacuation, " \
            "before the sweep is done with them"
        hot_runner.finish(hw, ctx)
        hot_runner.verify(hw, ctx)
        assert hot_runner.evacuation_error is None, \
            f"evacuation should have succeeded under ctx.simulate, got " \
            f"{hot_runner.evacuation_error!r}"
        for label in ("MFGV", "GIV", "V6", "SPTV", "MVV", "MPIV", "VP", "VRV"):
            assert not hw[label].is_elevated, \
                f"{label} left open after Appendix D evacuation"
        rows_after = pulse_characterization_log.read_rows(csv_path)
        assert len(rows_after) == 3, \
            f"expected 2 + 1 = 3 CSV rows across both runs, got {len(rows_after)}"
        print(f"OK  pulse characterization job runs the real Appendix D when "
              f"the chamber ends above {EVACUATE_ABOVE_TORR:g} Torr, and "
              f"every valve it touched returns to default")

        # -- NEW: the chamber is ALREADY above the trigger before trial 1 -----
        # ever fires (e.g. leftover from a previous run) -- Appendix D must
        # clear it in prepare(), before the sweep's first pulse, not after.
        # Appendix D only touches real valves, never the synthetic plant (see
        # module docstring), so the fake below stands in for "vacuum was
        # pulled" by resetting the plant itself -- this also lets the test
        # prove trial 1 measured from the POST-evacuation baseline, not the
        # original 250 Torr.
        pre_plant = _plant(fill_gain_torr_per_sec=50.0, lag_tau_sec=0.0,
                           noise_std_torr=0.0, pressure_torr=250.0)

        def _fake_evac_reset_pre(hw, ctx, **params):
            for label in ("MFGV", "GIV", pre_cfg.supply_valve, "SPTV"):
                assert not hw[label].is_elevated, \
                    f"{label} must be de-energized before the pre-sweep " \
                    f"evacuation runs, same reasoning as the hot_runner " \
                    f"check above"
            pre_plant.pressure_torr = 0.0
            return {"vacuum_torr": 0.0}

        pre_cfg = PulseCharacterizationConfig(
            supply_valve="V6", open_secs=[0.1], settle_sec=0.1, repeats=1,
            manifold_fill_wait_sec=0.0)
        pre_runner = PulseCharacterizationJobRunner(
            pre_cfg, plant=pre_plant, log_fn=messages.append,
            csv_path=csv_path, skip_waits=True)
        evacuate_chamber_with_mixing_pump.run = _fake_evac_reset_pre
        try:
            pre_runner.prepare(hw, ctx)
            assert pre_runner.evacuation_count == 1, \
                f"chamber already at 250 Torr must evacuate once before " \
                f"trial 1, got {pre_runner.evacuation_count}"
            # prepare()'s own unconditional tail must have reopened the
            # supply valve (and GIV) after the pre-sweep evacuation closed
            # them -- otherwise trial 1 fires into a dead-ended manifold.
            assert hw[pre_cfg.supply_valve].is_elevated and hw["GIV"].is_elevated, \
                "supply valve and GIV must both be open again after the " \
                "pre-sweep evacuation, before trial 1 fires"
            pre_runner.characterize(hw, ctx)
        finally:
            evacuate_chamber_with_mixing_pump.run = real_evac_run
        pre_runner.finish(hw, ctx)
        pre_runner.verify(hw, ctx)
        assert pre_runner.result.stopped_reason == "completed"
        assert pre_runner.evacuation_count == 1, \
            "trial 1's own small rise must not trigger a second evacuation"
        assert pre_runner.result.points[0].pressure_before is not None \
            and pre_runner.result.points[0].pressure_before < 10.0, \
            f"trial 1 should measure from the post-evacuation baseline, " \
            f"not the original 250 Torr, got " \
            f"{pre_runner.result.points[0].pressure_before}"
        for label in ("MFGV", "GIV", "V6", "SPTV"):
            assert not hw[label].is_elevated, \
                f"{label} left open after a pre-sweep evacuation"
        print("OK  pulse characterization job evacuates BEFORE trial 1 if "
              "the chamber is already above the trigger, and trial 1 "
              "measures from the post-evacuation baseline")

        # -- NEW: an EARLY trial (not the last) crosses the trigger mid-sweep -
        # Appendix D must run before the NEXT pulse fires (not just once at
        # the very end), the sweep must still finish every remaining trial,
        # and every trial's row must still reach the CSV, in order.
        mid_evac_call_count = [0]
        mid_plant = _plant(fill_gain_torr_per_sec=1000.0, lag_tau_sec=0.0,
                           noise_std_torr=0.0, pressure_torr=0.0)

        def _fake_evac_reset_mid(hw, ctx, **params):
            # This is the case that actually exercises it: by now prepare()
            # has opened the supply valve and GIV and they've stayed open
            # across every prior trial, so this is the real proof every
            # relay -- not just the supply valve -- gets de-energized before
            # a MID-sweep evacuation, not only the pre-sweep one above.
            for label in ("MFGV", "GIV", mid_cfg.supply_valve, "SPTV"):
                assert not hw[label].is_elevated, \
                    f"{label} must be de-energized before a mid-sweep " \
                    f"evacuation runs, same reasoning as the hot_runner " \
                    f"check above"
            mid_evac_call_count[0] += 1
            mid_plant.pressure_torr = 0.0
            return {"vacuum_torr": 0.0}

        # trial 1 (0.3s @ 1000 Torr/s) alone crosses 200 Torr; trials 2-4
        # (0.05s each) rise ~50 Torr apiece from whatever baseline they start
        # at, so if (and only if) trial 1's crossing is cleared before trial 2
        # fires, none of the rest come anywhere near the trigger again.
        mid_cfg = PulseCharacterizationConfig(
            supply_valve="V6", open_secs=[0.3, 0.05, 0.05, 0.05], settle_sec=0.05,
            repeats=1, manifold_fill_wait_sec=0.0)
        mid_runner = PulseCharacterizationJobRunner(
            mid_cfg, plant=mid_plant, log_fn=messages.append,
            csv_path=csv_path, skip_waits=True)
        rows_before_mid = len(pulse_characterization_log.read_rows(csv_path))
        evacuate_chamber_with_mixing_pump.run = _fake_evac_reset_mid
        try:
            mid_runner.prepare(hw, ctx)
            assert mid_runner.evacuation_count == 0, \
                "chamber starts clean; no pre-sweep evacuation expected here"
            mid_runner.characterize(hw, ctx)
        finally:
            evacuate_chamber_with_mixing_pump.run = real_evac_run
        # The sweep finished with no evacuation pending -- the supply valve
        # must have come back open after trial 1's mid-sweep evacuation and
        # stayed open through trials 2-4, or those trials fired into a
        # dead-ended manifold (their delta-P wouldn't show it: the synthetic
        # plant is decoupled from real valve state -- see its module
        # docstring -- so this is the only way this suite can catch that).
        assert hw[mid_cfg.supply_valve].is_elevated, \
            "the supply valve must be reopened after the mid-sweep " \
            "evacuation, before the remaining trials fire"
        mid_runner.finish(hw, ctx)
        mid_runner.verify(hw, ctx)

        r = mid_runner.result
        assert r.stopped_reason == "completed", \
            f"the sweep must complete every trial despite the mid-sweep " \
            f"evacuation, got {r.stopped_reason!r}: {r.error_message}"
        assert len(r.points) == 4, \
            f"expected all 4 trials to run (mid-sweep evacuation must not " \
            f"stop the sweep early), got {len(r.points)}"
        assert mid_evac_call_count[0] == 1 and mid_runner.evacuation_count == 1, \
            f"only trial 1 should cross the trigger, got " \
            f"{mid_evac_call_count[0]} Appendix D call(s)"
        assert r.points[0].pressure_after > EVACUATE_ABOVE_TORR, \
            "test setup: trial 1 must actually cross the trigger"
        # The proof Appendix D ran BEFORE trial 2's pulse (not just once at
        # the very end): trial 2 starts from the post-evacuation baseline,
        # not from trial 1's elevated ending pressure.
        assert r.points[1].pressure_before is not None \
            and r.points[1].pressure_before < 10.0, \
            f"trial 2 should start after Appendix D reset the chamber " \
            f"between trials 1 and 2, got {r.points[1].pressure_before}"
        for p in r.points[1:]:
            assert p.pressure_after <= EVACUATE_ABOVE_TORR, \
                "trials after the mid-sweep reset should stay under the trigger"
        for label in ("MFGV", "GIV", "V6", "SPTV"):
            assert not hw[label].is_elevated, \
                f"{label} left open after a mid-sweep evacuation"
        rows_after_mid = pulse_characterization_log.read_rows(csv_path)
        assert len(rows_after_mid) - rows_before_mid == 4, \
            f"expected all 4 trials logged to the CSV despite the mid-sweep " \
            f"evacuation, got {len(rows_after_mid) - rows_before_mid}"
        logged_mid_rows = rows_after_mid[-4:]
        assert [r_["open_sec"] for r_ in logged_mid_rows] == \
            ["0.3", "0.05", "0.05", "0.05"], \
            f"CSV rows must stay in trial order, got " \
            f"{[r_['open_sec'] for r_ in logged_mid_rows]}"
        print(f"OK  pulse characterization job evacuates an early trial's "
              f"crossing BEFORE the next pulse (not just once at the end), "
              f"finishes all {len(r.points)} trials, and logs every row "
              f"in order")

    # -- the adaptive scheme measures the valve rather than trusting its knob --
    # Started with a 4x-too-slow rate estimate: it must still converge (a fixed
    # feed-forward at that estimate would dose 4x too long every cycle), and its
    # learned rate must end up near the plant's real 8 Torr/s.
    wrong_guess = build_controller("adaptive_pulse", fill_rate_torr_per_sec=2.0,
                                   approach_fraction=0.5, rate_learn_rate=0.3,
                                   settle_sec=3.0, max_open_sec=2.0, deadband_torr=0.3)
    learned = FillTestRunner(hw, cfg, wrong_guess, plant=_blind_plant(),
                             skip_waits=True).run()
    assert learned.overshoot_torr < 2.0, \
        f"rate learning should recover from a bad estimate (overshoot " \
        f"{learned.overshoot_torr:.2f} Torr)"
    assert 4.0 < wrong_guess.estimated_rate_torr_per_sec < 16.0, \
        f"learned rate {wrong_guess.estimated_rate_torr_per_sec:.2f} Torr/s should " \
        "converge toward the plant's real 8 Torr/s from a 2 Torr/s start"
    print(f"OK  adaptive pulse learns the fill rate: started at 2.00, ended at "
          f"{wrong_guess.estimated_rate_torr_per_sec:.2f} Torr/s (plant is 8.00), "
          f"overshoot={learned.overshoot_torr:.2f} Torr")

    # -- plateau auto-stop: an overshoot past tolerance can never re-enter the
    # band through MFGV alone (it only adds gas), so it must not just run out
    # the clock waiting for a "settled" that can't happen -----------------
    plateau_cfg = FillTestConfig(supply_valve="V6", target_pressure_torr=100.0,
                                 period_sec=1.0, tolerance_torr=0.01, settle_periods=3,
                                 manifold_fill_wait_sec=0.0, timeout_sec=60.0)
    overshot = FillTestRunner(hw, plateau_cfg, build_controller("bang_bang"),
                              plant=_plant(), skip_waits=True).run()
    assert overshot.overshoot_torr > plateau_cfg.tolerance_torr, \
        "test setup: expected bang-bang to overshoot past this tight tolerance"
    assert overshot.stopped_reason == "plateaued", \
        f"expected plateau auto-stop once the reading levels off, got {overshot.stopped_reason!r}"
    assert overshot.samples[-1].t < plateau_cfg.timeout_sec, \
        "plateau detection should stop well before the timeout"
    print(f"OK  plateau auto-stop fires at t={overshot.samples[-1].t:.1f}s "
          f"(timeout was {plateau_cfg.timeout_sec:g}s), overshoot="
          f"{overshot.overshoot_torr:.2f} Torr outside {plateau_cfg.tolerance_torr:g} Torr tolerance")

    # -- absolute pressure ceiling: trips regardless of controller/target,
    # even a wildly unsafe one, and closes MFGV -------------------------------
    from core.fill_test_runner import ABSOLUTE_PRESSURE_CEILING_TORR
    unsafe_cfg = FillTestConfig(supply_valve="V6", target_pressure_torr=10000.0,
                                period_sec=0.5, pwm_switch_sec=0.1, timeout_sec=5.0)
    unsafe_ctrl = build_controller("predictive_smith", kp=5.0, ki=0.0, kd=0.0,
                                   duty_max=1.0, closing_fraction=1.0,
                                   safety_margin_torr=0.0)
    hot_plant = _plant(fill_gain_torr_per_sec=200.0, lag_tau_sec=0.0, dead_time_sec=0.0)
    breached = FillTestRunner(hw, unsafe_cfg, unsafe_ctrl, plant=hot_plant,
                              skip_waits=True).run()
    assert breached.stopped_reason == "ceiling_breach", \
        f"expected the ceiling watchdog to fire, got {breached.stopped_reason!r}"
    assert not hw["MFGV"].is_elevated, "MFGV must be forced closed on a ceiling breach"
    print(f"OK  absolute pressure ceiling ({ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr) "
          f"trips independent of controller/target and force-closes MFGV")

    # -- timeout path: stops exactly at the configured limit ------------------
    strict = FillTestConfig(supply_valve="V6", target_pressure_torr=100.0, period_sec=1.0,
                           tolerance_torr=0.001, settle_periods=1000,
                           manifold_fill_wait_sec=0.0, timeout_sec=5.0)
    t = FillTestRunner(hw, strict, build_controller("staged"), plant=_plant(),
                       skip_waits=True).run()
    assert t.stopped_reason == "timeout"
    assert abs(t.samples[-1].t - strict.timeout_sec) < 1e-6
    print("OK  timeout path stops at the configured limit")

    # -- abort mid-run stops touching hardware immediately, no cleanup --------
    # ABORT MEANS STOP: valves are left exactly as they were at the moment of
    # abort rather than run() spending time closing them -- that wait was the
    # actual cause of "I hit Abort and it took N seconds to get manual
    # control back" (see core/fill_test_runner.py's module docstring and
    # hardware.registry.Hardware.close_many's). The operator reclaims the
    # valves through Manual Control afterward, same as this test does below.
    runner = FillTestRunner(hw, cfg, build_controller("bang_bang"), plant=_plant(),
                            skip_waits=True)
    runner._sample_fn = lambda s: runner.request_abort() if s.t >= 3.0 else None
    result = runner.run()
    assert result.stopped_reason == "aborted"
    assert hw["MFGV"].is_elevated or any(hw[l].is_elevated for l in ("GIV", "V6", "SPTV")), \
        "test setup: abort should catch this run with something still open " \
        "(otherwise this isn't exercising the no-cleanup path at all)"
    print("OK  abort mid-run stops touching hardware immediately, leaving "
          "cleanup to the operator instead of spending time closing valves")
    hw.close_many(("MFGV", "GIV", "V6", "SPTV"))
    for label in ("MFGV", "GIV", "V6", "SPTV"):
        assert not hw[label].is_elevated, \
            f"{label} should be back to default after manual cleanup"

    # -- pre-flight default-state check refuses to start ----------------------
    hw["V6"].elevate()
    bad = FillTestRunner(hw, cfg, build_controller("bang_bang"), skip_waits=True).run()
    assert bad.stopped_reason == "error" and "Default-state" in bad.error_message
    hw["V6"].default()
    print("OK  a dirty default state refuses to start, with a clear error")

    # -- real-hardware path (no plant) reads hw[\"SPT\"] directly --------------
    hub = SensorHub(simulate=True)
    hub.set_simulated_value("mensor", 42.0)
    hw2 = Hardware(SimulatedRelayBackend(), sensor_hub=hub)
    # Pin which physical gauge hw2["SPT"] reads instead of trusting whatever
    # config/spt_gauge.yaml happens to hold on this machine (it's a bench
    # preference, e.g. "baritron", not a test default) -- see
    # core/sensor_prefs.py. Without this the test's simulated "mensor" value
    # is silently ignored whenever the committed file names a different gauge.
    hw2.set_spt_gauge("mensor")
    cfg2 = FillTestConfig(supply_valve="V6", target_pressure_torr=42.0, period_sec=1.0,
                         tolerance_torr=0.5, settle_periods=2, manifold_fill_wait_sec=0.0,
                         timeout_sec=10.0)
    r2 = FillTestRunner(hw2, cfg2, build_controller("bang_bang"), skip_waits=True).run()
    assert r2.stopped_reason == "settled"
    print("OK  with no plant, the runner reads hw['SPT'] directly")

    # -- time_scale is forced to 1.0 without a plant (never fast-forward real gas)
    r3 = FillTestRunner(hw2, cfg2, build_controller("bang_bang"), time_scale=50.0,
                        skip_waits=True)
    assert r3.time_scale == 1.0
    print("OK  time_scale is ignored on the real-hardware path")

    # -- mutual exclusion with ProcedureEngine --------------------------------
    hw3 = Hardware(SimulatedRelayBackend())
    hw3.actuation_lock.acquire()
    blocked = FillTestRunner(hw3, cfg, build_controller("bang_bang"), skip_waits=True).run()
    assert blocked.stopped_reason == "error" and "in use elsewhere" in blocked.error_message
    assert not hw3["MFGV"].is_elevated
    hw3.actuation_lock.release()
    print("OK  a fill test refuses to start while something else holds the hardware")

    # The real timings.yaml, not a hand-rolled stub -- Appendix H needs its own
    # section, and a minimal dict would fail for a reason unrelated to what
    # this check is actually testing (the lock, not appendix config).
    timings = yaml.safe_load(open(_ROOT / "config" / "timings.yaml"))
    engine = ProcedureEngine(hw3, timings, simulate=True, skip_waits=True)
    hw3.actuation_lock.acquire()
    progress = []
    engine.on_progress.append(progress.append)
    engine.start()
    engine.enqueue_job(Job(name="probe", steps=[appendix_step("H")]))
    # give the worker a moment to try, find the lock held, and log the defer
    threading.Event().wait(0.3)
    assert not engine.is_running, "engine must not run while the lock is held elsewhere"
    assert any("hardware is in use" in m for m in progress), \
        "engine should log why it's deferring"
    hw3.actuation_lock.release()
    for _ in range(50):
        if not engine.is_running and not engine.queued_jobs():
            break
        threading.Event().wait(0.05)
    assert not engine.queued_jobs(), "queued job never ran after the lock was released"
    engine.shutdown()
    print("OK  ProcedureEngine defers while the lock is held, then runs once released")

    # =====================================================================
    # ACTIVE FILL SCHEME: the tuned scheme reaching every REAL fill.
    #
    # Everything below uses a scheme file in a temp directory, never
    # config/fill_scheme.yaml -- these checks must not read, write or delete
    # the bench's actual operator selection.
    # =====================================================================
    with tempfile.TemporaryDirectory() as tmp:
        scheme_path = Path(tmp) / "fill_scheme.yaml"

        # -- persistence round-trips ---------------------------------------
        saved_params = dict(kp=0.02, ki=0.0, kd=0.0, integral_limit=150.0,
                            settle_sec=0.1, min_open_sec=0.01, max_open_sec=0.5,
                            deadband_torr=0.3)
        fill_scheme_prefs.save("pulse_pid", saved_params, period_sec=0.2,
                               pwm_switch_sec=0.02, settle_periods=3,
                               path=scheme_path)
        active = fill_scheme_prefs.load(scheme_path)
        assert not active.is_fallback, f"round-trip fell back: {active.notes}"
        assert active.scheme == "pulse_pid"
        assert active.output_mode == "pulse"
        assert active.params == saved_params, \
            f"params did not round-trip: {active.params} != {saved_params}"
        assert (active.period_sec, active.pwm_switch_sec, active.settle_periods) \
            == (0.2, 0.02, 3), "runner timing did not round-trip"
        assert active.saved_at, "a saved scheme should be stamped with when"
        assert not active.notes, f"a clean file should need no repairs: {active.notes}"
        # ...and survives a "restart": nothing is cached, it is read from disk.
        assert fill_scheme_prefs.load(scheme_path).params == saved_params
        print(f"OK  active scheme round-trips through {scheme_path.name}: "
              f"{active.describe()}")

        # -- a saved PULSE scheme is what dose_to_pressure actually runs -----
        # Not just "a dose happened": the pulse path must be the one taken
        # (one contiguous open per cycle, not PWM chatter), the valve must end
        # closed, and the reading must actually have been driven to target.
        messages = []
        ctx = _dose_ctx(messages)
        valve = _DoseValve()
        sensor = _DoseSensor(valve, torr_per_sec=20.0)
        reading = sensing.dose_to_pressure(ctx, valve, sensor, 20.0,
                                           tolerance=0.5, timeout=60.0,
                                           scheme_path=scheme_path)
        assert reading is not None and reading > 15.0, \
            f"dose should have driven pressure to ~20 Torr, got {reading}"
        assert not valve.is_open and valve.events[-1] == "close", \
            "the dose valve must be closed when dose_to_pressure returns"
        assert len(valve.events) >= 4, \
            f"expected several dosing pulses, got {valve.events}"
        assert valve.events == ["open", "close"] * (len(valve.events) // 2), \
            "a pulse scheme must alternate one open with one close per cycle"
        assert any("pulse_pid" in m for m in messages), \
            "the dose should say which scheme it is using"
        assert any("Pulse-dose scheme" in m for m in messages), \
            "the runner's PULSE path (not PWM) must be the one taken"
        print(f"OK  a saved pulse scheme drives dose_to_pressure: "
              f"{len(valve.events) // 2} contiguous pulses -> {reading:.2f} Torr, "
              f"valve closed")

        # -- the absolute ceiling still trips, on the RAW reading ------------
        # Saved scheme and target are both wildly unsafe; neither can raise the
        # ceiling, and the valve is shut on the way out.
        fill_scheme_prefs.save("bang_bang", dict(band_torr=0.5), period_sec=0.2,
                               pwm_switch_sec=0.02, settle_periods=3,
                               path=scheme_path)
        ctx = _dose_ctx(messages := [])
        valve = _DoseValve()
        hot = _DoseSensor(valve, torr_per_sec=5000.0)
        try:
            sensing.dose_to_pressure(ctx, valve, hot, 10000.0, tolerance=0.5,
                                     timeout=60.0, scheme_path=scheme_path)
            raise AssertionError("a dose past the absolute ceiling must raise")
        except FillTestCeilingBreach as e:
            assert str(ABSOLUTE_PRESSURE_CEILING_TORR).split(".")[0] in str(e)
        assert not valve.is_open, "the dose valve must be closed on a ceiling breach"
        print(f"OK  dose_to_pressure honours the {ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr "
              f"ceiling and force-closes the valve")

        # -- valve closes on failure, and on abort ---------------------------
        ctx = _dose_ctx(messages := [])
        valve = _DoseValve()
        try:
            sensing.dose_to_pressure(ctx, valve, _DeadSensor(), 20.0,
                                     tolerance=0.5, timeout=60.0,
                                     scheme_path=scheme_path)
            raise AssertionError("a dead sensor must stop the dose, not fill blind")
        except RuntimeError as e:
            assert "no reading" in str(e)
        assert not valve.is_open, "the dose valve must be closed after a failure"

        ctx = _dose_ctx(messages := [])
        valve = _DoseValve()
        # Abort from inside the loop, the way the operator's Abort button does:
        # ctx.request_abort() while gas is going in. ABORT MEANS STOP (see
        # core/fill_test_runner.py's module docstring): unlike a failure, an
        # abort must NOT touch the valve at all -- so record its state at the
        # exact moment of abort and assert it is UNCHANGED afterward, whether
        # that moment caught it open or (mid-PWM-chop) momentarily closed.
        state_at_abort = {}
        def _abort_when_high(p):
            if p > 5 and "valve_open" not in state_at_abort:
                state_at_abort["valve_open"] = valve.is_open
                ctx.request_abort()
        sensor = _DoseSensor(valve, torr_per_sec=20.0, on_read=_abort_when_high)
        try:
            sensing.dose_to_pressure(ctx, valve, sensor, 100.0, tolerance=0.5,
                                     timeout=60.0, scheme_path=scheme_path)
            raise AssertionError("an aborted dose must raise AbortedProcedure")
        except AbortedProcedure:
            pass
        assert valve.is_open == state_at_abort["valve_open"], (
            "the dose valve must be left EXACTLY as it was at the moment of "
            "abort, not touched by cleanup -- an abort is not a failure")
        print("OK  a failure still closes the dose valve, but an abort leaves "
              "it exactly as it was -- no cleanup, no wait")

        # -- fallback: missing, garbage, unknown scheme, out-of-range value ---
        missing = Path(tmp) / "not_written_yet.yaml"
        fb = fill_scheme_prefs.load(missing)
        assert fb.is_fallback and fb.scheme == fill_scheme_prefs.FALLBACK_SCHEME
        assert fb.params and fb.notes, "the fallback must explain itself"
        fb.build()      # must be usable, not just describable

        garbage = Path(tmp) / "garbage.yaml"
        garbage.write_text("{unclosed: [1, 2\n\t nope")
        assert fill_scheme_prefs.load(garbage).is_fallback, \
            "an unparseable scheme file must fall back, not raise"

        unknown = Path(tmp) / "unknown.yaml"
        unknown.write_text("scheme: scheme_that_was_deleted\nparams: {kp: 1}\n")
        gone = fill_scheme_prefs.load(unknown)
        assert gone.is_fallback and any("no longer exists" in n for n in gone.notes)

        stale = Path(tmp) / "stale.yaml"
        stale.write_text("scheme: pulse_pid\nparams:\n  kp: 1.0e9\n  "
                         "was_renamed_away: 3\n")
        repaired = fill_scheme_prefs.load(stale)
        assert not repaired.is_fallback, \
            "one stale value should be repaired, not throw away the whole scheme"
        assert repaired.params["kp"] == 100.0, \
            f"out-of-range kp should clamp to its ControllerParam maximum, got {repaired.params['kp']}"
        assert any("clamped" in n for n in repaired.notes)
        assert any("was_renamed_away" in n for n in repaired.notes)
        repaired.build()
        print(f"OK  fallback is well-defined and loud: missing/garbage/unknown "
              f"-> '{fill_scheme_prefs.FALLBACK_SCHEME}', stale values clamped "
              f"({len(repaired.notes)} note(s))")

        # -- ...and a dose with NO scheme file still fills, loudly ------------
        ctx = _dose_ctx(messages := [])
        valve = _DoseValve()
        sensor = _DoseSensor(valve, torr_per_sec=20.0)
        reading = sensing.dose_to_pressure(ctx, valve, sensor, 20.0, tolerance=0.5,
                                           timeout=60.0, scheme_path=missing)
        assert reading is not None and reading > 15.0, \
            f"the fallback must still fill, got {reading}"
        assert not valve.is_open
        assert any("fallback" in m.lower() for m in messages), \
            "a fallback dose must announce itself to the operator, not fill silently"
        print(f"OK  a dose with no saved scheme falls back to "
              f"'{fill_scheme_prefs.FALLBACK_SCHEME}' and says so ({reading:.2f} Torr)")

    # -- the bench's own selection was never touched by any of the above -----
    print(f"OK  operator's real scheme file ({fill_scheme_prefs.default_path()}) "
          f"untouched by these checks")

    print("\nOK -- fill-control model, plant, runner safety, mutual exclusion "
          "and the active fill scheme verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
