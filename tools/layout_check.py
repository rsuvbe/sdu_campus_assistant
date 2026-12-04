"""
The layout check: every page of the site, in the three browser engines people
use (Chromium for Chrome/Edge/Android, WebKit for Safari/iPhone, Gecko for
Firefox), at phone, tablet and desktop widths, in English, Russian and Kazakh,
looking for the things a person would see as a broken page:

    page-scrolls-sideways   the page is wider than the window
    off-screen              a part sticks out of the window and nothing scrolls it
    overlap                 two blocks laid out side by side or one under another cover each other
    covered                 a button, link or field is under something else and can't be pressed
    text-spills             text runs out of its box (a button, a label, a heading)
    text-cut                text is cut short with "…" (a warning: some are meant)
    small-input             a field with text under 16px on a phone: Safari zooms the page in on it
    small-target            something to tap smaller than 24 x 24 on a phone (a warning)
    console                 an error in the browser console (a script, the Content-Security-Policy)

    pip install -r requirements-layout.txt && python -m playwright install chromium firefox webkit
    python tools/layout_check.py                     # everything; a local server is started on a throw-away database
    python tools/layout_check.py --quick             # Russian only, five sizes: a minute or two
    python tools/layout_check.py --browsers webkit --sizes 390x844 --langs kk
    python tools/layout_check.py --pages schedule,schedule-import

It writes layout-report/report.md and a screenshot of every page with a
problem, the problem's place outlined in red. Exits with 1 when there is an
error (warnings don't fail it), so CI can stop a broken layout.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EMAIL = "240103048@sdu.edu.kz"
PASSWORD = "Campus#2026"

# width x height: the small Android, iPhone SE, the usual phones, a phone on its
# side, tablets both ways, laptops and a desktop
SIZES = ["320x568", "360x740", "375x667", "390x844", "412x915", "844x390",
         "768x1024", "1024x768", "1280x720", "1440x900", "1920x1080"]
QUICK_SIZES = ["320x568", "390x844", "768x1024", "1280x720", "1920x1080"]
BROWSERS = ["chromium", "webkit", "firefox"]
LANGS = ["en", "ru", "kk"]

# a week with something on most days: two classes at once, a long one, a late one
CLASSES = [
    {"subject": "INF 304 [04-P]", "day": 0, "start": "08:30", "end": "09:20", "room": "F202"},
    {"subject": "MDE 289 [12-N]", "day": 0, "start": "15:30", "end": "17:20", "room": "D214"},
    {"subject": "CSS 280 [02-P]", "day": 0, "start": "18:30", "end": "19:20", "room": "F304"},
    {"subject": "INF 376 [03-N]", "day": 1, "start": "09:30", "end": "11:20", "room": "F105"},
    {"subject": "MAT 251 [02-P]", "day": 2, "start": "11:30", "end": "12:20", "room": "D103"},
    {"subject": "PHY 101 [01-L]", "day": 2, "start": "11:30", "end": "12:20", "room": "F202"},
    {"subject": "Kazakh language and literature", "day": 3, "start": "13:30", "end": "14:20", "room": "F304"},
    {"subject": "INF 451 [15-P]", "day": 4, "start": "10:30", "end": "11:20", "room": "D103"},
    {"subject": "HIS 101 [05-P]", "day": 5, "start": "08:30", "end": "09:20", "room": "F105"},
]


@dataclass
class Page:
    """A state of the site to look at: where to go, then what to do there."""
    name: str
    path: str
    steps: list = field(default_factory=list)   # ("click", selector) / ("ask", text) / ("wait", ms)
    signed_in: bool = True


PAGES = [
    Page("login", "/login", signed_in=False),
    Page("map", "/"),
    Page("map-room", "/", [("ask", "F202")]),
    Page("map-route", "/", [("ask", "from F202 to D103")]),
    Page("map-service", "/", [("ask", "library")]),
    Page("directory", "/directory"),
    Page("map-key", "/", [("click", ".legend-pop summary")]),
    Page("schedule", "/schedule"),
    Page("schedule-class", "/schedule", [("click", ".sch-class")]),
    Page("schedule-add", "/schedule", [("click", "#open-add")]),
    Page("schedule-import", "/schedule", [("click", "#open-import")]),
    Page("profile", "/profile"),
    Page("events", "/events"),
    Page("admin", "/admin"),
    Page("not-found", "/no-such-page"),
]

# What the page itself is asked; returns the problems it sees. Kept in one
# string so every engine runs exactly the same check.
CHECK_JS = r"""
(mobile) => {
  // layered on purpose: a class's card lies on the empty hours it takes (tapping it opens the class)
  const MEANT_TO_COVER = [[".sch-slot", ".sch-class"]];
  // cut on purpose: a class's card is as tall as its hours, the whole name is on its card
  const MEANT_TO_CUT = ".sch-room, .sch-code";
  // a big heading's words each sit in a box a little taller than the line, so that
  // accents (Й, Ё) aren't clipped as they rise into place (reveal.js): the boxes touch
  const MEANT_TO_OVERLAP = ".rw";
  const out = [];
  const vw = document.documentElement.clientWidth;
  const vh = window.innerHeight;
  const seen = new Set();
  const name = (el) => {
    if (!el || el === document.body) return "body";
    let s = el.tagName.toLowerCase();
    if (el.id) s += "#" + el.id;
    const cls = [...el.classList].slice(0, 3).join(".");
    if (cls) s += "." + cls;
    return s;
  };
  const path = (el) => {
    const parts = [];
    for (let e = el; e && e !== document.body && parts.length < 4; e = e.parentElement) parts.unshift(name(e));
    return parts.join(" > ");
  };
  const box = (r) => [Math.round(r.left), Math.round(r.top + scrollY), Math.round(r.width), Math.round(r.height)];
  const add = (kind, el, detail, level = "error") => {
    const key = kind + "|" + path(el);
    if (seen.has(key)) return;
    seen.add(key);
    el.setAttribute("data-layout-problem", "");
    out.push({ kind, level, where: path(el), detail, box: box(el.getBoundingClientRect()) });
  };
  const shown = (el) => {
    if (!el.getClientRects().length) return false;
    const cs = getComputedStyle(el);
    if (cs.visibility === "hidden" || cs.visibility === "collapse" || +cs.opacity === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  };
  const hiddenOnPurpose = (el) => {
    for (let e = el; e; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.clip && cs.clip !== "auto") return true;            // .visually-hidden
      if (cs.clipPath && cs.clipPath !== "none") return true;
      if (e.getAttribute("aria-hidden") === "true" && e.tagName.toLowerCase() === "svg") return true;
    }
    return false;
  };
  // what clips an element sideways: the nearest ancestor that scrolls or hides its overflow
  const clipper = (el) => {
    for (let e = el.parentElement; e && e !== document.documentElement; e = e.parentElement) {
      if (e === document.body) continue;
      const cs = getComputedStyle(e);
      if (cs.overflowX !== "visible" || cs.position === "fixed") return e;
    }
    return null;
  };
  // a dialog that is open makes the rest of the page inert: only look inside it
  const modal = [...document.querySelectorAll("dialog")].find((d) => d.open && d.matches(":modal"));
  const scope = modal || document.body;
  const all = [scope, ...scope.querySelectorAll("*")].filter((el) => !["SCRIPT", "STYLE", "svg", "path", "use", "symbol", "TEMPLATE", "OPTION", "BR", "circle"].includes(el.tagName) && !el.closest("svg"));
  const visible = all.filter((el) => shown(el) && !hiddenOnPurpose(el));

  // 1. the page wider than the window
  const sw = document.scrollingElement.scrollWidth;
  if (sw > vw + 1) {
    // name the widest thing sticking out, so the report says what to fix
    let worst = null, right = vw;
    for (const el of visible) {
      const r = el.getBoundingClientRect();
      if (r.right > right + 1 && !clipper(el)) { right = r.right; worst = el; }
    }
    out.push({ kind: "page-scrolls-sideways", level: "error", where: worst ? path(worst) : "html",
               detail: `the page is ${sw}px wide in a ${vw}px window`, box: worst ? box(worst.getBoundingClientRect()) : [0, 0, sw, 1] });
  }

  // 2. sticking out of the window, or out of the box that clips it, with nothing to scroll it
  for (const el of visible) {
    const r = el.getBoundingClientRect();
    const c = clipper(el);
    if (!c) {
      if (r.right > vw + 1 || r.left < -1) {
        const p = el.parentElement, pr = p && p.getBoundingClientRect();
        if (p && p !== document.body && (pr.right > vw + 1 || pr.left < -1)) continue;   // its parent is reported
        add("off-screen", el, `${Math.round(r.left)}..${Math.round(r.right)} in a ${vw}px window`);
      }
    } else {
      const cs = getComputedStyle(c);
      if (cs.overflowX === "auto" || cs.overflowX === "scroll") continue;   // can be scrolled to
    }
  }

  // 3. siblings in the flow that cover each other
  for (const parent of visible) {
    const pcs = getComputedStyle(parent);
    if (!/grid|flex|block|flow-root/.test(pcs.display)) continue;
    const kids = [...parent.children].filter((k) => visible.includes(k) && !["absolute", "fixed", "sticky"].includes(getComputedStyle(k).position) && getComputedStyle(k).float === "none" && !["contents", "inline"].includes(getComputedStyle(k).display));
    if (kids.length < 2 || kids.length > 80) continue;
    const rects = kids.map((k) => k.getBoundingClientRect());
    for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) {
      const a = rects[i], b = rects[j];
      const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (w > 3 && h > 3 && !(kids[i].matches(MEANT_TO_OVERLAP) && kids[j].matches(MEANT_TO_OVERLAP))) {
        add("overlap", kids[j], `covers ${name(kids[i])} by ${Math.round(w)}x${Math.round(h)}px`);
      }
    }
  }

  // 4. text out of its own box, or cut with an ellipsis
  for (const el of visible) {
    const own = [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!own) continue;
    const cs = getComputedStyle(el);
    if (cs.display.startsWith("inline") && cs.display !== "inline-block" && cs.display !== "inline-flex" && cs.display !== "inline-grid") continue;
    if (el.clientWidth === 0) continue;
    const over = el.scrollWidth - el.clientWidth;
    if (over <= 1) continue;
    if (cs.textOverflow === "ellipsis" && el.matches(MEANT_TO_CUT)) continue;
    if (cs.textOverflow === "ellipsis") add("text-cut", el, `"${el.textContent.trim().slice(0, 40)}" is cut (${over}px)`, "warning");
    else if (cs.overflowX === "visible") add("text-spills", el, `"${el.textContent.trim().slice(0, 40)}" runs ${over}px out of its box`);
  }

  // 5. controls under something else, a window's height at a time
  const controls = visible.filter((el) => el.matches("a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], label[for]"));
  const covered = [];
  const startY = scrollY;
  const height = modal ? 0 : document.scrollingElement.scrollHeight;
  for (let y = 0; y <= Math.max(0, height - vh) + 1; y += Math.max(200, vh - 80)) {
    if (!modal) window.scrollTo(0, y);
    for (const el of controls) {
      const r = el.getBoundingClientRect();
      const x = r.left + Math.min(r.width / 2, 12), cy = r.top + r.height / 2;
      if (cy < 0 || cy > vh || x < 0 || x > vw) continue;
      // a control scrolled out of its own strip (the blocks A..I) is hidden there, not covered
      let inside = true;
      for (let e = el.parentElement; e && e !== document.body; e = e.parentElement) {
        if (getComputedStyle(e).overflowX === "visible" && getComputedStyle(e).overflowY === "visible") continue;
        const cr = e.getBoundingClientRect();
        if (x < cr.left || x > cr.right || cy < cr.top || cy > cr.bottom) { inside = false; break; }
      }
      if (!inside) continue;
      const top = document.elementFromPoint(x, cy);
      if (!top || el.contains(top) || top.contains(el) || el.closest("label")?.contains(top)) continue;
      if (el.labels && [...el.labels].some((l) => l.contains(top))) continue;
      if (el.tagName === "INPUT" && (el.type === "radio" || el.type === "checkbox" || el.type === "file") && el.closest("label")) continue;
      // something fixed or stuck to the top (the header bar) passes over while scrolling: not a fault
      let floating = false;
      for (let e = top; e; e = e.parentElement) {
        const p = getComputedStyle(e).position;
        if (p === "fixed") { floating = !e.contains(el); break; }
        if (p === "sticky") {
          // stuck while its own box (or the page) is scrolled: things pass under it on purpose
          let sc = e.parentElement;
          while (sc && sc !== document.body && getComputedStyle(sc).overflowX === "visible" && getComputedStyle(sc).overflowY === "visible") sc = sc.parentElement;
          const moved = sc && sc !== document.body ? sc.scrollLeft > 0 || sc.scrollTop > 0 : y > 0;
          if (moved) { floating = !e.contains(el); break; }
        }
      }
      if (floating) continue;
      if (MEANT_TO_COVER.some(([under, over]) => el.matches(under) && top.closest(over))) continue;
      covered.push([el, top]);
    }
    if (modal) break;
  }
  if (!modal) window.scrollTo(0, startY);
  for (const [el, top] of covered) add("covered", el, `under ${path(top)}`);

  // 6. phones: fields Safari zooms into, targets too small for a finger
  if (mobile) {
    for (const el of controls) {
      const r = el.getBoundingClientRect();
      if (el.matches("input:not([type=checkbox]):not([type=radio]):not([type=file]):not([type=range]), select, textarea") &&
          parseFloat(getComputedStyle(el).fontSize) < 16) {
        add("small-input", el, `text ${getComputedStyle(el).fontSize}: Safari zooms in when it is tapped`);
      }
      if (el.matches("input[type=checkbox], input[type=radio]") && el.closest("label")) continue;   // the label is the target
      if ((r.width < 24 || r.height < 24) && !el.matches("label, a:not([class])") && !el.closest("p, li > a:only-child")) {
        add("small-target", el, `${Math.round(r.width)}x${Math.round(r.height)}px`, "warning");
      }
    }
  }
  return out;
}
"""

OUTLINE_CSS = "[data-layout-problem] { outline: 3px solid #e00 !important; outline-offset: -1px !important; }"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(work: Path) -> tuple[subprocess.Popen, str]:
    port = free_port()
    env = {**os.environ,
           "CAMPUS_USERS_DB": str(work / "users.db"),
           "CAMPUS_SEED_ACCOUNT": f"{EMAIL}:{PASSWORD}",
           "CAMPUS_ADMINS": EMAIL,
           "CAMPUS_RATE_LIMITS": "0",
           "SDULIFE_SYNC": "0"}
    env.pop("CAMPUS_DATABASE_URL", None)
    env.pop("DATABASE_URL", None)
    log = open(work / "server.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/login", timeout=1)
            break
        except OSError:
            if proc.poll() is not None:
                sys.exit(f"the server stopped: see {work / 'server.log'}")
            time.sleep(0.2)
    else:
        proc.terminate()
        sys.exit("the server didn't start")
    seed(base)
    return proc, base


def seed(base: str) -> None:
    """The account's week, so the timetable has classes to lay out."""
    import http.cookiejar
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        return opener.open(req, timeout=10)

    post("/api/auth/login", {"email": EMAIL, "password": PASSWORD})
    have = json.load(opener.open(base + "/api/schedule", timeout=10))["classes"]
    if not have:
        for c in CLASSES:
            post("/api/schedule", c)


