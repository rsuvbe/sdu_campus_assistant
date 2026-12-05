"""
SDU Campus Assistant — FastAPI entry point.

Run locally:   uvicorn app.main:app --reload
Then open:     http://127.0.0.1:8000        (the web app)
               http://127.0.0.1:8000/docs   (interactive API docs)

Everything except the sign-in page, the static files and /api/health needs a
signed-in SDU account; see app/auth.py for the rules.
"""
import functools
import base64
import hashlib
import html
import json
import os
import re
import time
from datetime import date, timedelta
from typing import Literal
from urllib.parse import quote
from pathlib import Path

import logging

from fastapi import BackgroundTasks, Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .auth import (GUEST, MAX_CLASSES, RESET_MINUTES, ROLE_VISITOR, SESSION_COOKIE, VERIFY_HOURS, AuthError,
                   Unconfirmed, UserStore,
                   clean_class, clean_event, database_url, default_db_path, normalise_email, seed_account)
from . import i18n
from .ics import subscription_links, timetable_calendar
from .engine import CampusIndex, campus_now, normalize, shown_code, shown_name
from .floorplan import CampusMap
from .routing import Router
from .mailer import mail_configured, send_developer_note, send_reset_link, send_verify_link
from .news import FEEDS, PAGES, NewsFeed, fetch_feed, fetch_picture
from .pages import render as render_page, strings_script
from .sdulife import SduLifeSync, fetch_poster

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("CAMPUS_DB", BASE_DIR / "data" / "campus.db"))
STATIC_DIR = BASE_DIR / "static"
SECURE_COOKIES = os.environ.get("CAMPUS_SECURE_COOKIES", "").lower() in ("1", "true", "yes")
# Where the site lives, for links that leave it (the password reset email).
# Taken from the configuration and never from the request, whose Host header the
# caller controls — otherwise anyone could have a reset link mailed out that
# points at their own server.
# On Vercel the production address is known without being configured.
PUBLIC_URL = (os.environ.get("CAMPUS_PUBLIC_URL")
              or (f"https://{os.environ['VERCEL_PROJECT_PRODUCTION_URL']}"
                  if os.environ.get("VERCEL_PROJECT_PRODUCTION_URL") else "")).rstrip("/")
RESET_SENT = ("If an account exists for that address, a link to choose a new password is on "
              "its way. It works once, for {n} minutes.")

users = UserStore(default_db_path(BASE_DIR), database_url())


def build_campus(edits: list[dict]) -> tuple[CampusIndex, CampusMap, Router]:
    """The campus of campus.db with the administrators' corrections laid over it
    (US26), its drawing and its route graph. About a quarter of a second."""
    idx = CampusIndex.load(DB_PATH, edits)
    drawing = CampusMap(idx)
    idx.attach_map(drawing)
    walks = Router(idx, drawing)
    idx.attach_router(walks)
    # each door out is drawn with the passage it is reached by, and can start a route
    passages = walks.exit_passages()
    for floor, plan in drawing.floors.items():
        for lm in plan["landmarks"]:
            if lm["type"] == "exit" and (floor, lm.get("en", lm["name"])) in passages:
                lm.update(passages[(floor, lm.get("en", lm["name"]))])
    # stairs, lifts and ramps are drawn where the walk steps onto them
    spots = walks.mark_spots()
    for floor, plan in drawing.floors.items():
        for lm in plan["landmarks"]:
            spot = spots.get((floor, lm["type"], lm.get("en", lm["name"])))
            if spot and abs(spot[0] - lm["x"]) + abs(spot[1] - lm["y"]) > 1:
                lm["draw"] = spot
    return idx, drawing, walks


_campus_stamp = {"stamp": users.edits_stamp(), "checked": time.monotonic()}
index, campus_map, router = build_campus(users.campus_edits())
seeded = seed_account(users, os.environ.get("CAMPUS_SEED_ACCOUNT", ""),
                      os.environ.get("CAMPUS_SEED_NAME"))

app = FastAPI(
    title="SDU Campus Assistant API",
    description="US1 — Conversational Location Search over SDU's digitised evacuation plans.",
    version="2.0.0",
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"],
                   allow_headers=["*"])


# US28: how long the answers take. Every response says it (Server-Timing, which a
# browser's network panel shows), and the search and route answers are logged, so
# the times on the live site can be read back (tools/measure.py records them).
TIMED = {"/api/search", "/api/route"}
timing_log = logging.getLogger("campus.timing")


def inline_script_hashes() -> list[str]:
    """The SHA-256 of each small script written into a page's <head> (the visit
    check, the theme): the policy lets exactly these run, and no other inline
    script, so an injected <script> does nothing. Read from the pages at start-up,
    so changing one of them needs nothing else."""
    bodies = [strings_script(lang) for lang in i18n.LANGS]     # the texts each page carries
    for page in STATIC_DIR.glob("*.html"):
        bodies += re.findall(r"<script>(.*?)</script>", page.read_text(encoding="utf-8"), re.S)
    return sorted({"'sha256-" + base64.b64encode(hashlib.sha256(b.encode()).digest()).decode() + "'"
                   for b in bodies})


# The text reader that fills a poster's or a timetable's fields (events.js,
# schedule.js) loads tesseract.js from jsdelivr, compiles its WebAssembly, runs
# it in a worker made from a blob and fetches the English data from tessdata.
TESSERACT_ORIGINS = "https://cdn.jsdelivr.net"
TESSDATA_ORIGIN = "https://tessdata.projectnaptha.com"
def build_policy() -> str:
    return "; ".join([
        "default-src 'self'",
        f"script-src 'self' {' '.join(inline_script_hashes())} {TESSERACT_ORIGINS} 'wasm-unsafe-eval'",
        # style attributes are written by the scripts (a bar's width, a lane's place)
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self'",
        # data: is the reader's engine unpacking what it carries inside itself
        f"connect-src 'self' data: {TESSERACT_ORIGINS} {TESSDATA_ORIGIN}",
        "worker-src 'self' blob:",
        "manifest-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "object-src 'none'",
        "form-action 'self'",
    ])


_policy = {"stamp": None, "value": ""}


def content_security_policy() -> str:
    """The policy, built again when the translation files change: the hash of the
    texts each page carries changes with them (an edit on a laptop; on Vercel the
    files never change after a deploy)."""
    stamp = i18n.files_stamp()
    if _policy["stamp"] != stamp:
        _policy.update(stamp=stamp, value=build_policy())
    return _policy["value"]


CONTENT_SECURITY_POLICY = content_security_policy()

# Sent with every answer. The site is never shown inside another site's frame
# (no clicking the administrators' buttons through a disguise), only its own
# scripts run (CONTENT_SECURITY_POLICY), a file is only what its type says, and
# an address leaving the site carries no path.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # Content-Security-Policy: added per answer, content_security_policy()
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}


