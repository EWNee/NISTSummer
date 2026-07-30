"""Visualising the 5-D ignition-energy data: 4 condition axes + the energy itself.

WHY SMALL MULTIPLES AND NOT 3-D
-------------------------------
The data is a factorial LATTICE, not a point cloud, and lattices visualise
better as small multiples than as a rotatable 3-D scatter:

  * no occlusion   -- in 3-D, points hide each other and no rotation shows all
                      of them at once
  * no depth guessing -- judging "which of these is further along P" in a
                      projection is unreliable; aligned 2-D position isn't
  * no interaction needed -- a facet grid is readable the instant it's drawn

So phi (x) and pressure (y) get real position, XO2 and XH2O get one panel each
per level, and the energy gets colour. Every measured point is visible
simultaneously and every panel shares one colour scale, which is what makes
values comparable ACROSS panels rather than only within one.

The 3-D view is kept as a secondary mode: it shows the whole space as one object,
which is better for a quick gestalt or a presentation slide, and it comes into
its own if XO2/XH2O are ever swept densely enough that faceting runs out of room.

COLOUR IS LOGARITHMIC
---------------------
MIE spans orders of magnitude (a hydrocarbon at ~0.3 mJ against a fluorinated
fuel at ~30 mJ, then derived fuels multiplying that again). On a linear ramp
everything below the maximum collapses into one colour. Log scale is what makes
the structure visible at all.

Colour also only resolves 5-8 levels by eye, so it shows STRUCTURE AND GAPS --
it is not readable as a value. Clicking a marker reports the number.

BACKGROUND VS MARKERS
---------------------
Each panel draws the MODEL as a smooth background (what the program will hand
you at any condition) with the actual RECORDS as markers on top (where data
exists). The eye then separates measured from inferred without consulting a
legend, which is the distinction that matters when deciding whether to trust a
setpoint.
"""

from __future__ import annotations

import math

import matplotlib
matplotlib.use("QtAgg")     # noqa: E402  -- must precede the backend import

