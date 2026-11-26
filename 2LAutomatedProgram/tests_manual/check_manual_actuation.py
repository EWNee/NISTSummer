"""Check the two ways a manual valve click could report a position it has not
reached: a view that never heard about the write, and a travel wait cut short.

BACKGROUND. Both of these were found while chasing "the buttons stopped
flashing", and neither is about flashing as such. They are the same underlying
fault in two places -- a manual control surface making a confident claim about
a valve's position that it has not earned.

  ONE STATE MACHINE PER WINDOW. MainWindow has four manual surfaces (the
  schematic, the Control Center's ignition strip, the Fill Testing grid and the
  Manual Ignition grid). Each used to build its own ActuationController, so
  each kept a private _busy/_unreachable set. A valve whose relay write went
  unacknowledged latched solid-yellow "position unconfirmed" on the schematic
  while the Fill Testing grid -- which never issued that write -- went on
  showing it plain green. Whichever tab the operator happened to be on read as
  authoritative, so the disagreement was invisible from either side.

  A STALE ABORT MUST NOT SHORTEN A TRAVEL WAIT. RunContext.pause_for_actuation
  returns early when the abort flag is set. The flag is cleared only when the
  NEXT job starts (ProcedureEngine._run_job_locked), and aborting deliberately
  HALTS the queue so the operator gets the hardware back -- so "abort
  requested, flag still set, nothing running" is the normal state of the rig
  for exactly as long as the operator is standing there using the manual panel
  afterwards. Every motor-valve click in that window returned instantly, and
  the button settled to a resting colour about fifteen seconds before the ball
  stopped moving. The fix consults Hardware.actuation_lock, which automation
  holds and the manual panel never does.

Run:  python -m tests_manual.check_manual_actuation
(from the 2LAutomatedProgram directory)
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from PySide6.QtWidgets import QApplication            # noqa: E402

from core.context import RunContext                    # noqa: E402
from gui import actuation                              # noqa: E402
from gui.manual_control_panel import ManualControlPanel  # noqa: E402
from hardware.registry import Hardware                 # noqa: E402

_failures: list[str] = []


def check(name, condition, detail=""):
    if condition:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}" + (f" -- {detail}" if detail else ""))
        _failures.append(name)


class _UnackedBackend:
    """Reaches the module, never gets a confirmation back.

    The real case: 2LManualProgram's control_gui acks with `len(response) > 0`,
    so a peer that answers with nothing returns False here WITHOUT raising.
    That is the write whose position is genuinely unknown.
    """

    def set(self, relay_num, on):
        return False


def _hardware(backend):
    return Hardware(backend, timings={"global": {"motor_valve_open_sec": 0.05,
                                                 "motor_valve_close_sec": 0.05}})


# -- one state machine per window --------------------------------------------
def check_shared_controller(app):
    """Views sharing a controller agree about an unconfirmed position."""
    print("one state machine per window")

    hw = _hardware(_UnackedBackend())
    controller = actuation.ActuationController(hw)
    schematic_side = ManualControlPanel(hw, controller=controller)
    fill_side = ManualControlPanel(hw, controller=controller)

    label = "V2"
    controller.toggle(label)
    deadline = time.monotonic() + 5.0
    while controller.is_busy(label) and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()

    state = controller.state_of(label)
    check("an unacknowledged write latches UNREACHABLE",
          state is actuation.State.UNREACHABLE, f"got {state}")
    check("and BOTH views report it, because there is only one answer",
          (schematic_side._controller.state_of(label)
           is fill_side._controller.state_of(label)
           is actuation.State.UNREACHABLE),
          "a second controller would leave the view that did not issue the "
          "write showing a plain, confident ON/OFF")

    # The lock is one flag too, not four that can drift.
    controller.lock("automation running")
    check("locking through one view locks the others",
          schematic_side._controller.locked and fill_side._controller.locked)
    controller.unlock()

    schematic_side.deleteLater()
    fill_side.deleteLater()
    app.processEvents()


def check_main_window_wires_one(app):
    """Structural: MainWindow must hand its controller to every manual surface.

    Checked on the source rather than by building MainWindow, which would want
    the whole engine stack (real sensor I/O, a relay backend, the cDAQ stub).
    What can regress here is somebody adding a fifth panel, or dropping the
    argument from an existing one, and that is visible in the text.
    """
    print("MainWindow builds exactly one")

    text = (_ROOT / "gui" / "main_window.py").read_text(encoding="utf-8")

    built = re.findall(r"actuation\.ActuationController\(", text)
    check("exactly one ActuationController is constructed",
          len(built) == 1, f"found {len(built)}")

    # Every manual surface that TAKES a controller must be given the shared one.
    # The lookbehind keeps GasFlowManualControlPanel out of this: it ends in the
    # same word but is a duty-cycle driver, not a view of component state, and
    # takes no controller.
    panels = re.findall(
        r"(?<![A-Za-z_])(ManualControlPanel|SchematicControlPanel)\((.*?)\)",
        text, flags=re.S)
    check("all four manual panels are constructed", len(panels) == 4,
          f"found {len(panels)}: {[p[0] for p in panels]}")
    missing = [name for name, args in panels if "controller=self.actuation" not in args]
    check("every one is handed the shared controller", not missing,
          f"{missing} build their own, so they cannot agree with the others")


# -- a stale abort must not shorten a travel wait ----------------------------
def check_stale_abort(app):
    """A manual click waits out its real travel even with the abort flag set."""
    print("a stale abort does not shorten a manual travel wait")

    lock = threading.Lock()
    ctx = RunContext({})
    ctx.bind_actuation_lock(lock)

    # The state the rig is actually in after an abort: flag set, queue halted,
    # nothing holding the hardware, operator using the manual panel.
    ctx.request_abort()

    travel = 0.30
    start = time.monotonic()
    ctx.pause_for_actuation(travel)
    manual_elapsed = time.monotonic() - start
    check("a manual click still waits out the full travel",
          manual_elapsed >= travel * 0.9,
          f"returned after {manual_elapsed:.3f}s of a {travel:.2f}s travel -- the "
          f"button would settle to a resting colour with the ball still moving")

    # Automation, which is what the early return exists for, is unaffected.
    with lock:
        start = time.monotonic()
        ctx.pause_for_actuation(travel)
        auto_elapsed = time.monotonic() - start
    check("automation still aborts its wait promptly",
          auto_elapsed < travel * 0.5,
          f"took {auto_elapsed:.3f}s; an abort must not block the worker thread "
          f"(and the manual panel's unlock) for the rest of the travel")

    # A wait with no abort pending is unchanged either way round.
    ctx.clear_abort()
    start = time.monotonic()
    ctx.pause_for_actuation(travel)
    check("an ordinary wait is unaffected",
          (time.monotonic() - start) >= travel * 0.9)

    # Not a hot loop: Event.wait() returns True IMMEDIATELY once the flag is
    # set, so watching it on the manual path would spin the whole travel away
    # burning a core. Measured rather than argued.
    ctx.request_abort()
    start_cpu = time.process_time()
    ctx.pause_for_actuation(travel)
    cpu = time.process_time() - start_cpu
    check("and it sleeps rather than spinning", cpu < travel * 0.5,
          f"burned {cpu:.3f}s of CPU over a {travel:.2f}s wait")


def check_lock_is_bound(app):
    """Hardware.bind_context must actually hand the lock over, or the fix above
    is inert: an unbound context reads as "no automation" and would then never
    honour a real abort."""
    print("the lock reaches the context")

    hw = _hardware(_UnackedBackend())
    ctx = RunContext({})
    check("a fresh context has no lock", ctx._actuation_lock is None)
    hw.bind_context(ctx)
    check("bind_context binds this rig's actuation_lock",
          ctx._actuation_lock is hw.actuation_lock,
          "without this every wait reads as manual and a real abort would sit "
          "out the full travel time")


def main():
    app = QApplication.instance() or QApplication([])

    check_shared_controller(app)
    check_main_window_wires_one(app)
    check_stale_abort(app)
    check_lock_is_bound(app)

    print()
    if _failures:
        print(f"FAILED ({len(_failures)}): " + ", ".join(_failures))
        return 1
    print("OK -- one state machine per window, and a stale abort cannot cut a "
          "manual valve's travel short.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