@app.middleware("http")
async def campus_and_timing(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path != "/api/health":
        await run_in_threadpool(fresh_campus)     # US26: another instance's corrections
    started = time.perf_counter()
    response = await call_next(request)
    ms = (time.perf_counter() - started) * 1000
    response.headers["Server-Timing"] = f"app;dur={ms:.1f}"
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    response.headers.setdefault("Content-Security-Policy", content_security_policy())
    if path in TIMED:
        timing_log.info("%s %.0f ms %s", path, ms, response.status_code)
    return response


# every request is answered in the interface language its `sdu-lang` cookie names (US21)
app.add_middleware(i18n.LanguageMiddleware)


def current_user(request: Request) -> dict:
    """Whoever is signed in — an SDU account or a visitor — or 401.

    US1 is written for students, staff and visitors alike, so everything it
    covers is behind this and not behind an account.
    """
    user = users.session_user(request.cookies.get(SESSION_COOKIE))
    if not user:
        raise HTTPException(status_code=401, detail=i18n.t("Open the campus assistant to continue."))
    return user


def require_account(user: dict = Depends(current_user)) -> dict:
    """For anything personal a visitor session cannot hold: a timetable, a saved
    route, a reminder."""
    if user["role"] == ROLE_VISITOR:
        raise HTTPException(status_code=403,
                            detail=i18n.t("Sign in with your SDU account to use this."))
    return user


# Who may add, change and delete campus events: the accounts named in
# CAMPUS_ADMINS, comma-separated SDU addresses. Nobody, when it is unset.
ADMINS = {e.strip().lower() for e in os.environ.get("CAMPUS_ADMINS", "").split(",") if e.strip()}


# Who is told by email when an administrator hands a report to the developer
# (US27): CAMPUS_DEVELOPERS, comma-separated addresses. Nobody, when it is unset.
DEVELOPERS = [e.strip() for e in os.environ.get("CAMPUS_DEVELOPERS", "").split(",") if e.strip()]


def is_admin(user: dict | None) -> bool:
    return bool(user and user.get("email") and user["email"].lower() in ADMINS)


def require_admin(user: dict = Depends(require_account)) -> dict:
    if not is_admin(user):
        raise HTTPException(status_code=403, detail=i18n.t("Only the site's administrators can do this."))
    return user


# The events an administrator added, read once a minute at most: every search
# looks at their titles, and a database round trip per question would be wasted.
# A change made on this server empties it at once; on another, within a minute.
_added_cache: dict = {"at": 0.0, "rows": None}
ADDED_FRESH = 60.0


def added_events() -> list[dict]:
    if _added_cache["rows"] is None or time.monotonic() - _added_cache["at"] > ADDED_FRESH:
        _added_cache["rows"] = users.campus_events()
        _added_cache["at"] = time.monotonic()
    return _added_cache["rows"]


def _events_changed() -> None:
    _added_cache["rows"] = None


# ------------------------------------------------- US26: the campus, corrected
# A correction saved here rebuilds the campus at once; another server instance
# notices within CAMPUS_FRESH seconds (one small query, at most once that often).
CAMPUS_FRESH = 30.0


def reload_campus() -> None:
    """Rebuild the campus with the corrections now on file and put it in place of
    the old one. The objects stay the same ones, so everything that holds them
    (the events' place finder, the tests) sees the new campus."""
    stamp = users.edits_stamp()
    idx, drawing, walks = build_campus(users.campus_edits())
    index.__dict__.update(idx.__dict__)
    campus_map.__dict__.update(drawing.__dict__)
    router.__dict__.update(walks.__dict__)
    index.map, index.router = campus_map, router
    campus_map._index = index
    router.index, router.map = index, campus_map
    _campus_stamp.update(stamp=stamp, checked=time.monotonic())


def fresh_campus() -> None:
    if time.monotonic() - _campus_stamp["checked"] < CAMPUS_FRESH:
        return
    _campus_stamp["checked"] = time.monotonic()
    try:
        if users.edits_stamp() != _campus_stamp["stamp"]:
            reload_campus()
    except Exception:      # the accounts database is away: keep answering from what is loaded
        logging.getLogger("campus").exception("could not check the campus corrections")


news_feed = NewsFeed()
# the same news in the site's other languages (the English one above)
news_feeds = {lang: NewsFeed(fetch=functools.partial(fetch_feed, FEEDS[lang]), page=PAGES[lang])
              for lang in FEEDS if lang != "en"}


def _room_of(place: str) -> str | None:
    room = index.event_place(place).get("room")
    return room["room_number"] if room else None


# SDU Life's events, copied into campus_events at most every half hour when the
# events page asks (app/sdulife.py). SDULIFE_SYNC=0 turns it off (the tests do).
sdulife = SduLifeSync(users, room_of=_room_of) \
    if os.environ.get("SDULIFE_SYNC", "1").lower() not in ("0", "false", "no") else None


def _sync_sdulife(force: bool = False) -> None:
    if sdulife and sdulife.refresh(force=force):
        _events_changed()


def _set_session(response: Response, user: dict | None) -> None:
    # a cookie for this browser session only: closing the browser ends the visit,
    # and the next one starts at the sign-in page (the server still lets a
    # session lapse after SESSION_DAYS)
    token, _ = users.start_session(user)
    response.set_cookie(SESSION_COOKIE, token, httponly=True,
                        samesite="lax", secure=SECURE_COOKIES, path="/")


# ------------------------------------------------------------------ accounts
# ---------------------------------------------------------- limits on attempts
# How often one address or one network may try: a password can't be guessed by
# the thousand, and a script can't fill the administrators' list or someone's
# inbox. Counted in the database (UserStore.rate_hits), so every instance of the
# site counts the same attempts. CAMPUS_RATE_LIMITS=0 switches them off (the tests
# make hundreds of accounts from one client).
RATE_LIMITS = os.environ.get("CAMPUS_RATE_LIMITS", "1") != "0"
LIMITS = {                        # name: (attempts, seconds)
    "login:email": (10, 15 * 60),     # wrong passwords for one address
    "login:ip": (30, 15 * 60),        # wrong passwords from one network
    "register:ip": (10, 60 * 60),
    "forgot:ip": (10, 60 * 60),
    "report:user": (10, 60 * 60),
    "report:ip": (30, 60 * 60),
}


def client_ip(request: Request) -> str:
    """The visitor's address. On Vercel the edge puts it in its own header, which a
    client can't set; elsewhere the first X-Forwarded-For, or the connection's."""
    for header in ("x-vercel-forwarded-for", "x-real-ip", "x-forwarded-for"):
        value = request.headers.get(header)
        if value:
            return value.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def check_limits(*hits: tuple[str, str]) -> None:
    """429 with a sentence when one of (limit name, who) is used up."""
    if not RATE_LIMITS:
        return
    for name, who in hits:
        limit, seconds = LIMITS[name]
        if users.recent_hits(f"{name}:{who}", seconds) >= limit:
            raise HTTPException(status_code=429, detail={"field": None, "message": i18n.t(
                "Too many attempts. Wait {n} minutes and try again.", n=seconds // 60)})


def record_hits(*hits: tuple[str, str]) -> None:
    if RATE_LIMITS:
        users.record_hit(*(f"{name}:{who}" for name, who in hits))


def confirm_addresses() -> bool:
    """Whether a new account must confirm its address before it opens: on a site
    that can send mail and has a public address to link back to. A developer's
    machine with no mail server lets an account in at once, as before."""
    return mail_configured() and bool(PUBLIC_URL)


def _send_confirmation(background: BackgroundTasks, email: str, token: str | None) -> None:
    if token:
        # the token rides in the fragment, which browsers never send to a server
        background.add_task(send_verify_link, email, f"{PUBLIC_URL}/login?mode=verify#verify={token}", VERIFY_HOURS)


@app.post("/api/auth/register", tags=["accounts"])
def register(request: Request, response: Response, background: BackgroundTasks,
             email: str = Body(..., embed=True), password: str = Body(..., embed=True),
             full_name: str = Body("", embed=True)):
    """Create an account: full name, 9 digits + @sdu.edu.kz, a strong password.

    On the live site the account opens only from a link mailed to the address
    (`confirm: "email"`), so nobody can take an address that isn't theirs, and
    with it a role given by address, such as an administrator's."""
    ip = ("register:ip", client_ip(request))
    check_limits(ip)
    record_hits(ip)
    confirm = confirm_addresses()
    try:
        made = users.register(email, password, full_name, confirm=confirm)
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})
    if confirm:
        user, token = made
        _send_confirmation(background, user["email"], token)
        return {"confirm": "email", "email": user["email"], "wait": users.start_waiting(user["user_id"]),
                "message": i18n.t("Almost there: we sent a link to {email}. Open it to finish creating your "
                                  "account; it works for {n} hours. No letter? Check the spam folder.",
                                  email=user["email"], n=VERIFY_HOURS)}
    _set_session(response, made)
    return {"user": made}


@app.post("/api/auth/wait", tags=["accounts"])
def wait_for_confirmation(response: Response, token: str = Body(..., embed=True, max_length=100)):
    """Asked every few seconds by the browser that registered: once the address is
    confirmed (on a phone, say), this browser is signed in too. `waiting: true`
    until then; 400 when the secret is unknown or expired."""
    user = users.finish_waiting(token)
    if user is False:
        raise HTTPException(status_code=400, detail={"field": None, "message": i18n.t(
            "This page stopped waiting. Sign in once your address is confirmed.")})
    if user is None:
        return {"waiting": True}
    _set_session(response, user)
    return {"user": user}


@app.post("/api/auth/verify", tags=["accounts"])
def verify_email(response: Response, token: str = Body(..., embed=True)):
    """Spend the link from the confirmation letter: the account opens, signed in."""
    try:
        user = users.verify_email(token)
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})
    _set_session(response, user)
    return {"user": user}


