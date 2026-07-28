"""The φ-vs-pressure coverage map for one (fuel, oxidizer) surface.

Why a plot and not a longer list: at a thousand records, "what have I
characterised and where are the holes?" is a spatial question. A table can tell
you a point exists; only a map tells you a *region* doesn't. This is the
centrepiece of the Ignition Energy tab for that reason.

Encoding:
  - position       phi (x) vs total pressure (y)
  - colour         measured ignition energy, binned on a 5-step ramp
  - marker shape   circle = measured (empirical), square = seeded (original)
  - crosshair      wherever the query above is currently pointing, so you can
                   see whether you're asking inside your data or outside it

Built on QtCharts, which ships with PySide6 -- no new dependency. QtCharts gives
one colour per series, so the energy ramp is implemented as one series per bin;
that also makes the legend a working colour key for free.
"""

from __future__ import annotations

from PySide6.QtCharts import QChart, QChartView, QScatterSeries, QValueAxis
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QVBoxLayout, QWidget

# Five-step ramp, low energy -> high. Colour-blind-safe-ish blue→red ordering.
_RAMP = ["#2c7bb6", "#abd9e9", "#ffffbf", "#fdae61", "#d7191c"]
_SEED_ALPHA = 110          # seeded points are washed out; measured ones solid


class CoverageMap(QWidget):
    """Scatter of one condition group, with click-to-select."""

    point_clicked = Signal(object)   # the IgnitionRecord nearest the click

    def __init__(self, parent=None):
        super().__init__(parent)
        self._records = []
        self._series = []
        self._query_series = None

        self.chart = QChart()
        self.chart.setAnimationOptions(QChart.NoAnimation)   # 1000 pts: no animation
        self.chart.legend().setVisible(True)
        self.chart.legend().setAlignment(Qt.AlignRight)

        self.axis_x = QValueAxis()
        self.axis_x.setTitleText("equivalence ratio φ")
        self.axis_y = QValueAxis()
        self.axis_y.setTitleText("total pressure (Torr)")
        self.chart.addAxis(self.axis_x, Qt.AlignBottom)
        self.chart.addAxis(self.axis_y, Qt.AlignLeft)

        self.view = QChartView(self.chart)
        self.view.setRenderHint(QPainter.Antialiasing)
        self.view.setMinimumHeight(300)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.view)

    # -- population ----------------------------------------------------------
    def set_records(self, records):
        """Redraw for a list of IgnitionRecords (one condition group)."""
        self._clear_series()
        self._records = list(records)
        if not self._records:
            self.chart.setTitle("No records for this fuel / oxidizer.")
            self.axis_x.setRange(0.0, 2.0)
            self.axis_y.setRange(0.0, 800.0)
            return

        energies = [r.energy_mj for r in self._records]
        lo, hi = min(energies), max(energies)
        span = (hi - lo) or 1.0

        # bucket -> (measured_points, seeded_points)
        buckets = {i: ([], []) for i in range(len(_RAMP))}
        for r in self._records:
            idx = min(int((r.energy_mj - lo) / span * len(_RAMP)), len(_RAMP) - 1)
            pt = QPointF(float(r.conditions.get("phi", 0.0)),
                         float(r.conditions.get("total_pressure_torr", 0.0)))
            buckets[idx][0 if r.source == "empirical" else 1].append(pt)

        for idx, (measured, seeded) in buckets.items():
            edge_lo = lo + span * idx / len(_RAMP)
            edge_hi = lo + span * (idx + 1) / len(_RAMP)
            label = f"{edge_lo:.3g}–{edge_hi:.3g} mJ"
            if measured:
                self._add_series(measured, _RAMP[idx], label, seeded=False)
            if seeded:
                self._add_series(seeded, _RAMP[idx], f"{label} (seed)", seeded=True)

        phis = [p.conditions.get("phi", 0.0) for p in self._records]
        press = [p.conditions.get("total_pressure_torr", 0.0) for p in self._records]
        self._set_ranges(phis, press)
        n_meas = sum(1 for r in self._records if r.source == "empirical")
        self.chart.setTitle(f"{len(self._records)} record(s), {n_meas} measured "
                            f"— colour = measured ignition energy")

    def _add_series(self, points, colour, label, *, seeded):
        s = QScatterSeries()
        s.setName(label)
        s.setMarkerSize(11.0 if not seeded else 9.0)
        s.setMarkerShape(QScatterSeries.MarkerShapeCircle if not seeded
                         else QScatterSeries.MarkerShapeRectangle)
        c = QColor(colour)
        if seeded:
            c.setAlpha(_SEED_ALPHA)
        s.setColor(c)
        s.setBorderColor(QColor("#333333"))
        for p in points:
            s.append(p)
        s.clicked.connect(self._on_point_clicked)
        self.chart.addSeries(s)
        s.attachAxis(self.axis_x)
        s.attachAxis(self.axis_y)
        self._series.append(s)

    def _set_ranges(self, phis, press):
        def pad(lo, hi, frac=0.12, floor=0.0):
            if hi == lo:
                margin = max(abs(hi) * frac, 0.1)
            else:
                margin = (hi - lo) * frac
            return max(floor, lo - margin), hi + margin

        x0, x1 = pad(min(phis), max(phis))
        y0, y1 = pad(min(press), max(press))
        self.axis_x.setRange(x0, x1)
        self.axis_y.setRange(y0, y1)

    def _clear_series(self):
        for s in self._series:
            self.chart.removeSeries(s)
        self._series = []
        if self._query_series is not None:
            self.chart.removeSeries(self._query_series)
            self._query_series = None

    # -- query crosshair -----------------------------------------------------
    def set_query_point(self, phi, pressure):
        """Show where the query above is pointing, so 'am I inside my data?'
        is answerable at a glance rather than by reading the provenance string."""
        if self._query_series is not None:
            self.chart.removeSeries(self._query_series)
            self._query_series = None
        if phi is None or pressure is None:
            return
        s = QScatterSeries()
        s.setName("query")
        s.setMarkerSize(18.0)
        s.setMarkerShape(QScatterSeries.MarkerShapeRectangle)
        s.setColor(QColor(0, 0, 0, 0))          # hollow
        s.setBorderColor(QColor("#111111"))
        s.append(QPointF(float(phi), float(pressure)))
        self.chart.addSeries(s)
        s.attachAxis(self.axis_x)
        s.attachAxis(self.axis_y)
        self._query_series = s

    # -- interaction ---------------------------------------------------------
    def _on_point_clicked(self, point):
        """Map a clicked chart point back to its record.

        Nearest-match on (phi, pressure) rather than an index lookup, because
        the points were split across per-bin series and their original order is
        gone by this point."""
        best, best_d = None, None
        for r in self._records:
            dx = float(r.conditions.get("phi", 0.0)) - point.x()
            dy = float(r.conditions.get("total_pressure_torr", 0.0)) - point.y()
            d = dx * dx + dy * dy
            if best_d is None or d < best_d:
                best, best_d = r, d
        if best is not None:
            self.point_clicked.emit(best)
