"""
The sign-in page's ground: the first floor drawn in fine lines, as a printed plan.

Writes static/img/plan-floor1.svg from the same geometry the map draws
(campus_map.floor_list(), floor 1): the slabs, the halls and every room, outlines
only, no text. The page uses it as a mask, so the lines take the theme's ink.

    python3 tools/build_plan_art.py

Run it again when the plan of floor 1 changes.
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "static" / "img" / "plan-floor1.svg"


def square(points):
    """A four-cornered shape set a few degrees off (the wings' rows of rooms, their
    tapering halls, as traced from the evacuation sheets) is turned back and drawn as
    a true rectangle: in fine lines on their own, those small tilts read as a crooked
    drawing. Anything else (the round halls, the angled lobbies) is left as it is."""
    if len(points) != 4:
        return points
    (ax, ay), (bx, by) = max(zip(points, points[1:] + points[:1]),
                             key=lambda e: math.dist(e[0], e[1]))
    tilt = math.degrees(math.atan2(by - ay, bx - ax))
    tilt = (tilt + 45) % 90 - 45              # the tilt from the nearest axis
    if abs(tilt) > 12:
        return points
    cx = sum(x for x, _ in points) / 4
    cy = sum(y for _, y in points) / 4
    t = math.radians(-tilt)
    turned = [(cx + (x - cx) * math.cos(t) - (y - cy) * math.sin(t),
               cy + (x - cx) * math.sin(t) + (y - cy) * math.cos(t)) for x, y in points]
    xs = sorted(x for x, _ in turned)
    ys = sorted(y for _, y in turned)
    # the middle of the two lowest and two highest: a tapering hall becomes its mean width
    x0, x1 = (xs[0] + xs[1]) / 2, (xs[2] + xs[3]) / 2
    y0, y1 = (ys[0] + ys[1]) / 2, (ys[2] + ys[3]) / 2
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def snapper(values, near=10.0):
    """Values within `near` of each other, in a chain, become their mean."""
    values = sorted(set(values))
    groups, home = [[values[0]]], {}
    for v in values[1:]:
        (groups[-1] if v - groups[-1][-1] <= near else groups.append([v]) or groups[-1]).append(v)
    for g in groups:
        for v in g:
            home[v] = sum(g) / len(g)
    return lambda v: home[v]


def main() -> int:
    # the app opens an accounts database on import; a throwaway one will do
    os.environ.setdefault("CAMPUS_USERS_DB", str(Path(tempfile.mkdtemp()) / "users.db"))
    os.environ.pop("CAMPUS_DATABASE_URL", None)
    from app.main import campus_map

    floor = next(f for f in campus_map.floor_list() if f["floor"] == 1)

    shapes = [(square(a["points"]), "s") for a in floor["areas"] if a.get("points")]
    shapes += [(square(c["points"]), "c") for c in floor["circulation"] if c.get("points")]
    shapes += [(square(r["points"]), "r") for r in floor["rooms"] if r.get("points")]

    # squared one by one, a row's rooms sit a few units apart: edges that near each other
    # become one line, so a row lines up and two outlines that almost meet are drawn once
    rects = [pts for pts, _ in shapes if len(pts) == 4 and pts[0][1] == pts[1][1]]
    snap_x = snapper([x for pts in rects for x, _ in pts])
    snap_y = snapper([y for pts in rects for _, y in pts])

    def poly(points, cls):
        if any(points is r for r in rects):
            points = [(snap_x(x), snap_y(y)) for x, y in points]
        pts = " ".join(f"{x:.0f},{y:.0f}" for x, y in points)
        return f'<polygon class="{cls}" points="{pts}"/>'

    parts = [poly(pts, cls) for pts, cls in shapes]
    # the frame is the drawing's own extent, with a little air: nothing empty to position round
    xs = [x for shape in floor["areas"] + floor["circulation"] + floor["rooms"] for x, _ in shape.get("points") or []]
    ys = [y for shape in floor["areas"] + floor["circulation"] + floor["rooms"] for _, y in shape.get("points") or []]
    pad = 20
    x0, y0, x1, y1 = min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0:.0f} {y0:.0f} {x1 - x0:.0f} {y1 - y0:.0f}">'
        "<style>polygon{fill:none;stroke:#000;vector-effect:non-scaling-stroke;stroke-linejoin:round}"
        ".s{stroke-width:1.6}.c{stroke-width:1;stroke-dasharray:6 5}.r{stroke-width:1}</style>"
        + "".join(parts) + "</svg>\n"
    )
    OUT.write_text(svg, encoding="utf-8")
    print(f"{OUT.relative_to(ROOT)}: {len(parts)} shapes, {len(svg) // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