def sign_in(page, base: str) -> None:
    page.goto(base + "/login")
    page.fill("#email", EMAIL)
    page.fill("#password", PASSWORD)
    with page.expect_navigation():
        page.press("#password", "Enter")
    settle(page)   # let the page signed into finish its own requests before going elsewhere


def settle(page) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    page.evaluate("document.fonts && document.fonts.ready")
    page.wait_for_timeout(350)   # the mount animations


def run_one(browser_name: str, size: str, lang: str, pages: list[Page], base: str, out: Path) -> list[dict]:
    from playwright.sync_api import sync_playwright
    w, h = (int(n) for n in size.split("x"))
    mobile = min(w, h) < 600
    found = []
    with sync_playwright() as p:
        engine = getattr(p, browser_name)
        browser = engine.launch()
        opts = {"viewport": {"width": w, "height": h}, "reduced_motion": "reduce",
                "locale": {"en": "en-US", "ru": "ru-RU", "kk": "kk-KZ"}[lang]}
        if mobile and browser_name != "firefox":       # Firefox has no phone mode
            opts.update(is_mobile=True, has_touch=True, device_scale_factor=2)
        context = browser.new_context(**opts)
        context.add_cookies([{"name": "sdu-lang", "value": lang, "url": base}])
        page = context.new_page()
        console: list[str] = []
        page.on("console", lambda m: console.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: console.append(str(e)))
        signed = False
        for spec in pages:
            if spec.signed_in and not signed:
                sign_in(page, base)
                signed = True
            console.clear()
            try:
                page.goto(base + spec.path)
                settle(page)
                for kind, arg in spec.steps:
                    if kind == "click":
                        page.locator(arg).first.click()
                    elif kind == "ask":
                        page.fill("#q", arg)
                        page.press("#q", "Enter")
                    elif kind == "wait":
                        page.wait_for_timeout(arg)
                    settle(page)
                problems = page.evaluate(CHECK_JS, mobile)
            except Exception as err:   # a page that can't be walked is a problem too
                problems = [{"kind": "broken", "level": "error", "where": spec.path, "detail": str(err).splitlines()[0], "box": None}]
            for text in console:
                if "favicon" in text or (spec.name == "not-found" and "404" in text):
                    continue
                problems.append({"kind": "console", "level": "error", "where": spec.path, "detail": text[:300], "box": None})
            if problems:
                shot = out / "shots" / f"{spec.name}-{browser_name}-{size}-{lang}.png"
                shot.parent.mkdir(parents=True, exist_ok=True)
                try:
                    page.add_style_tag(content=OUTLINE_CSS)
                    page.screenshot(path=shot, full_page=True)
                except Exception:
                    shot = None
                for pr in problems:
                    found.append({**pr, "page": spec.name, "browser": browser_name, "size": size, "lang": lang,
                                  "shot": str(shot.relative_to(out)) if shot else None})
        browser.close()
    return found


