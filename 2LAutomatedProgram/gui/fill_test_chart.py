"""Live chart for the Fill Testing tab: SPT pressure vs. time, against the
target, with commanded duty and the on/off state of the selected gas-flow valve
plotted underneath.

This is the "compare against static pressure transducer data" view -- the SPT
trace (solid) is what actually happened; the target (dashed) and tolerance band
(shaded) are what was asked for, so overshoot and settling are visible directly
rather than read off a table of numbers.

A/B COMPARISON. Starting a new run fades the just-finished trace to a light
grey "previous run" line rather than discarding it, so switching controllers
(or retuning one) and starting again puts both traces on the same axes with the
same target -- which is the direct way to answer "did that change help?"
without needing a separate diffing tool.

Incremental updates, not full redraws: samples are appended to the line data
and a throttling QTimer (10 Hz) does the actual `draw_idle()`, so a short
control period (many samples/sec) can't make the chart the bottleneck the way
a from-scratch redraw would.

THE SPT TRACE UPDATES FASTER THAN THE CONTROL PERIOD. `add_sample` (one point
per period/cycle -- whenever the controller recomputes duty) and
`add_pressure_reading` (fired from FillTestRunner's pressure_sample_fn, at
`pwm_switch_sec` cadence on real hardware -- see its docstring) both feed the
SAME pressure line, so the trace shows every actual SPT re-read, not just the
readings that happened to coincide with a solenoid command. Duty and valve state
are still only meaningful at their own cadences (a duty is one number per
period; a relay transition is a discrete event) so `_duty`/`_valve_t` stay on
their own timestamp arrays -- only the pressure trace gets the denser one.
"""

from __future__ import annotations

import matplotlib
matplotlib.use("QtAgg")     # noqa: E402 -- must precede the backend import

from matplotlib.backends.backend_qtagg import (           # noqa: E402
    FigureCanvasQTAgg as FigureCanvas,
    NavigationToolbar2QT as NavigationToolbar,
)
from matplotlib.figure import Figure                       # noqa: E402
from PySide6.QtCore import QTimer                           # noqa: E402
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget   # noqa: E402

_FLUSH_MS = 100


