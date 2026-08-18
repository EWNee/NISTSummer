"""Reference decoder for config/Automated2L.pnid.json -- VALIDATED, not the real panel.

This is a throwaway prototype kept as ground truth: it renders the P&ID to an
SVG that was visually diffed against the OpnPnID PDF export and matches. Use it
to check the real Qt renderer (gui/) against something known-good, then ignore
it. It deliberately has no Qt/hardware dependency.

    python tests_manual/pnid_render_reference.py out.svg

Schema traps this file exists to document, all of them found the hard way:

1. `rotation` is RADIANS (0, +-pi/2, +-pi/4, 3pi/4, pi) -- not degrees, not
   quarter-turns. Printing it with %d truncates to 0/1/-1/2/3 and looks like
   quarter-turns, which is wrong.
2. `bulge` follows the DXF convention, bulge = tan(theta/4). Every arc in this
   drawing has bulge 1, i.e. a 180-degree semicircle. Two opposing bulge-1 arcs
   between the same pair of points make a full circle (that is how the gas
   inlet and pump bubbles are drawn).
3. Three different edge shapes in one file:
       scene.lines          {"startId","endId","axisLock"}
       symbol.lines         ["a","b"]                       <- a LIST
       scene/symbol.arcs    {"a"/"startId","b"/"endId","bulge"}
4. Symbol-local coordinates must be multiplied by the top-level
   `componentScale` (3) before the rotate-and-translate into scene space.
5. `axisLock` ("H"/"V") and the connection ports are EDITOR CHROME. They are
   the orange H/V marks and dots in the PDF. Do not draw them.
6. `scene.texts` is empty and `snapshot.realPart` is null everywhere. The M/S
   actuator glyphs and the MP/VP/SPT bubble text are NOT in the file -- they
   are derived from `snapshot.categoryName` (see GLYPH below).
7. Only 51 of 59 components carry `tagOffset`; the rest need a fallback.
8. TAG COLLISION -- match component tags to components.yaml by EXACT equality.
   The gas inlet is tagged "V6 (N2)" and the motor valve below it is tagged
   "V6". Only the latter is the relay-backed component. Substring matching
   binds the wrong item and makes the panel actuate the wrong valve.

y increases downward (screen convention), so no axis flip is needed.
"""

import json
import math
import os
import sys

# categoryName -> glyph drawn in the actuator box / bubble, since the JSON
# carries no text. Categories NOT listed here are passive plumbing (Gas Inlet,
# Screw Valve/BV, Check Valve, Needle Valve, HF Scrubber) and get no glyph.
GLYPH = {
    "Motor 2-Way Valve": "M",
    "Solenoid 2-Way Valve": "S",
    "Solenoid 3-Way Valve": "S",
    "Mixing Pump": "MP",
    "Vacuum Pump": "VP",
    "SPT": "SPT",
}

# The 23 components that are relay-backed in config/components.yaml, by
# category. This is an exact 1:1 cover of the actuators in that file:
# 16 motor + 3 solenoid-2way + 2 solenoid-3way + 2 pumps == 23.
ACTUATOR_CATEGORIES = {
    "Motor 2-Way Valve",
    "Solenoid 2-Way Valve",
    "Solenoid 3-Way Valve",
    "Mixing Pump",
    "Vacuum Pump",
}

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_JSON = os.path.join(HERE, os.pardir, "config", "Automated2L.pnid.json")