@app.post("/api/auth/login", tags=["accounts"])
def login(request: Request, response: Response, background: BackgroundTasks,
          email: str = Body(..., embed=True), password: str = Body(..., embed=True)):
    by_address = ("login:email", " ".join(email.split()).lower())
    by_network = ("login:ip", client_ip(request))
    check_limits(by_address, by_network)
    try:
        user = users.authenticate(email, password)
    except AuthError as err:
        if err.field == "password":                 # a wrong password, not a mistyped address
            record_hits(by_address, by_network)
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})
    except Unconfirmed as wait:
        # the right password for an account still waiting for its address: a fresh link
        _send_confirmation(background, wait.user["email"], users.issue_verification(wait.user["user_id"]))
        raise HTTPException(status_code=400, detail={
            "field": "email", "confirm": True, "wait": users.start_waiting(wait.user["user_id"]),
            "message": i18n.t("Confirm your address first: we sent a link to {email}. Open it and you're in. "
                              "No letter? Check the spam folder.", email=wait.user["email"])})
    if RATE_LIMITS:
        users.clear_hits(f"{by_address[0]}:{by_address[1]}")   # the owner got in: start again
    _set_session(response, user)
    return {"user": user}


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _reset_on_screen(request: Request) -> bool:
    """Whether a reset link may be shown on the page instead of mailed.

    Only on a developer's own machine with no mail server: the request comes
    from this computer, to this computer, and the site has no public address.
    A deployed site sets CAMPUS_PUBLIC_URL (and a mail server), so this is
    never true there, whatever a client claims about itself.
    """
    if mail_configured() or PUBLIC_URL:
        return False
    host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
    return bool(request.client) and request.client.host in LOOPBACK and host in LOOPBACK


@app.post("/api/auth/forgot", tags=["accounts"])
def forgot_password(request: Request, background: BackgroundTasks,
                    email: str = Body(..., embed=True)):
    """Send a one-time link for choosing a new password.

    `delivery` says how the link travels:
      * "email": mailed to the address. The answer is the same whether or not
        the address has an account, and the mail goes out after the answer, so
        neither the text nor the timing says who is registered.
      * "screen": a developer's machine with no mail server (see
        _reset_on_screen): the link comes back in `reset_url` so the flow can
        be used end to end without a mail server.
      * "unavailable": a deployed site with no mail server. Nothing is sent and
        the page says so, rather than promising a letter that never comes.
    """
    ip = ("forgot:ip", client_ip(request))
    check_limits(ip)
    record_hits(ip)
    try:
        email = normalise_email(email)
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})

    if _reset_on_screen(request):
        issued = users.request_reset(email)
        if not issued:
            return {"ok": True, "delivery": "screen", "reset_url": None,
                    "message": i18n.t("There's no account for that address, or a link was made for it under a "
                                      "minute ago. Check the address, or wait a moment and ask again.")}
        _, token = issued
        return {"ok": True, "delivery": "screen", "reset_url": f"/login?mode=reset#reset={token}",
                "message": i18n.t("No mail server is set up on this computer, so the reset link is right here. "
                                  "It works once, for {n} minutes.", n=RESET_MINUTES)}

    if not mail_configured() or not PUBLIC_URL:
        logging.getLogger("campus.mail").error(
            "Password reset requested, but mail is not set up: set CAMPUS_BREVO_API_KEY (or "
            "CAMPUS_SMTP_HOST) and CAMPUS_PUBLIC_URL.")
        return {"ok": False, "delivery": "unavailable",
                "message": i18n.t("Password reset by e-mail isn't switched on for this site yet. "
                                  "Ask the site's administrator to reset your password.")}

    issued = users.request_reset(email)
    if issued:
        user, token = issued
        # the token rides in the fragment, which browsers never send to a server
        background.add_task(send_reset_link, user["email"], f"{PUBLIC_URL}/login?mode=reset#reset={token}",
                            RESET_MINUTES)
    return {"ok": True, "delivery": "email", "message": i18n.t(RESET_SENT, n=RESET_MINUTES)}


@app.post("/api/auth/reset", tags=["accounts"])
def reset_password(response: Response, token: str = Body(..., embed=True),
                   password: str = Body(..., embed=True)):
    """Spend a reset link on a new password, end every other session, sign in."""
    try:
        user = users.reset_password(token, password)
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})
    _set_session(response, user)
    return {"user": user}


@app.post("/api/profile/password", tags=["accounts"])
def change_password(request: Request, current_password: str = Body("", embed=True),
                    new_password: str = Body("", embed=True),
                    user: dict = Depends(require_account)):
    """Change the password from the profile: the current password is required.
    Other devices are signed out; this one stays signed in."""
    try:
        users.change_password(user["user_id"], current_password, new_password,
                              keep_token=request.cookies.get(SESSION_COOKIE))
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})
    return {"ok": True, "message": i18n.t("Your password is changed. Other devices have been signed out.")}


@app.post("/api/profile/delete", tags=["accounts"])
def delete_account(request: Request, response: Response, password: str = Body("", embed=True),
                   user: dict = Depends(require_account)):
    """Delete your own account, for good, with your password. Your timetable,
    favourites and history go with it; reports you sent stay, without your name.
    A wrong password counts against the same limit as signing in."""
    by_address = ("login:email", user["email"])
    check_limits(by_address, ("login:ip", client_ip(request)))
    try:
        users.authenticate(user["email"], password)
    except AuthError:
        record_hits(by_address, ("login:ip", client_ip(request)))
        raise HTTPException(status_code=400, detail={"field": "delete_password", "message": i18n.t(
            "That isn't your password. Nothing was deleted.")})
    users.delete_account(user["user_id"])
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True, "message": i18n.t("Your account is deleted.")}


@app.post("/api/auth/guest", tags=["accounts"])
def guest(response: Response):
    """Come in as a visitor, without an account.

    A visitor has no university address, so US1 — finding a room, reading the
    map, checking opening hours — is open to them. Anything added later that
    belongs to a person goes behind require_account().
    """
    _set_session(response, None)
    return {"user": dict(GUEST)}


@app.post("/api/auth/logout", tags=["accounts"])
def logout(request: Request, response: Response):
    users.end_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@app.get("/api/auth/me", tags=["accounts"])
def me(user: dict = Depends(current_user)):
    # US27: how many of the account's reports moved on since it last looked (the dot on the profile)
    unread = users.unread_reports(user["user_id"]) if user["role"] != ROLE_VISITOR else 0
    return {"user": {**user, "admin": is_admin(user), "reports_unread": unread}}


# ---------------------------------------------------------------------- data
@app.get("/api/health", tags=["meta"])
def health():
    return {"status": "ok", **index.stats()}


@app.get("/api/stats", tags=["meta"])
def stats(user: dict = Depends(current_user)):
    return index.stats()


@app.get("/api/search", tags=["US1 search"])
def search(request: Request, q: str = Query(..., min_length=1, max_length=200,
                          description="Free-form question, e.g. 'Where is D103?'"),
           context: str | None = Query(None, max_length=8,
                                       description="The `context` of the previous answer, so a "
                                                   "follow-up like 'Engineering' resolves '204'"),
           record: bool = Query(True, description="Keep the question in the asker's recent searches "
                                                  "(US23). The page sends 0 for a press on the plan."),
           user: dict = Depends(current_user)):
    """Answer a free-form question about a room, a block, a campus service or the
    asker's own next class."""
    visitor = user["role"] == ROLE_VISITOR
    timetable = None if visitor else (lambda: users.classes(user["user_id"]))
    result = index.search(q, context=context, timetable=timetable, events=added_events,
                          lang=i18n.current())
    if not visitor and record:
        # US23: an account's questions are kept; a visitor's never are
        users.record_search(user["user_id"], q)
    return result


# ------------------------------------------------- US23: history, favourites
@app.get("/api/history", tags=["history and favourites"])
def search_history(user: dict = Depends(require_account)):
    """Your latest questions, newest first. A visitor keeps none (403)."""
    return {"history": users.history(user["user_id"])}


@app.delete("/api/history", tags=["history and favourites"])
def clear_search_history(user: dict = Depends(require_account)):
    users.clear_history(user["user_id"])
    return {"ok": True}


@app.get("/api/favourites", tags=["history and favourites"])
def favourites(user: dict = Depends(require_account)):
    """The rooms you starred, each with what to ask to open it again."""
    return {"favourites": [p for p in (index.favourite_payload(code)
                                       for code in users.favourites(user["user_id"])) if p]}


@app.put("/api/favourites/{room}", tags=["history and favourites"])
def star_room(room: str, user: dict = Depends(require_account)):
    """Star a room of the directory (its code, hall name or alias)."""
    found = index.directory_room(room)
    if not found:
        raise HTTPException(status_code=404, detail=i18n.t("That room isn't in the directory."))
    try:
        users.add_favourite(user["user_id"], found["room_number"])
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})
    return index.favourite_payload(found["room_number"])


