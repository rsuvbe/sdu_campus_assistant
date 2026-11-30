"""
US28: measure how long the search and the route answers take on the live site,
and record the times.

    python3 tools/measure.py                                   # the production site
    python3 tools/measure.py --base http://127.0.0.1:8000      # a local server
    python3 tools/measure.py --out docs/perf/2026-12-01.md     # where to record them

It comes in as a visitor (no account is needed for search or routes), asks ten
questions and ten routes, the same ones every time, and writes each one's time
as the browser would see it (the whole round trip) beside the server's own time
(the Server-Timing header). The story's bar is three seconds for every answer;
the script exits with 1 when one is slower, so it can be run before a demo.

Only the standard library: it runs from any machine with Python 3.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.cookiejar import CookieJar
from pathlib import Path

LIMIT_MS = 3000
DEFAULT_BASE = "https://sdu-campus-assistant.vercel.app"

SEARCHES = ["D103", "Where is F204?", "library", "labs in Block F", "A1", "nearest restroom to G101",
            "how do I get to Red Hall from D217", "где деканат", "кітапхана қайда", "cafeteria"]
ROUTES = [("F204", None), ("D103", None), ("Library", "G108"), ("E307", "D101"), ("Medcenter", None),
          ("H305", "B114"), ("Red Hall", "D217"), ("G215", None), ("D305", None, True), ("F204", None, True)]


def measure(base: str) -> list[dict]:
    jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", "sdu-campus-measure/1"), ("Accept", "application/json")]
    opener.open(urllib.request.Request(f"{base}/api/auth/guest", data=b"", method="POST"), timeout=30).read()

    def timed(kind: str, label: str, path: str) -> dict:
        started = time.perf_counter()
        try:
            with opener.open(f"{base}{path}", timeout=30) as res:
                body = res.read()
                status, server = res.status, res.headers.get("Server-Timing", "")
        except urllib.error.HTTPError as err:
            body, status, server = err.read(), err.code, err.headers.get("Server-Timing", "")
        total = (time.perf_counter() - started) * 1000
        app_ms = next((float(p.split("=", 1)[1]) for p in server.split(";") if p.startswith("dur=")), None)
        try:
            answer = json.loads(body).get("kind", "")
        except ValueError:
            answer = "not JSON"
        return {"kind": kind, "request": label, "status": status, "answer": answer,
                "total_ms": round(total), "server_ms": round(app_ms) if app_ms is not None else None}

    rows = []
    for q in SEARCHES:
        rows.append(timed("search", q, "/api/search?" + urllib.parse.urlencode({"q": q, "record": 0})))
    for to, frm, *rest in ROUTES:
        params = {"to": to, **({"from": frm} if frm else {}), **({"step_free": 1} if rest else {})}
        label = f"{frm or 'main entrance'} → {to}" + (" (step-free)" if rest else "")
        rows.append(timed("route", label, "/api/route?" + urllib.parse.urlencode(params)))
    return rows


def report(base: str, rows: list[dict]) -> str:
    totals = [r["total_ms"] for r in rows]
    slow = [r for r in rows if r["total_ms"] > LIMIT_MS or r["status"] != 200]
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"# Search and route times — {stamp}", "",
             f"Measured against {base} by `tools/measure.py`: {len(rows)} requests, one after another, as a visitor.",
             "", f"- slowest: {max(totals)} ms, median: {round(statistics.median(totals))} ms, "
                 f"fastest: {min(totals)} ms",
             f"- over {LIMIT_MS} ms or failed: {len(slow)}", "",
             "| # | Kind | Request | Status | Answer | Round trip, ms | On the server, ms |",
             "|---|---|---|---|---|---|---|"]
    for n, r in enumerate(rows, 1):
        lines.append(f"| {n} | {r['kind']} | {r['request']} | {r['status']} | {r['answer']} | "
                     f"{r['total_ms']} | {r['server_ms'] if r['server_ms'] is not None else '–'} |")
    lines.append("")
    lines.append("The first request may include a cold start of the serverless function.")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default=DEFAULT_BASE)
    parser.add_argument("--out", help="also write the table to this Markdown file")
    args = parser.parse_args()
    rows = measure(args.base.rstrip("/"))
    text = report(args.base.rstrip("/"), rows)
    print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    return 1 if any(r["total_ms"] > LIMIT_MS or r["status"] != 200 for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