def write_report(found: list[dict], out: Path, runs: int) -> None:
    errors = [f for f in found if f["level"] == "error"]
    warnings = [f for f in found if f["level"] != "error"]
    lines = ["# Layout check", "",
             f"{runs} browser x size x language runs; {len(errors)} errors, {len(warnings)} warnings.", ""]
    # one line per distinct problem, with where it shows up
    groups: dict[tuple, list] = {}
    for f in found:
        groups.setdefault((f["level"], f["kind"], f["page"], f["where"]), []).append(f)
    for level in ("error", "warning"):
        rows = [(k, v) for k, v in groups.items() if k[0] == level]
        if not rows:
            continue
        lines += [f"## {level}s", ""]
        for (lvl, kind, page, where), hits in sorted(rows, key=lambda kv: (kv[0][2], kv[0][1])):
            browsers = sorted({h["browser"] for h in hits})
            sizes = sorted({h["size"] for h in hits}, key=lambda s: int(s.split("x")[0]))
            langs = sorted({h["lang"] for h in hits})
            lines.append(f"- **{kind}** on `{page}`: `{where}` — {hits[0]['detail']}  ")
            lines.append(f"  {', '.join(browsers)}; {', '.join(sizes)}; {', '.join(langs)}"
                         + (f"; [screenshot]({hits[0]['shot']})" if hits[0].get("shot") else ""))
        lines.append("")
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    (out / "report.json").write_text(json.dumps(found, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", help="check a running site instead of starting one (it needs the test account)")
    ap.add_argument("--browsers", default=",".join(BROWSERS))
    ap.add_argument("--sizes")
    ap.add_argument("--langs")
    ap.add_argument("--pages", help="names, comma-separated: " + ", ".join(p.name for p in PAGES))
    ap.add_argument("--quick", action="store_true", help="Russian only (the longest words), five sizes")
    ap.add_argument("--out", default=str(ROOT / "layout-report"))
    ap.add_argument("--jobs", type=int, default=min(6, os.cpu_count() or 2))
    args = ap.parse_args()

    sizes = (args.sizes or ",".join(QUICK_SIZES if args.quick else SIZES)).split(",")
    langs = (args.langs or ("ru" if args.quick else ",".join(LANGS))).split(",")
    browsers = args.browsers.split(",")
    pages = PAGES if not args.pages else [p for p in PAGES if p.name in args.pages.split(",")]
    out = Path(args.out)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)

    work = Path(tempfile.mkdtemp(prefix="layout-check-"))
    proc = None
    base = args.base
    if not base:
        proc, base = start_server(work)
    else:
        seed(base)
    try:
        runs = [(b, s, l) for b in browsers for s in sizes for l in langs]
        found: list[dict] = []
        started = time.time()
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(run_one, b, s, l, pages, base, out) for b, s, l in runs]
            for n, fut in enumerate(futures, 1):
                res = fut.result()
                found += res
                b, s, l = runs[n - 1]
                errs = sum(1 for f in res if f["level"] == "error")
                print(f"[{n}/{len(runs)}] {b:8} {s:>9} {l}  {errs} errors, {len(res) - errs} warnings", flush=True)
        write_report(found, out, len(runs))
        errors = sum(1 for f in found if f["level"] == "error")
        print(f"\n{errors} errors, {len(found) - errors} warnings in {time.time() - started:.0f}s; see {out / 'report.md'}")
        return 1 if errors else 0
    finally:
        if proc:
            proc.terminate()
            proc.wait()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