@app.delete("/api/favourites/{room}", tags=["history and favourites"])
def unstar_room(room: str, user: dict = Depends(require_account)):
    found = index.directory_room(room)
    code = found["room_number"] if found else room
    if not users.remove_favourite(user["user_id"], code):
        raise HTTPException(status_code=404, detail=i18n.t("That room isn't starred."))
    return {"ok": True}


@app.get("/api/route", tags=["directions"])
def route(to: str = Query(..., min_length=1, max_length=200,
                          description="Where to: a room code, a hall name or a service, e.g. 'F204'"),
          frm: str | None = Query(None, alias="from", max_length=200,
                                  description="Where from: any room, a named place or an exit. "
                                              "Left out, the route starts at the main entrance."),
          via: str | None = Query(None, max_length=120,
                                  description="To a building of the grounds: the door of floor 1 to "
                                              "go out by, one of the route's `alternatives`."),
          lang: str | None = Query(None, max_length=2,
                                   description="The language of the question the route belongs to "
                                               "(US22); the interface's when left out."),
          step_free: bool = Query(False, description="US25: a way with no stairs on it, by lifts and "
                                                     "ramps only; `step_free_none` and an `alternative` "
                                                     "when there is none."),
          user: dict = Depends(current_user)):
    """Step-by-step walking directions between two places, drawn on the plans too."""
    with i18n.use(lang or i18n.current()):
        return index.directions(to, frm, via, step_free)


@app.get("/api/map", tags=["map"])
def vector_map(user: dict = Depends(current_user)):
    """The three floors as vector geometry, one merged drawing per floor, all in
    one frame with the campus grounds round the main building (`grounds`)."""
    return {"floors": campus_map.floor_list(), "grounds": campus_map.grounds()}


@app.get("/api/sheets", tags=["map"])
def sheets(user: dict = Depends(current_user)):
    """The original evacuation sheets with the rooms drawn on them."""
    return index.sheet_list()


@app.get("/api/services", tags=["services"])
def services(user: dict = Depends(current_user)):
    """Campus services with an open/closed status computed in Almaty time."""
    return index.service_list()


# ------------------------------------------------ US27: report a wrong location
class ReportForm(BaseModel):
    kind: str = Field("room", max_length=10)
    target: str = Field("", max_length=60)
    comment: str = Field("", max_length=2000)


REPORT_COMMENT_MAX = 1000


def report_target(kind: str, target: str) -> tuple[str, str, str] | None:
    """(kind, id, the name shown) of a room or service of the directory, or of a place
    the map shows outside the rooms (a building of the grounds, the Wi-Fi Zone), or None."""
    if kind == "place":
        from .site import BUILDINGS, SPOTS
        code = (target or "").strip().upper()
        place = next((b for b in BUILDINGS + SPOTS if b["code"] == code), None)
        return ("place", place["code"], i18n.t(place["label"])) if place else None
    if kind == "service":
        svc = index.services.get((target or "").strip())
        return ("service", svc["service_id"], svc["name"]) if svc else None
    room = index.directory_room(target) if kind == "room" else None
    return ("room", room["room_number"], shown_name(room)) if room else None


@app.post("/api/reports", tags=["reports"], status_code=201)
def add_report(request: Request, form: ReportForm, user: dict = Depends(current_user)):
    """Tell the administrators that a room or a service is shown in the wrong place
    (US27). Anyone may, a visitor too. The room or service must be one of the
    directory, and the comment must say what is wrong."""
    found = report_target(form.kind, form.target)
    comment = " ".join(form.comment.split())
    problems = {}
    if not found:
        problems["target"] = i18n.t("Pick the room or service the report is about.")
    if not comment:
        problems["comment"] = i18n.t("Write what is wrong: where it really is, or what you saw.")
    elif len(comment) > REPORT_COMMENT_MAX:
        problems["comment"] = i18n.t("Keep it under {n} characters.", n=REPORT_COMMENT_MAX)
    if problems:
        field = next(iter(problems))
        raise HTTPException(status_code=400, detail={"field": field, "message": problems[field],
                                                     "problems": problems})
    kind, target_id, label = found
    account = user["role"] != ROLE_VISITOR
    # an account can follow its reports on the profile (and the dot tells it of an answer)
    follow = {"follow": "/profile", "follow_label": i18n.t("Follow it on your profile")} if account else {}
    if account and users.open_report_like(kind, target_id, comment, user["user_id"]):
        return JSONResponse({"ok": True, "duplicate": True, **follow, "message": i18n.t(
            "You have already sent this report. The administrators have it.")}, status_code=200)
    # a visitor's session costs nothing to renew, so a network counts as well as an account
    hits = [("report:ip", client_ip(request))]
    if account:
        hits.append(("report:user", str(user["user_id"])))
    check_limits(*hits)
    record_hits(*hits)
    users.add_report(kind, target_id, label, comment, user["user_id"] if account else None)
    return {"ok": True, **follow,
            "message": i18n.t("Thank you. The administrators will check it and put the plan right.")}


@app.get("/api/reports/mine", tags=["reports"])
def my_reports(user: dict = Depends(require_account)):
    """The account's own reports and where each stands: sent, with the developer,
    or done, with the administrators' word back (US27). A visitor's are not kept
    against anyone, so a visitor has none."""
    return {"reports": users.my_reports(user["user_id"])}


@app.post("/api/reports/mine/seen", tags=["reports"])
def my_reports_seen(user: dict = Depends(require_account)):
    """The account has looked at its reports: the dot on the profile goes."""
    users.mark_reports_seen(user["user_id"])
    return {"ok": True}


# ------------------------------------------------- US26: the administrator's page
class RoomEdit(BaseModel):
    name: str = Field("", max_length=200)
    purpose: str = Field("", max_length=400)
    type: str = Field("", max_length=20)


class ServiceEdit(BaseModel):
    name: str = Field("", max_length=200)
    notes: str = Field("", max_length=1000)
    room: str = Field("", max_length=60)
    # day of the week (0 = Monday) -> its opening intervals, ["08:30", "12:30"]
    hours: dict[str, list[list[str]]] = Field(default_factory=dict)


NAME_MAX, PURPOSE_MAX, NOTES_MAX, INTERVALS_MAX = 80, 160, 300, 3
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _bad(field: str, message: str) -> HTTPException:
    return HTTPException(status_code=400, detail={"field": field, "message": message})


def _admin_room(room: dict) -> dict:
    return {"code": room["room_number"], "shown": shown_code(room), "block": room["building_id"],
            "floor": room["floor_number"], "name": room["name"] or "", "purpose": room.get("purpose") or "",
            "type": room["type"] or "", "edited": ("room", room["room_id"]) in index.edits,
            "original": room["original"]}


def _admin_service(svc: dict) -> dict:
    by_id = {r["room_id"]: r for r in index.rooms}
    room = by_id.get(svc.get("room_id"))
    original_room = by_id.get(svc["original"]["room_id"])
    hours = {str(d): [list(iv) for iv in ivs] for d, ivs in sorted(svc["hours"].items())}
    original = {**svc["original"], "room": original_room["room_number"] if original_room else "",
                "hours": {str(d): [list(iv) for iv in ivs] for d, ivs in sorted(svc["original"]["hours"].items())}}
    original.pop("room_id")
    return {"service_id": svc["service_id"], "name": svc["name"], "notes": svc.get("notes") or "",
            "category": svc["category"], "room": room["room_number"] if room else "",
            "room_label": shown_name(room) if room else "", "hours": hours,
            "edited": ("service", svc["service_id"]) in index.edits, "original": original}


def _room_by_code(code: str) -> dict:
    room = index.by_code.get(normalize(code))
    if not room or normalize(room["room_number"]) != normalize(code):
        raise HTTPException(status_code=404, detail=i18n.t("That room isn't in the directory."))
    return room


def _service_by_id(service_id: str) -> dict:
    svc = index.services.get(service_id)
    if not svc:
        raise HTTPException(status_code=404, detail=i18n.t("There is no such service."))
    return svc


