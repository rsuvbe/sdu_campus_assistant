"""
The sign-in page's ground: the first floor drawn in fine lines, as a printed plan.

Writes static/img/plan-floor1.svg from the same geometry the map draws
(campus_map.floor_list(), floor 1): the slabs, the halls and every room, outlines
only, no text. The page uses it as a mask, so the lines take the theme's ink.

    python3 tools/build_plan_art.py

Run it again when the plan of floor 1 changes.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "static" / "img" / "plan-floor1.svg"


def main() -> int:
    # the app opens an accounts database on import; a throwaway one will do
    os.environ.setdefault("CAMPUS_USERS_DB", str(Path(tempfile.mkdtemp()) / "users.db"))
    os.environ.pop("CAMPUS_DATABASE_URL", None)
    from app.main import campus_map

    floor = next(f for f in campus_map.floor_list() if f["floor"] == 1)

    def poly(points, cls):
        pts = " ".join(f"{x:.0f},{y:.0f}" for x, y in points)
        return f'<polygon class="{cls}" points="{pts}"/>'

    parts = []
    parts += [poly(a["points"], "s") for a in floor["areas"] if a.get("points")]
    parts += [poly(c["points"], "c") for c in floor["circulation"] if c.get("points")]
    parts += [poly(r["points"], "r") for r in floor["rooms"] if r.get("points")]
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
