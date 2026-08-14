"""The mixing-volume run, drawn: measured V_line/V_chamber per cycle.

WHAT THIS CHART IS FOR, AND WHY IT IS NOT A PRESSURE TRACE. The fill-test chart
plots pressure against time because the SHAPE over time is the thing being
judged there. Here the run produces one number per cycle, and the two questions
an operator actually has are both about how those numbers relate to each other:

  * do the cycles AGREE? (scatter = a leak, or fills not reaching target --
    the spread is the only thing that distinguishes a calibration from noise)
  * is the ratio FLAT across fill pressure? V_line/V_chamber is a ratio of
    volumes and cannot depend on the pressure it was measured at, so a trend
    here is a real finding: adsorption, gauge non-linearity, or a
    pressure-dependent leak.

So: one point per cycle, x = cycle index, colour/marker grouped by fill target,
with the running mean drawn across them. A sweep makes the second question
visible at a glance -- three flat clusters at the same height is a sound
measurement; three clusters at different heights is the finding.
"""

from __future__ import annotations

import matplotlib
matplotlib.use("QtAgg")                                       # noqa: E402

from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget   # noqa: E402
from matplotlib.backends.backend_qtagg import (                   # noqa: E402
    FigureCanvasQTAgg as FigureCanvas,
    NavigationToolbar2QT as NavigationToolbar,
)
from matplotlib.figure import Figure                              # noqa: E402

from gui import theme                                             # noqa: E402


class MixingVolumeChart(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        self.figure = Figure(figsize=(6, 4), layout="constrained")
        self.canvas = FigureCanvas(self.figure)
        self.canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.canvas.setMinimumHeight(220)
        root.addWidget(NavigationToolbar(self.canvas, self))
        root.addWidget(self.canvas, stretch=1)

        self.ax = self.figure.add_subplot(111)
        self._cycles = []
        self.clear()

    def clear(self):
        self._cycles = []
        self._redraw()

    def start_run(self):
        self.clear()

    def add_cycle(self, cycle):
        """One finished cycle. Cycles with no usable ratio are kept out of the
        plot but counted, so the x axis still reflects the run's real length."""
        self._cycles.append(cycle)
        self._redraw()

    def _redraw(self):
        ax = self.ax
        ax.clear()
        ax.set_xlabel("Cycle")
        ax.set_ylabel("V_line / V_chamber")
        ax.grid(True, alpha=0.3)

        usable = [c for c in self._cycles if c.volume_ratio is not None]
        if not usable:
            ax.text(0.5, 0.5, "No measured cycles yet",
                    ha="center", va="center", transform=ax.transAxes,
                    color=theme.hint())
            self.canvas.draw_idle()
            return

        by_target = {}
        for c in usable:
            by_target.setdefault(c.target_torr, []).append(c)
        for target, group in sorted(by_target.items()):
            ax.plot([c.index for c in group], [c.volume_ratio for c in group],
                    marker="o", linestyle="none",
                    label=f"{target:g} Torr" if len(by_target) > 1 else "measured")

        ratios = [c.volume_ratio for c in usable]
        mean = sum(ratios) / len(ratios)
        ax.axhline(mean, linestyle="--", linewidth=1,
                   label=f"mean {mean:.4f}")
        ax.legend(loc="best", fontsize="small")
        # Always show a little room around the points: a run whose cycles agree
        # to 1e-9 would otherwise autoscale to a meaningless zoom and look like
        # wild scatter.
        span = max(max(ratios) - min(ratios), 0.02 * max(abs(mean), 1e-6), 1e-4)
        ax.set_ylim(min(ratios) - span, max(ratios) + span)
        self.canvas.draw_idle()

    def flush_now(self):
        self.canvas.draw()