def clean_hours(raw: dict) -> dict[str, list[list[str]]]:
    """A week of opening hours, checked: days 0–6, at most three intervals a day,
    each HH:MM to a later HH:MM, in order and apart (a gap is a lunch break)."""
    out: dict[str, list[list[str]]] = {}
    for day, intervals in raw.items():
        if day not in {str(d) for d in range(7)}:
            raise _bad("hours", i18n.t("A day of the week is 0 (Monday) to 6 (Sunday)."))
        if len(intervals) > INTERVALS_MAX:
            raise _bad(f"hours.{day}", i18n.t("At most {n} opening times a day.", n=INTERVALS_MAX))
        kept = []
        for interval in intervals:
            if len(interval) != 2 or not all(TIME_RE.match(x or "") for x in interval):
                raise _bad(f"hours.{day}", i18n.t("Write times as HH:MM, for example 08:30."))
            if interval[0] >= interval[1]:
                raise _bad(f"hours.{day}", i18n.t("A closing time must come after its opening time."))
            if kept and interval[0] <= kept[-1][1]:
                raise _bad(f"hours.{day}", i18n.t("Opening times of one day must follow each other without overlapping."))
            kept.append([interval[0], interval[1]])
        if kept:
            out[day] = kept
    return out


@app.get("/api/admin/rooms", tags=["administration"])
def admin_rooms(user: dict = Depends(require_admin)):
    """Every room of the directory as it is now, and as campus.db has it."""
    rooms = sorted(index.rooms, key=lambda r: (r["building_id"], r["floor_number"], r["room_number"]))
    return {"rooms": [_admin_room(r) for r in rooms],
            "types": sorted({r["type"] for r in index.rooms if r["type"]})}


@app.put("/api/admin/rooms/{code}", tags=["administration"])
def admin_edit_room(code: str, form: RoomEdit, user: dict = Depends(require_admin)):
    """Correct a room's name, purpose or kind. Search, the map and the routes use
    the new values at once, and they are kept in the database."""
    room = _room_by_code(code)
    name, purpose = " ".join(form.name.split()), " ".join(form.purpose.split())
    if not name:
        raise _bad("name", i18n.t("A room needs a name; its number will do."))
    if len(name) > NAME_MAX:
        raise _bad("name", i18n.t("Keep it under {n} characters.", n=NAME_MAX))
    if len(purpose) > PURPOSE_MAX:
        raise _bad("purpose", i18n.t("Keep it under {n} characters.", n=PURPOSE_MAX))
    kinds = {r["type"] for r in index.rooms if r["type"]}
    if form.type not in kinds:
        raise _bad("type", i18n.t("Pick one of the kinds of room in the list."))
    fields = {"name": name, "purpose": purpose or None, "type": form.type}
    changed = {k: v for k, v in fields.items() if v != room["original"][k]}
    if changed:
        users.save_edit("room", room["room_id"], changed, user["user_id"])
    else:
        users.drop_edit("room", room["room_id"])
    audit(user, "room.edit" if changed else "room.undo", code, changed)
    reload_campus()
    return _admin_room(_room_by_code(code))


@app.delete("/api/admin/rooms/{code}/edit", tags=["administration"])
def admin_undo_room(code: str, user: dict = Depends(require_admin)):
    """Put a room back as campus.db has it."""
    room = _room_by_code(code)
    users.drop_edit("room", room["room_id"])
    audit(user, "room.undo", code)
    reload_campus()
    return _admin_room(_room_by_code(code))


def audit(user: dict, action: str, target: str, detail=None) -> None:
    """One line in the administrators' log (GET /api/admin/log). A list of changed
    fields is kept as their names; anything else as text."""
    if isinstance(detail, dict):
        detail = ", ".join(sorted(detail))
    users.log_admin(user, action, target, detail)


@app.get("/api/admin/log", tags=["administration"])
def admin_log(limit: int = Query(200, ge=1, le=500), user: dict = Depends(require_admin)):
    """What the administrators did, newest first: when, who, what and to what."""
    return {"entries": users.admin_log(limit)}


@app.get("/api/admin/services", tags=["administration"])
def admin_services(user: dict = Depends(require_admin)):
    return {"services": [_admin_service(s) for s in sorted(index.services.values(), key=lambda s: s["name"])]}


@app.put("/api/admin/services/{service_id}", tags=["administration"])
def admin_edit_service(service_id: str, form: ServiceEdit, user: dict = Depends(require_admin)):
    """Correct a service: its name, its room, a note and its weekly opening hours.
    The services page and the search show the new ones at once."""
    svc = _service_by_id(service_id)
    name, notes = " ".join(form.name.split()), " ".join(form.notes.split())
    if not name:
        raise _bad("name", i18n.t("A service needs a name."))
    if len(name) > NAME_MAX:
        raise _bad("name", i18n.t("Keep it under {n} characters.", n=NAME_MAX))
    if len(notes) > NOTES_MAX:
        raise _bad("notes", i18n.t("Keep it under {n} characters.", n=NOTES_MAX))
    room_id = None
    if form.room.strip():
        room = index.directory_room(form.room)
        if not room:
            raise _bad("room", i18n.t("That room isn't in the directory."))
        room_id = room["room_id"]
    hours = clean_hours(form.hours)
    original = svc["original"]
    fields = {"name": name, "notes": notes or None, "room_id": room_id, "hours": hours}
    before = {"name": original["name"], "notes": original["notes"], "room_id": original["room_id"],
              "hours": {str(d): [list(iv) for iv in ivs] for d, ivs in original["hours"].items() if ivs}}
    changed = {k: v for k, v in fields.items() if v != before[k]}
    if changed:
        users.save_edit("service", service_id, changed, user["user_id"])
    else:
        users.drop_edit("service", service_id)
    audit(user, "service.edit" if changed else "service.undo", svc["name"], changed)
    reload_campus()
    return _admin_service(_service_by_id(service_id))


@app.delete("/api/admin/services/{service_id}/edit", tags=["administration"])
def admin_undo_service(service_id: str, user: dict = Depends(require_admin)):
    svc = _service_by_id(service_id)
    users.drop_edit("service", service_id)
    audit(user, "service.undo", svc["name"])
    reload_campus()
    return _admin_service(_service_by_id(service_id))


@app.get("/api/admin/reports", tags=["administration"])
def admin_reports(resolved: bool = Query(False, description="The ones already dealt with, instead of the open ones"),
                  user: dict = Depends(require_admin)):
    """The wrong-location reports (US27): open ones oldest first."""
    return {"reports": users.reports(resolved=resolved)}


@app.post("/api/admin/reports/{report_id}/resolve", tags=["administration"])
def admin_resolve_report(report_id: int, resolved: bool = Body(True, embed=True),
                         outcome: Literal["fixed", "rejected"] = Body(
                             "fixed", embed=True, description="fixed: the place was put right; "
                             "rejected: nothing was wrong (then the reply must say why)"),
                         reply: str = Body("", embed=True, max_length=REPORT_COMMENT_MAX,
                                           description="What was done, shown to whoever reported it"),
                         user: dict = Depends(require_admin)):
    reply = " ".join(reply.split())
    if resolved and outcome == "rejected" and not reply:
        # the reporter sees the answer: a refusal without a reason tells them nothing
        raise _bad("reply", i18n.t("Say why: whoever reported it sees the answer."))
    row = users.resolve_report(report_id, user["user_id"], resolved, reply, outcome)
    if not row:
        raise HTTPException(status_code=404, detail=i18n.t("There is no such report."))
    action = ("report.rejected" if outcome == "rejected" else "report.done") if resolved else "report.reopen"
    audit(user, action, f"#{report_id} {row['label']}", row.get("reply"))
    return row


@app.post("/api/admin/reports/{report_id}/developer", tags=["administration"])
def admin_report_to_developer(background: BackgroundTasks, report_id: int,
                              developer: bool = Body(True, embed=True),
                              user: dict = Depends(require_admin)):
    """A report the form can't fix (where a room is), handed to the developer;
    `developer: false` takes it back. Handing it over emails CAMPUS_DEVELOPERS:
    `mailed` says how many were written to."""
    was = users.report(report_id)
    row = users.hand_to_developer(report_id, user["user_id"], developer)
    if not row:
        raise HTTPException(status_code=404, detail=i18n.t("There is no such report."))
    audit(user, "report.developer" if developer else "report.back", f"#{report_id} {row['label']}")
    mailed = 0
    # once per handing over: pressing it again on a report already with them writes no second mail
    if developer and not was["developer_at"] and mail_configured():
        link = f"{PUBLIC_URL or ''}/admin#report-{report_id}"
        for email in DEVELOPERS:
            background.add_task(send_developer_note, email, row, link)
            mailed += 1
    return {**row, "mailed": mailed}