def arc_path(x1, y1, x2, y2, bulge):
    """DXF bulge arc -> SVG path. bulge = tan(theta/4)."""
    theta = 4 * math.atan(bulge)
    chord = math.hypot(x2 - x1, y2 - y1)
    if chord == 0 or theta == 0:
        return None
    r = abs(chord / (2 * math.sin(theta / 2)))
    large = 1 if abs(theta) > math.pi else 0
    sweep = 1 if bulge > 0 else 0
    return f"M {x1:.2f} {y1:.2f} A {r:.2f} {r:.2f} 0 {large} {sweep} {x2:.2f} {y2:.2f}"


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def render(doc):
    scene = doc["scene"]
    scale = doc["componentScale"]
    pts = {p["id"]: (p["x"], p["y"]) for p in scene["points"]}
    out = []

    def stroke(d):
        return f'<path d="{d}" fill="none" stroke="#222" stroke-width="3"/>'

    for ln in scene["lines"]:
        (x1, y1), (x2, y2) = pts[ln["startId"]], pts[ln["endId"]]
        out.append(stroke(f"M {x1} {y1} L {x2} {y2}"))
    for a in scene["arcs"]:
        (x1, y1), (x2, y2) = pts[a["startId"]], pts[a["endId"]]
        d = arc_path(x1, y1, x2, y2, a["bulge"])
        if d:
            out.append(stroke(d))

    for comp in doc["scene"]["components"]:
        ox, oy = comp["position"]["x"], comp["position"]["y"]
        rot = comp["rotation"]                      # RADIANS -- trap 1
        sym = comp["snapshot"]["symbol"]
        cos_r, sin_r = math.cos(rot), math.sin(rot)

        def to_scene(pt):
            x, y = pt["x"] * scale, pt["y"] * scale   # componentScale -- trap 4
            return ox + x * cos_r - y * sin_r, oy + x * sin_r + y * cos_r

        local = {k: to_scene(v) for k, v in sym["points"].items()}
        for ln in sym["lines"]:
            a, b = (ln[0], ln[1]) if isinstance(ln, list) else (ln["a"], ln["b"])
            (x1, y1), (x2, y2) = local[a], local[b]
            out.append(stroke(f"M {x1:.2f} {y1:.2f} L {x2:.2f} {y2:.2f}"))
        for a in sym["arcs"]:
            (x1, y1), (x2, y2) = local[a["a"]], local[a["b"]]
            d = arc_path(x1, y1, x2, y2, a["bulge"])
            if d:
                out.append(stroke(d))

        glyph = GLYPH.get(comp["snapshot"]["categoryName"])
        if glyph:
            out.append(
                f'<text x="{ox:.1f}" y="{oy + 7:.1f}" font-size="20" fill="#222" '
                f'text-anchor="middle" font-family="sans-serif">{glyph}</text>'
            )
        if comp["tag"]:
            off = comp.get("tagOffset") or {"x": 0, "y": -32}   # trap 7
            out.append(
                f'<text x="{ox + off["x"]:.1f}" y="{oy + off["y"] - 6:.1f}" font-size="22" '
                f'fill="#1a5fb4" text-anchor="middle" font-family="sans-serif">{comp["tag"]}</text>'
            )

    xs = [p[0] for p in pts.values()]
    ys = [p[1] for p in pts.values()]
    pad = 140
    x0, y0 = min(xs) - pad, min(ys) - pad
    w, h = max(xs) + pad - x0, max(ys) + pad - y0
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0} {y0} {w} {h}" '
        f'width="{int(w)}" height="{int(h)}">'
        f'<rect x="{x0}" y="{y0}" width="{w}" height="{h}" fill="white"/>'
        + "".join(out)
        + "</svg>"
    )


def main():
    doc = load(DEFAULT_JSON)
    dest = sys.argv[1] if len(sys.argv) > 1 else "pnid_reference.svg"
    with open(dest, "w", encoding="utf-8") as fh:
        fh.write(render(doc))
    comps = doc["scene"]["components"]
    actuators = [c["tag"] for c in comps
                 if c["snapshot"]["categoryName"] in ACTUATOR_CATEGORIES]
    print(f"wrote {dest}")
    print(f"  {len(doc['scene']['lines'])} lines, {len(doc['scene']['arcs'])} arcs, "
          f"{len(comps)} components")
    print(f"  {len(actuators)} relay-backed actuators: {' '.join(sorted(actuators))}")


if __name__ == "__main__":
    main()
