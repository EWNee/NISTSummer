"""OS-level UI automation for the 2L Chamber GUI.

Drives the REAL, RUNNING app the same way a human operator would -- moving
the mouse, clicking real buttons, reading real widget text via Windows UI
Automation (pywinauto/UIA) -- never by importing or calling into the app's
own Python objects. Nothing in core/, gui/, hardware/, or procedures/ is
touched or imported for actuation; core.fill_control and
core.fill_test_runner are imported ONLY for read-only metadata (param
bounds, the absolute pressure ceiling) used to validate requests before
they're ever sent to the GUI.

ALLOWED ACTIONS, AND ONLY THESE THREE:
    1. set_predictive_smith_params(**overrides) -- Fill Testing tab,
       Predictive Smith scheme only. Any other scheme is never touched.
    2. start_fill_test(supply_valve, target_pressure_torr) -- Fill Testing
       tab, "Add Fill Test to Queue" button only. That button QUEUES the test
       for ProcedureEngine rather than starting it directly, so this call now
       covers a queued-then-running period; it waits for the run to finish
       either way.
    3. evacuate() -- Procedures tab, Appendix D ("Evacuate Chamber with
       Mixing Pump Lines") only, via its own "Add" button.

DELIBERATELY NOT IMPLEMENTED:
    - Anything on the Manual Control Panel (individual relay buttons).
    - The Stop/abort button. Aborting a run is the operator's alone -- see
      abort_watchdog.py, which triggers the SAME button through a global
      hotkey the operator controls directly, independent of anything this
      driver is doing with the mouse.
    - Any control scheme other than Predictive Smith.
    - Any Procedures appendix other than D.
    - Navigating away from the Fill Testing tab while a fill test is
      running (select_tab() enforces this) -- so the operator's Stop
      button is never hidden behind another tab while gas could be
      flowing.

WINDOW BINDING. Every GuiDriver owns exactly one process it launched itself
(tracked by PID from a fresh subprocess.Popen(sys.executable, ...), not by
searching for windows by title -- multiple windows can share very similar
titles, e.g. a real-hardware instance and a --simulate instance open at
once, see class docstring on connect_real() for how the real-hardware case
is handled instead). All control lookups are scoped to that PID's window,
never to a loose Desktop-wide title search, once the window is found.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from pywinauto import Application, Desktop

_REPO_ROOT = Path(__file__).resolve().parent.parent
_MAIN_PY = _REPO_ROOT / "main.py"

# Read-only metadata imports -- no actuation, just validation bounds. See
# module docstring: this is the only contact this file has with core code.
sys.path.insert(0, str(_REPO_ROOT))
from core.fill_control import PredictiveSmithController          # noqa: E402
from core.fill_test_runner import ABSOLUTE_PRESSURE_CEILING_TORR  # noqa: E402

_PARAM_BOUNDS = {p.key: (p.minimum, p.maximum, p.label) for p in PredictiveSmithController.PARAMS}
# must match PredictiveSmithController.name.replace("_"," ").title()
_SCHEME_LABEL = "Predictive Smith"

# Button texts on the Fill Testing tab's "Run" group. Both changed when the tab
# became a queue SUBMITTER rather than a runner; they are named here so the
# next rename is one edit instead of three.
_START_BUTTON = "Add Fill Test to Queue"
_ABORT_BUTTON = "Abort Running Test"


class GuiDriverError(RuntimeError):
    """Anything that stops the driver from safely continuing -- an
    unexpected widget, an ambiguous window, a request outside the allowed
    3 actions. Callers should treat this the same as a hard stop."""


class CeilingBreachDetected(GuiDriverError):
    """The GUI reported stopped_reason == 'ceiling_breach' (rendered today
    as the literal headline text 'ceiling_breach', see the conversation
    that led to this file -- the GUI's own display of this fault is
    understated by design choice, so this driver treats the literal string
    as a hard, loud signal independent of how it's styled on screen)."""


class GuiDriver:
    def __init__(self):
        self.proc: subprocess.Popen | None = None
        self.pid: int | None = None
        self.win = None
        self._owns_process = False

    # -- connecting -----------------------------------------------------
    def connect_simulate(self, timeout=15):
        """Always launches a FRESH `python main.py --simulate` and binds to
        it by the PID that launch itself returns -- never attaches to a
        pre-existing simulate window, so there is zero ambiguity about
        which process this driver is talking to."""
        self.proc = subprocess.Popen([sys.executable, str(_MAIN_PY), "--simulate"],
                                     cwd=str(_REPO_ROOT))
        self.pid = self.proc.pid
        self._owns_process = True
        self._bind_window(timeout, expect_simulate=True)

    def connect_real(self, timeout=15):
        """Real-hardware mode is protected by main.py's cross-process
        HardwareLock -- at most one real instance can run at a time, and a
        second `python main.py` would just fail with 'Hardware in use'.
        So: if a real (non --simulate) instance is already running, ATTACH
        to it (that's the one the operator is watching) rather than trying
        to launch a duplicate. Only launch a new one if none is running.
        """
        existing_pid = self._find_existing_real_pid()
        if existing_pid is not None:
            self.pid = existing_pid
            self._owns_process = False
        else:
            self.proc = subprocess.Popen([sys.executable, str(_MAIN_PY)], cwd=str(_REPO_ROOT))
            self.pid = self.proc.pid
            self._owns_process = True
        self._bind_window(timeout, expect_simulate=False)

    @staticmethod
    def _find_existing_real_pid():
        matches = []
        for w in Desktop(backend="uia").windows():
            try:
                title = w.window_text()
            except Exception:
                continue
            if title.startswith("2L Chamber") and "[SIMULATE]" not in title:
                matches.append(w.process_id())
        if len(matches) > 1:
            raise GuiDriverError(
                f"Found {len(matches)} real-hardware windows at once -- refusing to "
                "guess which one to attach to. Close the extras first.")
        return matches[0] if matches else None

    def _bind_window(self, timeout, expect_simulate):
        app = Application(backend="uia").connect(process=self.pid, timeout=timeout)
        win = app.top_window()
        title = win.window_text()
        if not title.startswith("2L Chamber"):
            raise GuiDriverError(f"Unexpected top window title for pid {self.pid}: {title!r}")
        has_sim_tag = "[SIMULATE]" in title
        if has_sim_tag != expect_simulate:
            raise GuiDriverError(
                f"Window mode mismatch: title={title!r}, expected simulate={expect_simulate}. "
                "Refusing to proceed -- this would mean talking to the wrong instance.")
        win.set_focus()
        self.win = win

    def close(self):
        if self._owns_process and self.proc is not None:
            self.proc.terminate()
        self.win = None

    # -- low-level helpers ------------------------------------------------
    def _group(self, title):
        matches = self.win.descendants(title=title, control_type="Group")
        if not matches:
            raise GuiDriverError(f"No group box found: {title!r}")
        return max(matches, key=lambda m: len(m.children()))

    def _labeled_row_control(self, group, label_text):
        kids = group.children()
        for i, c in enumerate(kids):
            if c.friendly_class_name() == "Static" and c.window_text() == label_text:
                if i + 1 < len(kids):
                    return kids[i + 1]
        raise GuiDriverError(f"No row found for label {label_text!r} in group {group.window_text()!r}")

    def _select_combo(self, combo, item_text):
        combo.click_input()
        time.sleep(0.3)
        items = self.win.top_level_parent().descendants(control_type="ListItem")
        candidates = [i for i in items if i.window_text() == item_text]
        if not candidates:
            raise GuiDriverError(f"Dropdown item not found: {item_text!r}")
        candidates[0].click_input()
        time.sleep(0.3)

    def _set_spinbox(self, control, value_str):
        control.click_input()
        time.sleep(0.1)
        control.type_keys("^a" + value_str + "{ENTER}", with_spaces=True)
        time.sleep(0.1)

    def _goto_fill_testing_unchecked(self):
        """Navigate to the Fill Testing tab without the running-check below
        -- used to read run state itself (Qt only exposes the ACTIVE tab's
        widgets to UIA, so checking run state requires being on this tab
        first) and by select_tab() when the destination IS Fill Testing,
        which is always safe: it never hides the Stop button, only
        navigating AWAY from it does."""
        self.win.set_focus()
        self.win.child_window(title="Fill Testing", control_type="TabItem").select()
        time.sleep(0.3)

    def is_fill_test_running(self):
        """Is OUR fill test the job the engine is currently running?

        This used to read "the Start button is disabled". That stopped being
        true when the tab became a queue submitter: Start (now "Add Fill Test
        to Queue") stays enabled while a test runs, because queuing another one
        is allowed. The abort button is the honest signal -- the panel enables
        it only while its own job is the running one."""
        self._goto_fill_testing_unchecked()
        run_group = self._group("Run")
        return self._button(run_group, _ABORT_BUTTON).is_enabled()

    @staticmethod
    def _button(group, text):
        for c in group.children():
            if c.friendly_class_name() == "Button" and c.window_text() == text:
                return c
        raise GuiDriverError(f"Button not found: {text!r}")

    # -- tab navigation, with the abort-visibility rule -------------------
    def select_tab(self, name):
        if name == "Fill Testing":
            self._goto_fill_testing_unchecked()
            return
        if self.is_fill_test_running():
            raise GuiDriverError(
                f"Refusing to switch to {name!r} while a fill test is running -- "
                "this would hide the operator's Stop button. Wait for the run to "
                "finish first.")
        self.win.set_focus()
        self.win.child_window(title=name, control_type="TabItem").select()
        time.sleep(0.5)

    # -- action 1: set Predictive Smith params -----------------------------
    def set_predictive_smith_params(self, **overrides):
        if self.is_fill_test_running():
            raise GuiDriverError("Refusing to change controller params while a fill test is running.")
        unknown = set(overrides) - set(_PARAM_BOUNDS)
        if unknown:
            raise GuiDriverError(f"Unknown Predictive Smith params (not in PARAMS): {sorted(unknown)}")
        for key, value in overrides.items():
            lo, hi, _label = _PARAM_BOUNDS[key]
            if not (lo <= value <= hi):
                raise GuiDriverError(f"{key}={value} outside allowed range [{lo}, {hi}]")

        self.select_tab("Fill Testing")
        scheme_group = self._group("Control scheme (GCV only)")
        combo = next(c for c in scheme_group.children() if c.friendly_class_name() == "ComboBox")
        self._select_combo(combo, _SCHEME_LABEL)

        # form was rebuilt on scheme change -- re-fetch
        scheme_group = self._group("Control scheme (GCV only)")
        for key, value in overrides.items():
            _lo, _hi, label = _PARAM_BOUNDS[key]
            row_label = label + ":"
            control = self._labeled_row_control(scheme_group, row_label)
            self._set_spinbox(control, self._format_value(value))

    @staticmethod
    def _format_value(value):
        return f"{value:.6f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)

    def ensure_predictive_smith_scheme(self):
        """Call before start_fill_test if you haven't just called
        set_predictive_smith_params -- makes sure the scheme is Predictive
        Smith without touching any parameter values."""
        self.select_tab("Fill Testing")
        scheme_group = self._group("Control scheme (GCV only)")
        combo = next(c for c in scheme_group.children() if c.friendly_class_name() == "ComboBox")
        self._select_combo(combo, _SCHEME_LABEL)

    # -- action 2: start a fill test, and watch it to completion -----------
    def start_fill_test(self, supply_valve, target_pressure_torr, poll_sec=1.0, extra_timeout_sec=60.0):
        if self.is_fill_test_running():
            raise GuiDriverError("A fill test is already running.")
        if not (0 < target_pressure_torr < ABSOLUTE_PRESSURE_CEILING_TORR - 50):
            raise GuiDriverError(
                f"target_pressure_torr={target_pressure_torr} too close to or above the "
                f"{ABSOLUTE_PRESSURE_CEILING_TORR:g} Torr absolute ceiling -- refusing before "
                "even starting. This is a pre-flight sanity check; the runner's own ceiling "
                "watchdog is the real backstop regardless.")

        self.select_tab("Fill Testing")
        gt_group = self._group("Gas & target")
        combo = next(c for c in gt_group.children() if c.friendly_class_name() == "ComboBox")
        combo.click_input()
        time.sleep(0.3)
        items = self.win.top_level_parent().descendants(control_type="ListItem")
        candidates = [i for i in items if i.window_text().startswith(supply_valve + " ")]
        if not candidates:
            available = sorted({i.window_text() for i in items})
            raise GuiDriverError(f"Supply valve {supply_valve!r} not offered by the GUI. "
                                 f"Available: {available}")
        candidates[0].click_input()
        time.sleep(0.3)

        gt_group = self._group("Gas & target")
        target_ctrl = self._labeled_row_control(gt_group, "Target pressure:")
        self._set_spinbox(target_ctrl, f"{target_pressure_torr:g}")

        run_group = self._group("Run")
        # Note this QUEUES the test now rather than starting it; the wait below
        # covers the queued-then-running period, which is why its outer bound
        # is generous.
        self._button(run_group, _START_BUTTON).invoke()

        return self._wait_for_result(poll_sec, extra_timeout_sec)

    def _wait_for_result(self, poll_sec, extra_timeout_sec):
        deadline = time.monotonic() + extra_timeout_sec + 600.0  # generous outer bound
        last_live_text = ""
        # The job may sit QUEUED for a while before it runs, so "not running"
        # is only meaningful once it has actually started.
        started = False
        while time.monotonic() < deadline:
            time.sleep(poll_sec)
            run_group = self._group("Run")
            abort_btn = self._button(run_group, _ABORT_BUTTON)
            statics = [c for c in run_group.children() if c.friendly_class_name() == "Static"]
            texts = [s.window_text() for s in statics]
            if texts:
                last_live_text = texts[-1]
            # Finished = our job is no longer the running one. Waiting on the
            # START button going enabled would return immediately now, since it
            # never disables.
            if started and not abort_btn.is_enabled():
                break
            started = started or abort_btn.is_enabled()
        else:
            raise GuiDriverError("Timed out waiting for the fill test to finish (outer bound hit).")

        summary_group = self._group("Last run")
        summary_text = summary_group.children()[0].window_text() if summary_group.children() else ""
        if "ceiling_breach" in summary_text:
            raise CeilingBreachDetected(
                f"Ceiling breach reported by the runner. Summary text: {summary_text!r}")
        return {"last_live_text": last_live_text, "summary_text": summary_text}

    # -- action 3: evacuate (Appendix D only) -------------------------------
    def evacuate(self, timeout_sec=120.0):
        if self.is_fill_test_running():
            raise GuiDriverError("Refusing to evacuate while a fill test is running -- finish or "
                                 "let it finish first.")
        self.select_tab("Procedures")
        procedures_panel = self._find_procedures_panel()
        other_cb = next(c for c in procedures_panel.descendants(control_type="CheckBox")
                        if c.window_text() == "Other subprocesses")
        if other_cb.get_toggle_state() == 0:
            other_cb.toggle()
            time.sleep(0.5)

        d_static = next(c for c in procedures_panel.descendants(control_type="Text")
                        if c.window_text() == "D. Evacuate Chamber with Mixing Pump Lines")
        parent = d_static.parent()
        kids = parent.children()
        idx = kids.index(d_static)
        add_btn = kids[idx + 1]
        if add_btn.friendly_class_name() != "Button" or add_btn.window_text() != "Add":
            raise GuiDriverError("Unexpected layout next to Appendix D's label -- refusing to guess.")

        add_btn.invoke()
        return self._wait_for_evacuate_complete(timeout_sec)

    def _find_procedures_panel(self):
        for g in self.win.descendants(control_type="Group"):
            try:
                aid = g.element_info.automation_id
            except Exception:
                aid = ""
            if aid and aid.endswith("ProceduresPanel"):
                return g
        raise GuiDriverError("Could not locate ProceduresPanel.")

    def _wait_for_evacuate_complete(self, timeout_sec):
        self.select_tab("Control Center")
        deadline = time.monotonic() + timeout_sec
        marker = "Job 'Appendix D: Evacuate Chamber with Mixing Pump Lines' complete."
        error_marker = "FAILED"
        while time.monotonic() < deadline:
            time.sleep(1.0)
            terminal_group = self._group("Terminal")
            edit = next(c for c in terminal_group.descendants(control_type="Edit"))
            text = edit.window_text()
            if marker in text[-4000:]:
                return {"ok": True}
            if error_marker in text[-2000:]:
                raise GuiDriverError(f"Evacuate appears to have failed -- terminal tail: {text[-2000:]}")
        raise GuiDriverError("Timed out waiting for evacuate (Appendix D) to complete.")