@app.delete("/api/admin/reports/{report_id}", tags=["administration"])
def admin_delete_report(report_id: int, user: dict = Depends(require_admin)):
    row = users.report(report_id)
    if not row or not users.delete_report(report_id):
        raise HTTPException(status_code=404, detail=i18n.t("There is no such report."))
    audit(user, "report.delete", f"#{report_id} {row['label']}", row["comment"])
    return {"ok": True}


# ----------------------------------------------------------------- timetable
class ClassForm(BaseModel):
    subject: str = ""
    day: int = -1          # 0=Mon .. 6=Sun
    start: str = ""        # 'HH:MM', campus time
    end: str = ""
    room: str = ""         # a room of the directory: its code, hall name or alias


def _class_fields(form: ClassForm) -> tuple[dict, str]:
    """The checked fields of a class and its room's number, or 400. US17: a room
    that is not in the directory is refused, whatever the class is."""
    try:
        fields = clean_class(form.subject, form.day, form.start, form.end)
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})
    room = index.directory_room(form.room)
    if not room:
        raise HTTPException(status_code=400, detail={
            "field": "room", "message": i18n.t("Choose a room from the list, like D103 or Hall A1.")})
    return fields, room["room_number"]


def not_yours() -> HTTPException:
    return HTTPException(status_code=404, detail=i18n.t("That class isn't in your timetable."))


@app.get("/api/rooms", tags=["timetable"])
def rooms(user: dict = Depends(require_account)):
    """The room directory, for the picker on the timetable form."""
    return index.room_list()


@app.get("/api/schedule", tags=["timetable"])
def schedule(user: dict = Depends(require_account)):
    """Your own week. No request here can name another account."""
    return {"classes": [index.class_payload(c) for c in users.classes(user["user_id"])]}


@app.post("/api/schedule", tags=["timetable"])
def add_class(form: ClassForm, user: dict = Depends(require_account)):
    fields, room = _class_fields(form)
    try:
        return index.class_payload(users.add_class(user["user_id"], fields, room))
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})


@app.get("/api/schedule/{class_id}", tags=["timetable"])
def get_class(class_id: int, user: dict = Depends(require_account)):
    entry = users.get_class(user["user_id"], class_id)
    if not entry:
        raise not_yours()
    return index.class_payload(entry)


@app.put("/api/schedule/{class_id}", tags=["timetable"])
def edit_class(class_id: int, form: ClassForm, user: dict = Depends(require_account)):
    fields, room = _class_fields(form)
    entry = users.update_class(user["user_id"], class_id, fields, room)
    if not entry:
        raise not_yours()
    return index.class_payload(entry)


@app.delete("/api/schedule/{class_id}", tags=["timetable"])
def delete_class(class_id: int, user: dict = Depends(require_account)):
    if not users.delete_class(user["user_id"], class_id):
        raise not_yours()
    return {"ok": True}


class ReadRoom(BaseModel):
    room: str = Field("", max_length=200)


@app.post("/api/schedule/rooms", tags=["timetable"])
def read_rooms(rooms: list[ReadRoom] = Body(..., max_length=MAX_CLASSES),
               user: dict = Depends(require_account)):
    """The rooms of a timetable read off a screenshot, matched to the directory
    with the OCR's look-alike characters put right ("11301" is I301). A room that
    matches nothing (an online class, "VR 93") comes back as not in the
    directory: the preview asks for one from the list before it can be saved."""
    return [{"read": item.room, **index.read_room(item.room, 40)} for item in rooms]


class ImportForm(BaseModel):
    classes: list[ClassForm] = Field(..., max_length=MAX_CLASSES)
    replace: bool = True   # in place of the timetable there was, or added to it


@app.post("/api/schedule/import", tags=["timetable"])
def import_classes(form: ImportForm, user: dict = Depends(require_account)):
    """A whole week at once, as checked on the import preview. Every class is
    checked first; one that is wrong stops the import, naming its row."""
    if not form.classes:
        raise HTTPException(status_code=400, detail={"field": "classes", "message": i18n.t("There are no classes to save.")})
    entries = []
    for row, entry in enumerate(form.classes):
        try:
            entries.append(_class_fields(entry))
        except HTTPException as err:
            raise HTTPException(status_code=400, detail={**err.detail, "row": row})
    try:
        saved = users.import_classes(user["user_id"], entries, form.replace)
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})
    return {"classes": [index.class_payload(c) for c in saved]}


@app.get("/api/schedule.ics", tags=["timetable"])
def schedule_calendar(request: Request,
                      lead: int = Query(10, ge=0, le=120,
                                        description="Minutes before a class its reminder goes off"),
                      user: dict = Depends(require_account)):
    """The week as a calendar file: every class repeats weekly in campus time,
    with a reminder `lead` minutes before and a link to the way there. A phone's
    calendar then reminds even with the site closed."""
    site = PUBLIC_URL or str(request.base_url).rstrip("/")
    body = timetable_calendar([index.class_payload(c) for c in users.classes(user["user_id"])],
                              site, lead, user["user_id"])
    return Response(body, media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="sdu-timetable.ics"',
                             "Cache-Control": "no-store"})


# A subscription: the same week as a link a calendar app reads again by itself,
# so changes here reach the phone without adding the file again. A calendar
# can't sign in, so the link's token is the key; it opens the timetable only.
class FeedLead(BaseModel):
    lead: int = Field(description="Minutes before a class its reminder goes off: 5, 10, 15 or 30")


def _feed_links(request: Request, feed: dict) -> dict:
    site = PUBLIC_URL or str(request.base_url).rstrip("/")
    return {**subscription_links(f"{site}/api/calendar/{feed['token']}.ics"), "lead": feed["lead"]}


@app.get("/api/calendar/subscription", tags=["timetable"])
def calendar_subscription(request: Request, user: dict = Depends(require_account)):
    """Your calendar link (made the first time), in the three forms calendar apps take (app/ics.py)."""
    return _feed_links(request, users.calendar_feed(user["user_id"]))


@app.put("/api/calendar/subscription", tags=["timetable"])
def calendar_subscription_lead(form: FeedLead, request: Request, user: dict = Depends(require_account)):
    """How long before each class the subscribed calendar reminds. The link stays the same."""
    try:
        return _feed_links(request, users.set_feed_lead(user["user_id"], form.lead))
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})


@app.post("/api/calendar/subscription/reset", tags=["timetable"])
def calendar_subscription_reset(request: Request, user: dict = Depends(require_account)):
    """A new link. Calendars subscribed with the old one stop getting the week."""
    return _feed_links(request, users.reset_calendar_feed(user["user_id"]))


@app.get("/api/calendar/{token}.ics", tags=["timetable"], include_in_schema=False)
def calendar_feed(token: str, request: Request):
    """What a subscribed calendar reads: no session, the token says whose week."""
    owner = users.feed_owner(token)
    if not owner:
        raise HTTPException(status_code=404, detail=i18n.t("This calendar link no longer works. Subscribe again from your timetable."))
    site = PUBLIC_URL or str(request.base_url).rstrip("/")
    body = timetable_calendar([index.class_payload(c) for c in users.classes(owner["user_id"])],
                              site, owner["lead"], owner["user_id"], refresh=True)
    return Response(body, media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": 'inline; filename="sdu-timetable.ics"',
                             "Cache-Control": "no-cache", "X-Robots-Tag": "noindex",
                             "Referrer-Policy": "no-referrer"})


# -------------------------------------------------------------------- events
def _event_date(value: str | None, field: str) -> date | None:
    """A campus date from the query string, 'YYYY-MM-DD', or 400."""
    if not value:
        return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError(value)
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(status_code=400, detail={
            "field": field, "message": i18n.t("Give the first day as year-month-day, like 2026-11-14." if field == "from"
                                              else "Give the last day as year-month-day, like 2026-11-14.")})


@app.get("/api/events", tags=["events"])
def events(q: str | None = Query(None, max_length=200,
                                 description="Words to find in an event's title or description"),
           frm: str | None = Query(None, alias="from",
                                   description="First day of the period, YYYY-MM-DD, campus time"),
           to: str | None = Query(None,
                                  description="Last day of the period, YYYY-MM-DD, included"),
           user: dict = Depends(current_user)):
    """Upcoming campus events, soonest first. A visitor may read them. Those of
    SDU Life are copied in first, when the last copy is half an hour old."""
    start, end = _event_date(frm, "from"), _event_date(to, "to")
    if start and end and start > end:
        raise HTTPException(status_code=400, detail={
            "field": "to", "message": i18n.t("The last day can't be before the first.")})
    # the same query, run on the events an administrator added (US20)
    stamp = campus_now().strftime("%Y-%m-%d %H:%M")
    _sync_sdulife()
    added = users.campus_events(after=stamp, words=(q or "").split(),
                                start=f"{start:%Y-%m-%d} 00:00" if start else None,
                                end=f"{end + timedelta(days=1):%Y-%m-%d} 00:00" if end else None)
    result = index.events(q, start, end, added=added, added_total=users.count_events(stamp))
    result["sources"] = [sdulife.status()] if sdulife else []
    return result