from matplotlib.backends.backend_qtagg import (           # noqa: E402
    FigureCanvasQTAgg as FigureCanvas,
    NavigationToolbar2QT as NavigationToolbar,
)
from matplotlib.colors import LogNorm, Normalize          # noqa: E402
from matplotlib.figure import Figure                      # noqa: E402
from PySide6.QtCore import Signal                         # noqa: E402
from PySide6.QtWidgets import (                           # noqa: E402
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core import mie_model
from gui import theme

# Background resolution per axis. Gouraud shading interpolates between mesh
# points, so the field looks smooth well below the resolution you'd need for
# flat shading -- and every extra row costs a full column of model evaluations
# on each panel, which is what redraw latency is made of.
_MESH = 32
_CMAP = "viridis"

# Coverage mode: green where a measurement is close, red where the nearest one
# is far. RdYlGn reversed puts 0 (covered) at green and 1 (untested) at red.
_COVERAGE_CMAP = "RdYlGn_r"
# Normalised (phi, P) distance at which a point counts as fully untested. ~0.35
# of the axis range is roughly one grid cell, so a node's own cell reads green
# and the middle of an empty region reads red.
_COVERAGE_FULL_RED = 0.35


class MieSurfaceView(QWidget):
    """Faceted phi-vs-P heatmaps (or a 3-D scatter) for one fuel."""

    record_clicked = Signal(object)      # the IgnitionRecord nearest a click

    def __init__(self, table, log_fn=None, parent=None):
        super().__init__(parent)
        self._table = table
        self._log = log_fn or (lambda m: None)
        self._fuel = None
        self._picks = []                 # (artist, record) for click resolution
        self._zoomable = []              # data axes only -- never the colour bar

        # A plain QWidget defaults to Preferred, which means the enclosing
        # layout hands it its size HINT and gives the leftover space to nobody.
        # The figure should soak up whatever the tab has spare.
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("View:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Facets (φ × P per XO₂/XH₂O)", "3-D scatter"])
        self.mode_combo.currentIndexChanged.connect(self.redraw)
        controls.addWidget(self.mode_combo)

        # Colour mode. "Energy" answers "how much?"; "Coverage" answers "what
        # still needs measuring?" -- the same panels, recoloured green where
        # data exists and red where it doesn't, with the planned-but-untested
        # nodes drawn in. Two questions, one layout.
        controls.addWidget(QLabel("Colour:"))
        self.colour_combo = QComboBox()
        self.colour_combo.addItems(["Ignition energy", "Test coverage (green/red)"])
        self.colour_combo.currentIndexChanged.connect(self.redraw)
        controls.addWidget(self.colour_combo)

        self.compare_check = QCheckBox("Side-by-side with reference")
        self.compare_check.setToolTip(
            "For a derived fuel, draw its reference gas alongside on the same "
            "colour scale — the inherited shape and the scaling become obvious.")
        self.compare_check.toggled.connect(self.redraw)
        controls.addWidget(self.compare_check)

        self.model_check = QCheckBox("Model background")
        self.model_check.setChecked(True)
        self.model_check.setToolTip("Draw the fitted surface behind the measured "
                                    "points. Uncheck to see only real data.")
        self.model_check.toggled.connect(self.redraw)
        controls.addWidget(self.model_check)

        self.factors_check = QCheckBox("Apply safety factors")
        self.factors_check.setToolTip(
            "Show the energy that would actually be delivered (measured × the "
            "factors) rather than the raw estimate.")
        self.factors_check.toggled.connect(self.redraw)
        controls.addWidget(self.factors_check)
        controls.addStretch(1)

        self.reset_btn = QPushButton("Reset zoom")
        self.reset_btn.setToolTip("Refit the axes to the data.")
        self.reset_btn.clicked.connect(self.reset_zoom)
        controls.addWidget(self.reset_btn)
        root.addLayout(controls)

        self.figure = Figure(figsize=(9, 6), layout="constrained")
        self.canvas = FigureCanvas(self.figure)
        # FigureCanvasQTAgg ships with a PREFERRED vertical policy, so left
        # alone it always takes its size hint and never grows -- which is why
        # the plot sat at a fixed small height no matter what stretch factors
        # the enclosing layouts used. Expanding is what actually lets it fill
        # the tab; the minimum below is just a floor for small windows.
        self.canvas.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.canvas.setMinimumHeight(300)
        self.canvas.mpl_connect("pick_event", self._on_pick)
        self.canvas.mpl_connect("scroll_event", self._on_scroll)
        root.addWidget(NavigationToolbar(self.canvas, self))
        root.addWidget(self.canvas, stretch=1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"color: {theme.hint()};")
        root.addWidget(self.status)

    # -- public --------------------------------------------------------------
    def set_fuel(self, fuel):
        self._fuel = fuel
        self.redraw()

    def redraw(self, *_):
        self.figure.clear()
        # Constrained layout must be OFF for the 3-D view. It re-fits the axes
        # to their tight bounding box on every draw, and a 3-D axes' bbox
        # changes as it rotates -- so the plot and colour bar visibly slide
        # around the window while you drag. Facets want it on; 3-D positions
        # its axes explicitly instead. Set per redraw, since the mode changes.
        self.figure.set_layout_engine(
            "none" if self.mode_combo.currentIndex() == 1 else "constrained")
        self._picks = []
        self._zoomable = []
        fuel = self._fuel
        if not fuel:
            self._message("Select a fuel.")
            return

        records = [r for r in self._table.records
                   if r.conditions.get("fuel") == fuel]
        is_ref = self._table.is_reference(fuel)
        reference = None if is_ref else self._table.reference_for(fuel)
        self.compare_check.setEnabled(bool(reference))

        if not records:
            self._message(f"No records for {fuel} yet.\n"
                          f"{'This is a reference fuel — run the factorial sweep.' if is_ref else ''}")
            return

        try:
            if self.mode_combo.currentIndex() == 1:
                self._draw_3d(fuel, records)
            else:
                self._draw_facets(fuel, records, reference)
        except Exception as e:                     # a plot must never take the tab down
            self._message(f"Could not draw: {e}")
            self._log(f"MIE surface draw failed: {e}")
            return
        self.canvas.draw_idle()

    def _message(self, text):
        self.figure.set_layout_engine("constrained")
        ax = self.figure.add_subplot(111)
        ax.axis("off")
        ax.text(0.5, 0.5, text, ha="center", va="center", color="gray", wrap=True)
        # Clear the caption too -- leaving the previous fuel's summary under an
        # empty plot is worse than saying nothing.
        self.status.setText(text.replace("\n", " ").strip())
        self.canvas.draw_idle()

    # -- coverage mode -------------------------------------------------------
    def _coverage_mode(self):
        return self.colour_combo.currentIndex() == 1

    def _plan_for(self, fuel):
        """The conditions this fuel is supposed to be tested at.

        A reference fuel's target is the full factorial grid. A derived fuel's
        is the 16-corner anchor set -- the 1-anchor plan is trivially satisfied
        the moment it has any record, so showing it would always read 'done'
        and answer nothing."""
        if self._table.is_reference(fuel):
            return self._table.reference_plan(), "full factorial sweep"
        return self._table.anchor_plan(16), "16-anchor characterisation"

    def _coverage_grid(self, records, phis, pressures, phi_span, p_span):
        """0 (green, measured here) .. 1 (red, nothing nearby) per mesh point.

        Distance is measured only against records IN THIS SLICE: a measurement
        at a different XO2 says nothing about whether this one has been run."""
        if not records:
            return [[1.0] * len(phis) for _ in pressures]
        pts = [(float(r.conditions.get("phi", 0.0)),
                float(r.conditions.get("total_pressure_torr", 0.0))) for r in records]
        grid = []
        for p in pressures:
            row = []
            for phi in phis:
                d = min(math.hypot((phi - rp) / phi_span, (p - rq) / p_span)
                        for rp, rq in pts)
                row.append(min(d / _COVERAGE_FULL_RED, 1.0))
            grid.append(row)
        return grid

    # -- facets --------------------------------------------------------------
    def _slice_levels(self):
        """The (XO2, XH2O) levels to facet over, from the grid axes if defined
        and from the data otherwise -- a fuel measured off-grid still plots."""
        grid = self._table.grid_axes or {}
        o2 = sorted(float(v) for v in grid.get("x_o2_ox", []) or [])
        h2o = sorted(float(v) for v in grid.get("x_h2o_ox", []) or [])
        if not o2:
            o2 = sorted({float(r.conditions.get("x_o2_ox", 0.0))
                         for r in self._table.records})
        if not h2o:
            h2o = sorted({float(r.conditions.get("x_h2o_ox", 0.0))
                          for r in self._table.records})
        return o2 or [0.21], h2o or [0.0]

    def _axis_range(self, axis, records, fallback):
        grid = self._table.grid_axes or {}
        levels = [float(v) for v in grid.get(axis, []) or []]
        values = [float(r.conditions.get(axis, 0.0)) for r in records] + levels
        if not values:
            return fallback
        lo, hi = min(values), max(values)
        if lo == hi:
            pad = max(abs(lo) * 0.1, 0.05)
            return lo - pad, hi + pad
        margin = (hi - lo) * 0.05
        return lo - margin, hi + margin

    def _draw_facets(self, fuel, records, reference):
        compare = bool(reference) and self.compare_check.isChecked()
        fuels = [fuel] + ([reference] if compare else [])
        o2_levels, h2o_levels = self._slice_levels()

        all_records = {f: [r for r in self._table.records
                           if r.conditions.get("fuel") == f] for f in fuels}
        phi_lo, phi_hi = self._axis_range(
            "phi", sum(all_records.values(), []), (0.5, 1.5))
        p_lo, p_hi = self._axis_range(
            "total_pressure_torr", sum(all_records.values(), []), (300.0, 800.0))

        phis = [phi_lo + (phi_hi - phi_lo) * i / (_MESH - 1) for i in range(_MESH)]
        pressures = [p_lo + (p_hi - p_lo) * i / (_MESH - 1) for i in range(_MESH)]
        apply_factors = self.factors_check.isChecked()
        show_model = self.model_check.isChecked()

        coverage = self._coverage_mode()
        phi_span = (phi_hi - phi_lo) or 1.0
        p_span = (p_hi - p_lo) or 1.0

        # One shared colour scale across every panel AND both fuels -- that is
        # what makes the comparison meaningful rather than two pretty pictures.
        surfaces, values = {}, []
        for f in fuels:
            for o2 in o2_levels:
                for h2o in h2o_levels:
                    if coverage:
                        here = [r for r in all_records[f]
                                if abs(float(r.conditions.get("x_o2_ox", 0.0)) - o2) < 1e-6
                                and abs(float(r.conditions.get("x_h2o_ox", 0.0)) - h2o) < 1e-6]
                        grid = self._coverage_grid(here, phis, pressures,
                                                   phi_span, p_span)
                    elif show_model:
                        grid, _ = self._table.surface(
                            f, phis, pressures, x_o2_ox=o2, x_h2o_ox=h2o,
                            apply_factors=apply_factors)
                        if grid:
                            values.extend(v for row in grid for v in row if v > 0)
                    else:
                        grid = None
                    surfaces[(f, o2, h2o)] = grid
            factor = self._table.total_factor_for(f) if apply_factors else 1.0
            values.extend(r.energy_mj * factor for r in all_records[f] if r.energy_mj > 0)

        if coverage:
            norm = Normalize(vmin=0.0, vmax=1.0)
            cmap = _COVERAGE_CMAP
        else:
            if not values:
                self._message("Nothing to plot.")
                return
            norm = LogNorm(vmin=min(values), vmax=max(values)) if min(values) > 0 \
                else Normalize(vmin=min(values), vmax=max(values))
            cmap = _CMAP

        nrows = len(o2_levels)
        ncols = len(h2o_levels) * len(fuels)
        axes = self.figure.subplots(nrows, ncols, squeeze=False,
                                    sharex=True, sharey=True)
        self._zoomable = list(axes.ravel())
        mesh = None
        for ri, o2 in enumerate(o2_levels):
            for ci, h2o in enumerate(h2o_levels):
                for fi, f in enumerate(fuels):
                    ax = axes[ri][ci * len(fuels) + fi]
                    mesh = self._draw_panel(ax, f, o2, h2o, phis, pressures,
                                            surfaces[(f, o2, h2o)],
                                            all_records[f], norm, cmap,
                                            apply_factors, coverage) or mesh
                    title = f"XO₂ {o2:g}, XH₂O {h2o:g}"
                    if compare:
                        title = f"{f}\n{title}"
                    ax.set_title(title, fontsize=9)
                    if ri == nrows - 1:
                        ax.set_xlabel("φ")
                    if ci == 0 and fi == 0:
                        ax.set_ylabel("P total (Torr)")

        unit = "mJ delivered" if apply_factors else "mJ measured"
        if mesh is not None:
            label = ("test coverage  (green = measured here, red = untested)"
                     if coverage else f"ignition energy ({unit}, log scale)")
            self.figure.colorbar(mesh, ax=axes.ravel().tolist(), label=label)
        self.figure.suptitle(
            f"{fuel}" + (f"  vs its reference {reference}" if compare else ""),
            fontsize=11)

        role = "reference" if self._table.is_reference(fuel) else f"derived from {reference}"
        if coverage:
            plan, plan_name = self._plan_for(fuel)
            missing = self._table.missing_conditions(fuel, plan)
            self.status.setText(
                f"{fuel} — {role}. Coverage against the {plan_name}: "
                f"{len(plan) - len(missing)} of {len(plan)} conditions done, "
                f"{len(missing)} outstanding. Green rings are measured, "
                f"red crosses still need running.")
        else:
            n_meas = sum(1 for r in records if r.source == "empirical")
            self.status.setText(
                f"{fuel} — {role}. {len(records)} record(s), {n_meas} measured. "
                f"Circles are real data; the smooth field behind them is the model. "
                f"Colour is logarithmic; click a marker for its value.")

    def _draw_panel(self, ax, fuel, o2, h2o, phis, pressures, grid, records,
                    norm, cmap, apply_factors, coverage):
        mesh = None
        if grid:
            mesh = ax.pcolormesh(phis, pressures, grid, norm=norm, cmap=cmap,
                                 shading="gouraud")
        here = [r for r in records
                if abs(float(r.conditions.get("x_o2_ox", 0.0)) - o2) < 1e-6
                and abs(float(r.conditions.get("x_h2o_ox", 0.0)) - h2o) < 1e-6]

        if coverage:
            self._draw_coverage_markers(ax, fuel, o2, h2o, here)
            ax.tick_params(labelsize=8)
            return mesh

        factor = self._table.total_factor_for(fuel) if apply_factors else 1.0
        for rec in here:
            # Measured points are filled circles, seeded ones hollow squares --
            # provenance is worth a glance without reading the table.
            filled = rec.source == "empirical"
            art = ax.scatter(
                [rec.conditions.get("phi", 0.0)],
                [rec.conditions.get("total_pressure_torr", 0.0)],
                c=[rec.energy_mj * factor], norm=norm, cmap=cmap,
                s=110 if filled else 90,
                marker="o" if filled else "s",
                edgecolors="black", linewidths=1.4 if filled else 0.9,
                zorder=3, picker=6)
            self._picks.append((art, rec))
        ax.tick_params(labelsize=8)
        return mesh

    def _draw_coverage_markers(self, ax, fuel, o2, h2o, here):
        """Green rings where a record exists, red crosses where the test plan
        says one should and doesn't -- the plan as a checklist on the map."""
        plan, _name = self._plan_for(fuel)
        missing = self._table.missing_conditions(fuel, plan)

        def in_slice(c):
            return (abs(float(c.get("x_o2_ox", 0.0)) - o2) < 1e-6
                    and abs(float(c.get("x_h2o_ox", 0.0)) - h2o) < 1e-6)

        todo = [c for c in missing if in_slice(c)]
        if todo:
            ax.scatter([c["phi"] for c in todo],
                       [c["total_pressure_torr"] for c in todo],
                       marker="X", s=120, c="#b3141c", edgecolors="black",
                       linewidths=0.8, zorder=4)
        for rec in here:
            art = ax.scatter(
                [rec.conditions.get("phi", 0.0)],
                [rec.conditions.get("total_pressure_torr", 0.0)],
                marker="o", s=120, facecolors="none",
                edgecolors="#1a7a32", linewidths=2.2, zorder=5, picker=6)
            self._picks.append((art, rec))

    # -- 3-D -----------------------------------------------------------------
    def _draw_3d(self, fuel, records):
        """Secondary view: the whole space as one object.

        Honest about its limits -- points occlude each other and depth is hard
        to judge -- but good for a gestalt and for presentations."""
        # Fixed rectangles, not add_subplot/colorbar(ax=...): both of those let
        # the colour bar steal space from a 3-D axes whose extent changes with
        # every rotation, which is what made the plot drift across the window.
        # Explicit rects mean nothing moves while you drag.
        ax = self.figure.add_axes((0.02, 0.03, 0.80, 0.90), projection="3d")
        self._zoomable = [ax]
        apply_factors = self.factors_check.isChecked()

        if self._coverage_mode():
            self._draw_3d_coverage(ax, fuel, records)
            return

        factor = self._table.total_factor_for(fuel) if apply_factors else 1.0

        xs = [r.conditions.get("phi", 0.0) for r in records]
        ys = [r.conditions.get("total_pressure_torr", 0.0) for r in records]
        zs = [r.conditions.get("x_o2_ox", 0.0) for r in records]
        cs = [r.energy_mj * factor for r in records]
        # The 4th input axis has no position left, so it goes to marker size --
        # a weak channel, which is exactly why facets are the primary view.
        h2o = [r.conditions.get("x_h2o_ox", 0.0) for r in records]
        h_lo, h_hi = (min(h2o), max(h2o)) if h2o else (0.0, 1.0)
        span = (h_hi - h_lo) or 1.0
        sizes = [40 + 160 * (v - h_lo) / span for v in h2o]

        norm = LogNorm(vmin=min(cs), vmax=max(cs)) if cs and min(cs) > 0 else None
        sc = ax.scatter(xs, ys, zs, c=cs, s=sizes, norm=norm, cmap=_CMAP,
                        edgecolors="black", linewidths=0.5, depthshade=False)
        ax.set_xlabel("φ")
        ax.set_ylabel("P total (Torr)")
        ax.set_zlabel("XO₂")
        unit = "mJ delivered" if apply_factors else "mJ measured"
        cax = self.figure.add_axes((0.86, 0.15, 0.03, 0.70))
        self.figure.colorbar(sc, cax=cax, label=f"ignition energy ({unit}, log)")
        ax.set_title(f"{fuel} — 3-D view", fontsize=11)
        self.status.setText(
            f"{fuel}: {len(records)} record(s). Marker size is XH₂O "
            f"({h_lo:g}–{h_hi:g}). Drag to rotate, scroll to zoom. "
            f"Points can hide each other — use the facet view to read values.")

    def _draw_3d_coverage(self, ax, fuel, records):
        """The test plan in 3-D: green where measured, red where outstanding.

        Occlusion hurts more here than in the energy view -- a red node hidden
        behind a green one reads as 'done' -- so the caption gives the counts
        and points at the facet view for anything you intend to act on."""
        plan, plan_name = self._plan_for(fuel)
        missing = self._table.missing_conditions(fuel, plan)
        missing_keys = {(round(c["phi"], 6), round(c["total_pressure_torr"], 6),
                         round(c["x_o2_ox"], 6), round(c["x_h2o_ox"], 6))
                        for c in missing}

        def split(conds):
            done, todo = [], []
            for c in conds:
                key = (round(c["phi"], 6), round(c["total_pressure_torr"], 6),
                       round(c["x_o2_ox"], 6), round(c["x_h2o_ox"], 6))
                (todo if key in missing_keys else done).append(c)
            return done, todo

        done, todo = split(plan)
        # Records off the plan still count as data worth seeing.
        extra = [r.conditions for r in records
                 if (round(float(r.conditions.get("phi", 0)), 6),
                     round(float(r.conditions.get("total_pressure_torr", 0)), 6),
                     round(float(r.conditions.get("x_o2_ox", 0)), 6),
                     round(float(r.conditions.get("x_h2o_ox", 0)), 6))
                 not in {(round(c["phi"], 6), round(c["total_pressure_torr"], 6),
                          round(c["x_o2_ox"], 6), round(c["x_h2o_ox"], 6))
                         for c in plan}]

        for conds, colour, marker, label in (
                (done + extra, "#1a7a32", "o", "measured"),
                (todo, "#b3141c", "X", "outstanding")):
            if not conds:
                continue
            ax.scatter([c["phi"] for c in conds],
                       [c["total_pressure_torr"] for c in conds],
                       [c["x_o2_ox"] for c in conds],
                       c=colour, marker=marker, s=70, edgecolors="black",
                       linewidths=0.5, depthshade=False, label=label)
        ax.set_xlabel("φ")
        ax.set_ylabel("P total (Torr)")
        ax.set_zlabel("XO₂")
        ax.legend(loc="upper left", fontsize=8)
        ax.set_title(f"{fuel} — test coverage", fontsize=11)
        self.status.setText(
            f"{fuel}: {len(plan) - len(missing)} of {len(plan)} "
            f"{plan_name} conditions done, {len(missing)} outstanding. "
            f"XH₂O is not shown here — points at different water fractions "
            f"overlap, so use the facet view to see which ones.")

    # -- interaction ---------------------------------------------------------
    def _on_pick(self, event):
        for artist, rec in self._picks:
            if artist is event.artist:
                self.record_clicked.emit(rec)
                return

    def _on_scroll(self, event):
        """Mouse-wheel zoom.

        Two behaviours, because the two views mean different things by "zoom":

        2-D facets  -- rescale x/y about the CURSOR, so the point under the
                       pointer stays put and you can zoom into a region. The
                       panels share axes, so every facet zooms together, which
                       is what keeps them comparable.
        3-D         -- shrink the data box about its centre on all three axes.
                       There is no meaningful cursor anchor in a projection, and
                       scaling the limits is what reads as moving closer.

        The colour bar is excluded: it has axes too, and zooming it would just
        clip the legend."""
        ax = event.inaxes
        if ax is None or ax not in self._zoomable:
            return
        if event.button == "up":
            scale = 1 / 1.2
        elif event.button == "down":
            scale = 1.2
        else:
            return

        if hasattr(ax, "get_zlim3d"):
            for get, set_ in ((ax.get_xlim3d, ax.set_xlim3d),
                              (ax.get_ylim3d, ax.set_ylim3d),
                              (ax.get_zlim3d, ax.set_zlim3d)):
                lo, hi = get()
                mid, half = (lo + hi) / 2.0, (hi - lo) / 2.0 * scale
                set_(mid - half, mid + half)
        else:
            x, y = event.xdata, event.ydata
            if x is None or y is None:
                return
            for get, set_, cursor in ((ax.get_xlim, ax.set_xlim, x),
                                      (ax.get_ylim, ax.set_ylim, y)):
                lo, hi = get()
                span = hi - lo
                if not span:
                    continue
                frac = (cursor - lo) / span         # keep this point fixed
                new = span * scale
                set_(cursor - new * frac, cursor + new * (1 - frac))
        self.canvas.draw_idle()

    def reset_zoom(self):
        """Back to the auto-fitted extents (the toolbar's Home does this for
        2-D; 3-D limits are set by us, so it needs an explicit redraw)."""
        self.redraw()