class FillTestChart(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self.figure = Figure(figsize=(8, 6), layout="constrained")
        self.canvas = FigureCanvas(self.figure)
        self.canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.canvas.setMinimumHeight(280)
        root.addWidget(NavigationToolbar(self.canvas, self))
        root.addWidget(self.canvas, stretch=1)

        self.ax_p, self.ax_duty, self.ax_valve = self.figure.subplots(
            3, 1, sharex=True, height_ratios=[3, 1, 1])

        self._t: list[float] = []
        self._duty: list[float] = []
        # Pressure has its own timestamp array, denser than _t: every
        # add_sample() point lands here too, but so does every reading from
        # add_pressure_reading() in between -- see the module docstring.
        self._pt: list[float] = []
        self._pp: list[float] = []
        self._valve_t: list[float] = []
        self._valve_state: list[float] = []
        self._prev_t: list[float] = []
        self._prev_p: list[float] = []
        self._dirty = False

        self._build_artists()

        self._timer = QTimer(self)
        self._timer.setInterval(_FLUSH_MS)
        self._timer.timeout.connect(self._flush)
        self._timer.start()

    def _build_artists(self):
        self.ax_p.set_ylabel("SPT pressure (Torr)")
        self.ax_duty.set_ylabel("Valve duty")
        self.ax_duty.set_ylim(-0.05, 1.05)
        self.ax_valve.set_ylabel("Valve state")
        self.ax_valve.set_xlabel("time since dosing began (s)")
        self.ax_valve.set_ylim(-0.15, 1.15)
        self.ax_valve.set_yticks([0, 1])
        self.ax_valve.set_yticklabels(["OFF", "ON"])

        self.line_prev, = self.ax_p.plot([], [], color="#888888", alpha=0.55,
                                         lw=1.5, label="previous run")
        self.line_p, = self.ax_p.plot([], [], color="#1a5276", lw=2,
                                      label="SPT reading")
        self.line_target = self.ax_p.axhline(0, color="#b3141c", ls="--",
                                             lw=1.2, label="target")
        self.band = self.ax_p.axhspan(0, 0, color="#b3141c", alpha=0.08)
        self.ax_p.legend(loc="upper left", fontsize=8)

        self.line_duty, = self.ax_duty.step([], [], where="post", color="#1a7a32")

        self.line_valve, = self.ax_valve.step([], [], where="post", color="#8e44ad", lw=1.5)

    # -- public ---------------------------------------------------------------
    def start_run(self, *, target_torr: float, tolerance_torr: float, flow_valve: str):
        """Fade the just-finished trace to grey and clear the live one."""
        self.ax_duty.set_ylabel(f"{flow_valve} duty")
        self.ax_valve.set_ylabel(f"{flow_valve} state")
        if self._pt:
            self._prev_t, self._prev_p = list(self._pt), list(self._pp)
            self.line_prev.set_data(self._prev_t, self._prev_p)

        self._t, self._duty = [], []
        self._pt, self._pp = [], []
        self._valve_t, self._valve_state = [], []
        self.line_p.set_data([], [])
        self.line_duty.set_data([], [])
        self.line_valve.set_data([], [])
        self.line_target.set_ydata([target_torr, target_torr])

        self.band.remove()
        self.band = self.ax_p.axhspan(target_torr - tolerance_torr,
                                      target_torr + tolerance_torr,
                                      color="#b3141c", alpha=0.08)
        self._dirty = True
        self._flush()   # show the cleared/faded state immediately, don't wait for the timer

    def add_sample(self, t: float, pressure, duty: float):
        self._t.append(t)
        self._duty.append(duty)
        self._pt.append(t)
        self._pp.append(pressure if pressure is not None else float("nan"))
        self._dirty = True

    def add_pressure_reading(self, t: float, pressure):
        """A pressure-only point BETWEEN control-period samples -- wired to
        FillTestRunner's pressure_sample_fn, which fires every time SPT is
        actually re-read on real hardware (see its docstring), much more
        often than once per solenoid command. `pressure is None` (a dead
        sensor mid-hold) is dropped rather than plotted as a gap-causing NaN,
        since add_sample already reports a real None reading once per
        period."""
        if pressure is None:
            return
        self._pt.append(t)
        self._pp.append(pressure)
        self._dirty = True

    def add_valve_event(self, t: float, is_on: bool):
        """Record a commanded transition on the selected relay (see
        FillTestRunner's valve_state_fn) -- fires once per elevate()/default()
        call, including every on/off chop within a period's PWM realization,
        so a mid-range duty shows up as real relay chatter rather than one
        flat "on" span for the whole period."""
        self._valve_t.append(t)
        self._valve_state.append(1.0 if is_on else 0.0)
        self._dirty = True

    def clear(self):
        self._t, self._duty = [], []
        self._pt, self._pp = [], []
        self._valve_t, self._valve_state = [], []
        self._prev_t, self._prev_p = [], []
        self.line_p.set_data([], [])
        self.line_prev.set_data([], [])
        self.line_duty.set_data([], [])
        self.line_valve.set_data([], [])
        self._flush()

    # -- drawing ---------------------------------------------------------------
    def _flush(self):
        if not self._dirty:
            return
        self._dirty = False
        self.line_p.set_data(self._pt, self._pp)
        self.line_duty.set_data(self._t, self._duty)
        self.line_valve.set_data(self._valve_t, self._valve_state)
        for ax in (self.ax_p, self.ax_duty):
            ax.relim()
            ax.autoscale_view()
        self.ax_valve.relim()
        self.ax_valve.autoscale_view(scaley=False)
        self.canvas.draw_idle()

    def flush_now(self):
        """Force the final samples on screen without waiting for the timer --
        called when a run ends, so the last point is never left unpainted."""
        self._dirty = True
        self._flush()