class EventForm(BaseModel):
    title: str = ""
    description: str = ""
    place: str = ""        # in words; may be left out when a room is given
    room: str = ""         # a room of the directory, or nothing for a place off the plans
    starts: str = ""       # '2026-11-14T14:00', campus time
    ends: str = ""
    link: str = ""         # the announcement, e.g. on sdu.edu.kz


def _event_fields(form: EventForm) -> tuple[dict, str | None]:
    """The checked fields of an event and its room's number (None off the plans), or 400."""
    room = None
    if form.room.strip():
        room = index.directory_room(form.room)
        if not room:
            raise HTTPException(status_code=400, detail={
                "field": "room", "message": i18n.t("Choose a room from the list, or leave it empty for a place off the plans.")})
    place = form.place.strip() or (index.class_room(room) if room else "")
    if not place:
        raise HTTPException(status_code=400, detail={"field": "place", "message": i18n.t("Say where it is, or choose a room.")})
    try:
        fields = clean_event(form.title, form.description, place, form.starts, form.ends, form.link)
    except AuthError as err:
        raise HTTPException(status_code=400, detail={"field": err.field, "message": err.message})
    return fields, room["room_number"] if room else None


def _event_id(event_id: str) -> int:
    """'a12' is the event with id 12 in the accounts database; any other id is
    one shipped in campus.db, which is changed there and not here."""
    match = re.fullmatch(r"a(\d{1,18})", event_id)
    if not match:
        raise HTTPException(status_code=404, detail=i18n.t("That event can't be changed here."))
    return int(match[1])


def _added_id(event_id: str) -> int:
    """An event an administrator added. One copied from SDU Life has its title
    and description changed on SDU Life (409); only its place and times are
    corrected here."""
    number = _event_id(event_id)
    if users.event_source(number):
        raise HTTPException(status_code=409, detail=i18n.t("This event comes from SDU Life; change it there."))
    return number


def _event_out(row: dict) -> dict:
    return index.event_payload(index.added_event(row), campus_now().strftime("%Y-%m-%d %H:%M"))


@app.post("/api/events", tags=["events"])
def add_event(form: EventForm, user: dict = Depends(require_admin)):
    """An administrator adds an event, so the list of US19 has real ones in it."""
    fields, room = _event_fields(form)
    row = users.add_event(fields, room, user["user_id"])
    audit(user, "event.add", fields["title"])
    _events_changed()
    return _event_out(row)


@app.put("/api/events/{event_id}", tags=["events"])
def edit_event(event_id: str, form: EventForm, user: dict = Depends(require_admin)):
    """An event an administrator added is changed whole. One copied from SDU Life
    gets the place, room and times from its poster; its title, description and
    link stay SDU Life's, and later copies keep the correction."""
    number = _event_id(event_id)
    fields, room = _event_fields(form)
    if users.event_source(number):
        row = users.correct_event(number, fields["place"], room, fields["starts_at"], fields["ends_at"])
    else:
        row = users.update_event(number, fields, room)
    if not row:
        raise HTTPException(status_code=404, detail=i18n.t("That event isn't there any more."))
    audit(user, "event.edit", row.get("title") or fields["title"])
    _events_changed()
    return _event_out(row)


@app.delete("/api/events/{event_id}", tags=["events"])
def delete_event(event_id: str, user: dict = Depends(require_admin)):
    if not users.delete_event(_added_id(event_id)):
        raise HTTPException(status_code=404, detail=i18n.t("That event isn't there any more."))
    audit(user, "event.delete", event_id)
    _events_changed()
    return {"ok": True}


@app.get("/api/events/{event_id}/poster", tags=["events"])
def event_poster(event_id: str, user: dict = Depends(require_admin)):
    """The poster of an event copied from SDU Life, passed through this site so
    the administrator's browser may read the place and the time off it."""
    image = users.event_image(_event_id(event_id))
    if not image:
        raise HTTPException(status_code=404, detail=i18n.t("This event has no poster."))
    try:
        body, kind = fetch_poster(image)
    except Exception:                      # noqa: BLE001 — unreachable, too big, not a picture
        raise HTTPException(status_code=502, detail=i18n.t("SDU Life's poster couldn't be fetched just now.")) from None
    return Response(body, media_type=kind, headers={"Cache-Control": "private, max-age=86400",
                                                    "X-Content-Type-Options": "nosniff"})


@app.delete("/api/events/{event_id}/correction", tags=["events"])
def uncorrect_event(event_id: str, user: dict = Depends(require_admin)):
    """Drop a correction: the event takes SDU Life's place and times again, now."""
    if not users.uncorrect_event(_event_id(event_id)):
        raise HTTPException(status_code=404, detail=i18n.t("That event has no correction to undo."))
    audit(user, "event.undo", event_id)
    _sync_sdulife(force=True)
    _events_changed()
    return {"ok": True}


@app.post("/api/events/sync", tags=["events"])
def sync_events(user: dict = Depends(require_admin)):
    """An administrator copies SDU Life's events now, without waiting for the half hour."""
    if not sdulife:
        raise HTTPException(status_code=404, detail=i18n.t("Copying from SDU Life is turned off on this server."))
    _sync_sdulife(force=True)
    if sdulife.ok is False:
        raise HTTPException(status_code=502, detail=i18n.t("SDU Life couldn't be read just now. Try again later."))
    return sdulife.status()


@app.get("/api/news/picture", tags=["events"])
def news_picture(src: str = Query(..., max_length=400)):
    """A news story's picture, passed through this site from sdu.edu.kz's uploads
    (nothing else is fetched). The pictures are public and never change under
    their name, so the browser and Vercel's edge keep them for a week."""
    try:
        body, kind = fetch_picture(src)
    except ValueError:
        raise HTTPException(status_code=404, detail=i18n.t("Not a picture of sdu.edu.kz.")) from None
    except Exception:                      # noqa: BLE001 — unreachable or too slow
        raise HTTPException(status_code=502, detail=i18n.t("sdu.edu.kz couldn't be reached just now.")) from None
    return Response(body, media_type=kind, headers={
        "Cache-Control": "public, max-age=604800, s-maxage=604800, stale-while-revalidate=86400",
        "X-Content-Type-Options": "nosniff"})


@app.get("/api/news", tags=["events"])
def news(user: dict = Depends(current_user)):
    """The latest news from sdu.edu.kz, read from its RSS feed and kept for half
    an hour. News carries the day it was published, not the day of an event."""
    return news_feeds.get(i18n.current(), news_feed).latest()


# ---------------------------------------------------------------------- site
def content_tag(path: Path) -> str:
    """An ETag made of what the file holds. Vercel stamps every file of a
    deployment with the same date, so the usual tag (its date and size) stayed
    the same when a page changed only in its digits ("app.js?v=93" to "v=94"):
    the browser was told its old page was still good."""
    stat = path.stat()
    return _content_tag(str(path), stat.st_mtime_ns, stat.st_size)


@functools.lru_cache(maxsize=256)
def _content_tag(path: str, mtime_ns: int, size: int) -> str:
    return '"' + hashlib.sha256(Path(path).read_bytes()).hexdigest()[:32] + '"'


def tagged_file(request: Request, path: Path, headers: dict, media_type: str | None = None) -> Response:
    """A file with the ETag of its content; 304 when the browser already has it."""
    tag = content_tag(path)
    headers = {**headers, "ETag": tag}
    if tag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
        return Response(status_code=304, headers=headers)
    # its size and type are set now (not when sent), so the date can be taken out
    response = FileResponse(path, media_type=media_type, headers=headers, stat_result=os.stat(path))
    if "last-modified" in response.headers:    # the deployment's one date: says nothing
        del response.headers["last-modified"]
    return response


