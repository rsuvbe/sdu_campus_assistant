"""
US27: the wrong-location reports the administrators handed to the developer —
the ones their form can't fix, such as a room shown on the wrong floor.

    python3 tools/reports.py                     # the local accounts database
    npx vercel env run -e production -- python3 tools/reports.py
                                                 # the live site's (its DATABASE_URL)
    ... tools/reports.py --all                   # every open report, not only those

Each line: when it was sent, what it is about (room or service), what the
reporter wrote, and who handed it over. Fix the place in data/campus.sql, rebuild
with tools/build_db.py, deploy, then the administrator marks the report done.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.auth import UserStore, database_url, default_db_path  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true", help="every open report, not only the developer's")
    args = ap.parse_args()
    store = UserStore(default_db_path(ROOT), database_url())
    rows = store.reports() if args.all else store.reports(developer=True)
    where = "the live database" if store.backend == "postgres" else f"{store.path}"
    what = "open reports" if args.all else "open reports handed to the developer"
    print(f"{len(rows)} {what} in {where}")
    for r in rows:
        handed = f"  → developer {r['developer_at'][:16]} by {r['developer_by'] or '—'}" if r["developer_at"] else ""
        print(f"\n#{r['report_id']}  {r['kind']} {r['target_id']} ({r['label']})"
              f"  sent {r['created_at'][:16]} by {r['reported_by'] or 'a visitor'}{handed}")
        print(f"    {r['comment']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