class CachedStatic(StaticFiles):
    """Static files the CDN and the browser keep, so a page opens without asking
    the server for each of them again. A script or a stylesheet the pages name
    with a version (app.js?v=44) never changes under that name: kept for a year.
    Anything else (the logo, the plans) for an hour in the browser and a day at
    the edge. Vercel empties its edge cache on every deploy."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            # the content's tag, not the deployment's one date and the size (content_tag)
            full, _ = self.lookup_path(path)
            if full:
                tag = content_tag(Path(full))
                asked = dict(scope.get("headers") or []).get(b"if-none-match", b"").decode()
                if tag in [t.strip() for t in asked.split(",")]:
                    response = Response(status_code=304)
                elif response.status_code == 304:      # the old kind of tag matched: send it again
                    response = FileResponse(full)
                response.headers["ETag"] = tag
                if "last-modified" in response.headers:
                    del response.headers["last-modified"]
        if response.status_code in (200, 304):
            versioned = b"v=" in scope.get("query_string", b"")
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, s-maxage=31536000, immutable" if versioned
                else "public, max-age=3600, s-maxage=86400")
        return response


app.mount("/static", CachedStatic(directory=STATIC_DIR), name="static")

# The pages name their scripts and styles with a version (app.js?v=44), so a
# browser must ask again for the page itself to pick up a new release.
PAGE_HEADERS = {"Cache-Control": "no-cache"}


def safe_next(path: str | None) -> str:
    """Where to go after signing in: a path on this site and nothing else. A
    browser reads "//elsewhere" and "/\\elsewhere" as another site, and drops tabs
    and line breaks first ("/<tab>/elsewhere"), so a backslash, a space or a
    control character anywhere sends it to the map instead; so does the sign-in
    page itself."""
    if (path and path.startswith("/") and not path.startswith("//")
            and not re.search(r"[\x00-\x20\x7f\\]", path) and not re.match(r"/login\b", path)):
        return path
    return "/"


def page_file(request: Request, name: str, visitor: bool = False, data: dict | None = None,
              who: str | None = None) -> Response:
    """A page in the interface language (US21, app/pages.py), with the ETag of what
    is sent; 304 when the browser already has it. A visitor's page is marked
    (<body data-visitor>), so every page's sections leave out what needs an account
    (the timetable, the profile) the same way, before any script runs. `data`, when
    given, travels inside the page (<script id="page-data">), so what it draws is
    there on the first paint instead of after a round trip."""
    body = render_page(STATIC_DIR / name, i18n.current())
    if visitor:
        body = re.sub(rb"<body\b([^>]*)>", rb"<body\1 data-visitor>", body, count=1)
    # US1, US3: the header says who is signed in, a visitor's pass or the account's name,
    # on the first paint and on every page (the slots are [data-who] in the page)
    if visitor or who:
        body = body.replace(b"data-who hidden", b'data-who="visitor"' if visitor else b'data-who="account"')
        if who and not visitor:
            # an attribute, shown by CSS: a name is data, not a text of the page to translate
            body = body.replace(b'<span class="who-name"></span>',
                                b'<span class="who-name" data-name="' + html.escape(who, quote=True).encode() + b'"></span>')
    if data is not None:
        # "<" escaped, so nothing in it (a class called "</script>") can end the tag
        blob = json.dumps(jsonable_encoder(data), ensure_ascii=False).replace("<", "\\u003c").encode()
        # first thing in <body>, so it is there before any of the page's scripts run
        carried = b'\n<script type="application/json" id="page-data">' + blob + b"</script>"
        body = re.sub(rb"(<body\b[^>]*>)", lambda m: m.group(1) + carried, body, count=1)
    tag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    headers = {**PAGE_HEADERS, "ETag": tag, "Vary": "Cookie"}
    if tag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="text/html; charset=utf-8", headers=headers)


def _page(request: Request, name: str, data=None):
    """A page behind the door: the file, or the sign-in page, which brings the
    visitor back here (with its question, /?ask=...) once they are in. `data(user)`,
    for an account holder, is what the page carries in (page_file)."""
    user = users.session_user(request.cookies.get(SESSION_COOKIE))
    if not user:
        here = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        target = "/login" if here == "/" else f"/login?next={quote(here, safe='')}"
        return RedirectResponse(target, status_code=303)
    visitor = user.get("role") == "visitor"
    return page_file(request, name, visitor=visitor,
                     data=data(user) if data and not visitor else None,
                     who=None if visitor else (user.get("full_name") or user.get("student_id") or user.get("email")))


@app.get("/", include_in_schema=False)
def home(request: Request):
    return _page(request, "index.html")


@app.get("/directory", include_in_schema=False)
def directory(request: Request):
    """The campus directory: the map page, its panel on the directory screen (app.js setView)."""
    return _page(request, "index.html")


@app.get("/profile", include_in_schema=False)
def profile_page(request: Request):
    """Your profile. A visitor has none (US3): the sign-in page, which brings them back
    here once they are signed in."""
    user = users.session_user(request.cookies.get(SESSION_COOKIE))
    if user and user.get("role") == ROLE_VISITOR:
        return RedirectResponse("/login?next=%2Fprofile", status_code=303)
    return _page(request, "profile.html")


@app.get("/events", include_in_schema=False)
def events_page(request: Request):
    return _page(request, "events.html")


@app.get("/sw.js", include_in_schema=False)
def service_worker(request: Request):
    """The reminders' service worker (static/sw.js), served from the root so it
    may show notifications for every page of the site."""
    return tagged_file(request, STATIC_DIR / "sw.js", {"Cache-Control": "no-cache"}, "text/javascript")


@app.get("/schedule", include_in_schema=False)
def schedule_page(request: Request):
    """The timetable, with your week inside the page: the grid is drawn at once."""
    return _page(request, "schedule.html", data=schedule)


@app.get("/login", include_in_schema=False)
def login_page(request: Request, mode: str | None = None, next: str | None = None):
    # a reset link opens the form even in a browser that is already signed in, and
    # a visitor comes here to sign in, so only an account is sent on to the map
    user = users.session_user(request.cookies.get(SESSION_COOKIE))
    if mode != "reset" and user and user["role"] != ROLE_VISITOR:
        return RedirectResponse(safe_next(next), status_code=303)
    return page_file(request, "auth.html")


@app.get("/admin", include_in_schema=False)
def admin_page(request: Request):
    """US26/US27: the administrators' page. Anyone else gets a page that says so,
    with no form on it."""
    user = users.session_user(request.cookies.get(SESSION_COOKIE))
    if not user:
        return RedirectResponse("/login?next=%2Fadmin", status_code=303)
    if not is_admin(user):
        return error_page(request, 403)
    return page_file(request, "admin.html", who=user.get("full_name") or user.get("student_id") or user.get("email"))


# ---------------------------------------------------- US28: clear messages
def error_page(request: Request, status: int) -> Response:
    """A page that says what happened in words, in the interface language: an
    address that leads nowhere (404), a page that is not yours (403), or a
    failure on the server (500). Never a raw error."""
    shown = status if status in (403, 404) else 500
    body = render_page(STATIC_DIR / "error.html", i18n.request_lang(request.headers.get("cookie")))
    body = body.replace(b'<body class="error-body">', f'<body class="error-body" data-status="{shown}">'.encode(), 1)
    return Response(body, status_code=status, media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


def _wants_page(request: Request) -> bool:
    return not request.url.path.startswith("/api/") and "text/html" in request.headers.get("accept", "")


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    """An address that leads nowhere is a page saying so for a browser; the API
    answers in JSON as it always has."""
    if exc.status_code in (404, 405) and _wants_page(request):
        return error_page(request, 404)
    if exc.status_code == 404 and request.url.path.startswith("/api/") and exc.detail == "Not Found":
        return JSONResponse({"detail": i18n.t("There is nothing at this address.")}, status_code=404)
    return await http_exception_handler(request, exc)


@app.exception_handler(RequestValidationError)
async def bad_request(request: Request, exc: RequestValidationError):
    """A request the API cannot read: one readable sentence, the details beside it."""
    return JSONResponse({"detail": i18n.t("The request wasn't understood. Reload the page and try again."),
                         "errors": jsonable_encoder(exc.errors())}, status_code=422)


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    """Something broke on the server: logged in full here, said in a sentence to
    the person, never as a traceback."""
    logging.getLogger("campus").exception("unhandled error on %s %s", request.method, request.url.path)
    with i18n.use(i18n.request_lang(request.headers.get("cookie"))):
        if _wants_page(request):
            return error_page(request, 500)
        return JSONResponse({"detail": i18n.t("Something went wrong on the campus server. Try again in a moment.")},
                            status_code=500)
