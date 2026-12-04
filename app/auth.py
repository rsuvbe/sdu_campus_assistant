"""
Accounts for the campus assistant.

Only SDU students and staff get in: the login is the university address. A
student's is their nine-digit number and the university domain
(240103048@sdu.edu.kz); a member of staff's is their name and surname in Latin
letters (aidana.serikova@sdu.edu.kz), and that account has the staff role. The
password has to pass the usual strength rules. Both checks run here, on
the server, so the browser form is a convenience and not the gate.

Storage is a database of its own — campus.db stays read-only. Locally that is a
small SQLite file (data/users.db); a deployment with DATABASE_URL set keeps the
accounts in Postgres instead, because serverless and free hosting wipe their
disks. Passwords are kept as PBKDF2-HMAC-SHA256 hashes with a per-user
salt, and a session is a random token whose SHA-256 is what the table holds,
so a copy of the database cannot be replayed as a login.

A forgotten password is reset through a one-time link: a random token whose
SHA-256 is stored, valid for RESET_MINUTES, spent on first use. Asking for one
answers the same way whether or not the address has an account, so the form
cannot be used to find out who is registered; a successful reset signs the
account out everywhere.

A person's weekly classes (US17) live here too, keyed by the account, so a
timetable goes wherever the account goes and goes away with it. Every read and
write of one takes the user id, so nobody reaches a class that isn't theirs.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from .i18n import t

EMAIL_RE = re.compile(r"^(\d{9})@sdu\.edu\.kz$", re.IGNORECASE)          # a student's
STAFF_RE = re.compile(r"^([a-z]+(?:-[a-z]+)*)\.([a-z]+(?:-[a-z]+)*)@sdu\.edu\.kz$", re.IGNORECASE)

# US1 is written for students, staff AND visitors. A visitor has no university
# address, so they get a session without an account: same door, no sign-up.
# Everything US1 offers — search, the map, opening hours — is open to them;
# anything added later that is personal (a saved route, a timetable) should ask
# for an account through require_account() in app/main.py.
ROLE_MEMBER = "student"
ROLE_STAFF = "staff"
ROLE_VISITOR = "visitor"
GUEST = {"user_id": None, "email": None, "student_id": None,
         "full_name": None, "role": ROLE_VISITOR}
SPECIALS = "!@#$%^&*()-_=+[]{};:,.<>?/\\|`~'\""
MIN_PASSWORD = 8
MAX_PASSWORD = 72
SESSION_DAYS = 14
SESSION_COOKIE = "sdu_session"
PBKDF2_ROUNDS = 240_000
RESET_MINUTES = 30
RESET_COOLDOWN_SECONDS = 60   # one link a minute per account, so the form cannot flood an inbox
VERIFY_HOURS = 24             # how long the link that confirms an address works

# Passwords that pass the character rules but are still the first thing anyone
# would try against a student portal.
BANNED_PASSWORDS = {
    "password1!", "password123!", "qwerty123!", "abcd1234!", "admin123!",
    "sdu12345!", "student1!", "welcome1!", "passw0rd!", "letmein1!",
}

MAX_SUBJECT = 80
MAX_CLASSES = 60              # more than any timetable, so the table cannot be flooded
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

EMAIL_HINT = ("Use your SDU address: your student number (240103048@sdu.edu.kz), "
              "or for staff your name and surname (aidana.serikova@sdu.edu.kz).")


class AuthError(Exception):
    """A sign-up or sign-in the server refuses, with a message for the form."""

    def __init__(self, message: str, field: str = "email", **values) -> None:
        # in the language of the request (app/i18n.py); the template is the English text
        message = t(message, **values)
        super().__init__(message)
        self.message = message
        self.field = field


class Unconfirmed(Exception):
    """The right password, for an account whose address isn't confirmed yet."""

    def __init__(self, user: dict) -> None:
        super().__init__(user["email"])
        self.user = user


def normalise_email(raw: str) -> str:
    """Return the canonical address, or raise AuthError if it isn't an SDU one."""
    email = (raw or "").strip().lower()
    if not email:
        raise AuthError("Enter your university email.", "email")
    if " " in email:
        raise AuthError("An email address cannot contain spaces.", "email")
    if not EMAIL_RE.match(email) and not STAFF_RE.match(email):
        raise AuthError(EMAIL_HINT, "email")
    return email


def role_of(email: str) -> str:
    """Staff sign in with name.surname@sdu.edu.kz, students with their number."""
    return ROLE_STAFF if STAFF_RE.match(email or "") else ROLE_MEMBER


# A name as people write it: letters of any script (Kazakh and Russian included),
# with spaces, hyphens and apostrophes between them. At least two letters.
NAME_RE = re.compile(r"^[^\W\d_]+(?:[ '’\-][^\W\d_]+)*$")
MAX_NAME = 80


def normalise_name(raw: str | None) -> str:
    """The full name, tidied, or AuthError if it is missing or not a name."""
    name = re.sub(r"\s+", " ", (raw or "").strip())
    if not name:
        raise AuthError("Enter your full name.", "full_name")
    if len(name) > MAX_NAME:
        raise AuthError("A name can be at most {n} characters.", "full_name", n=MAX_NAME)
    if len(re.sub(r"[^\w]|\d|_", "", name)) < 2 or not NAME_RE.match(name):
        raise AuthError("Use letters only, as your name is written: Aidana Serikova.", "full_name")
    return name


def clean_class(subject: str, day: int, start: str, end: str) -> dict:
    """The fields of a class, tidied, or AuthError naming the one that is wrong.
    Whether its room exists is for the caller, who has the directory."""
    subject = re.sub(r"\s+", " ", (subject or "").strip())
    if not subject:
        raise AuthError("Enter the subject.", "subject")
    if len(subject) > MAX_SUBJECT:
        raise AuthError("A subject can be at most {n} characters.", "subject", n=MAX_SUBJECT)
    if day not in range(7):
        raise AuthError("Choose the day of the week.", "day")
    if not TIME_RE.match(start or ""):
        raise AuthError("Enter when the class starts, like 09:00.", "start")
    if not TIME_RE.match(end or ""):
        raise AuthError("Enter when the class ends, like 09:50.", "end")
    if end <= start:
        raise AuthError("A class has to end after it starts.", "end")
    return {"subject": subject, "day": day, "start": start, "end": end}


MAX_EVENT_TITLE = 120
MAX_EVENT_TEXT = 1000
MAX_EVENT_PLACE = 120
EVENT_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})$")
LINK_RE = re.compile(r"^https?://[^\s\"'<>]{1,300}$")


def clean_event(title: str, description: str, place: str, starts: str, ends: str, link: str) -> dict:
    """The fields of an event, tidied, or AuthError naming the one that is wrong.
    Times come from a date-and-time field ('2026-11-14T14:00') and are kept as
    campus time, 'YYYY-MM-DD HH:MM'. Whether its room exists is for the caller."""
    title = re.sub(r"\s+", " ", (title or "").strip())
    description = re.sub(r"[ \t]+", " ", (description or "").strip())
    place = re.sub(r"\s+", " ", (place or "").strip())
    link = (link or "").strip()
    if not title:
        raise AuthError("Give the event a title.", "title")
    if len(title) > MAX_EVENT_TITLE:
        raise AuthError("A title can be at most {n} characters.", "title", n=MAX_EVENT_TITLE)
    if len(description) > MAX_EVENT_TEXT:
        raise AuthError("A description can be at most {n} characters.", "description", n=MAX_EVENT_TEXT)
    if len(place) > MAX_EVENT_PLACE:
        raise AuthError("A place can be at most {n} characters.", "place", n=MAX_EVENT_PLACE)
    times = []
    for value, field, word in ((starts, "starts", "starts"), (ends, "ends", "ends")):
        m = EVENT_TIME_RE.match((value or "").strip())
        try:
            if not m:
                raise ValueError
            datetime.fromisoformat(f"{m[1]}T{m[2]}")
        except ValueError:
            raise AuthError("Give the day and time it starts." if word == "starts"
                            else "Give the day and time it ends.", field) from None
        times.append(f"{m[1]} {m[2]}")
    if times[1] <= times[0]:
        raise AuthError("An event has to end after it starts.", "ends")
    if link and not LINK_RE.match(link):
        raise AuthError("The link has to be a web address, starting with https://", "link")
    return {"title": title, "description": description, "place": place,
            "starts_at": times[0], "ends_at": times[1], "link": link or None}


def search_text(title: str, description: str) -> str:
    return f"{title}\n{description}".casefold()


def student_id(email: str) -> str:
    match = EMAIL_RE.match(email)
    return match.group(1) if match else ""


def password_problems(password: str, email: str = "", translate: bool = False) -> list[str]:
    """Every rule the password breaks, in the order they are shown on the form;
    with `translate`, in the language of the request."""
    problems = []
    if len(password) < MIN_PASSWORD:
        problems.append(("at least {n} characters", MIN_PASSWORD))
    if len(password) > MAX_PASSWORD:
        problems.append(("no more than {n} characters", MAX_PASSWORD))
    if not any(c.isupper() for c in password):
        problems.append("an uppercase letter")
    if not any(c.islower() for c in password):
        problems.append("a lowercase letter")
    if not any(c.isdigit() for c in password):
        problems.append("a digit")
    if not any(c in SPECIALS for c in password):
        problems.append("a special character")
    if any(c.isspace() for c in password):
        problems.append("no spaces")
    sid = student_id(email)
    if sid and sid in password:
        problems.append("something other than your student ID")
    staff = STAFF_RE.match(email or "")
    if staff and any(len(part) >= 3 and part.lower() in password.lower()
                     for part in re.split(r"[.-]", staff.group(1) + "." + staff.group(2))):
        problems.append("something other than your name")
    if password.lower() in BANNED_PASSWORDS:
        problems.append("a password that isn't on the common-password list")
    say = t if translate else (lambda text, **values: text.format(**values))
    return [say(p[0], n=p[1]) if isinstance(p, tuple) else say(p) for p in problems]


def validate_password(password: str, email: str = "") -> None:
    problems = password_problems(password, email, translate=True)
    if problems:
        raise AuthError("Your password needs {list}.", "password", list=", ".join(problems))


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt_hex, digest_hex = stored.split("$")
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(),
                                     bytes.fromhex(salt_hex), int(rounds))
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(digest.hex(), digest_hex)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# The same tables in both dialects: SQLite numbers rows with AUTOINCREMENT,
# Postgres with an identity column. Times are ISO strings in both, so every
# comparison the queries make is the same string comparison.
SQLITE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS users (
        user_id       INTEGER PRIMARY KEY AUTOINCREMENT,
        email         TEXT NOT NULL UNIQUE,
        student_id    TEXT NOT NULL,
        full_name     TEXT,
        password_hash TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        verified_at   TEXT              -- the address proved to be theirs; NULL: not yet
    );
    -- what each administrator did, newest first on /admin: kept with the address,
    -- so it still says who after an account is deleted
    CREATE TABLE IF NOT EXISTS admin_log (
        log_id  INTEGER PRIMARY KEY AUTOINCREMENT,
        at      TEXT NOT NULL,
        user_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
        email   TEXT NOT NULL,
        action  TEXT NOT NULL,          -- e.g. 'room.edit', 'report.done', 'event.delete'
        target  TEXT NOT NULL,          -- what it was done to, as shown: 'F204', 'Library', '#12 F204'
        detail  TEXT                    -- what changed, the answer, the title
    );
    CREATE INDEX IF NOT EXISTS idx_admin_log_at ON admin_log(at);
    -- recent attempts, for the limits on signing in, registering and reporting
    CREATE TABLE IF NOT EXISTS rate_hits (
        key TEXT NOT NULL,              -- e.g. 'login:ip:1.2.3.4', 'report:user:7'
        at  TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_rate_hits ON rate_hits(key, at);
    -- the browser that registered, waiting for the address to be confirmed (maybe on a
    -- phone): it signs in by itself once it is
    CREATE TABLE IF NOT EXISTS pending_logins (
        token_hash TEXT PRIMARY KEY,
        user_id    INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    -- one-time links that prove an address belongs to whoever registered it
    CREATE TABLE IF NOT EXISTS email_verifications (
        token_hash TEXT PRIMARY KEY,
        user_id    INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        -- NULL for a visitor, who is signed in without an account
        user_id    INTEGER REFERENCES users(user_id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
    CREATE TABLE IF NOT EXISTS password_resets (
        token_hash TEXT PRIMARY KEY,
        user_id    INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS classes (
        class_id    INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        subject     TEXT NOT NULL,
        day_of_week INTEGER NOT NULL,   -- 0=Mon .. 6=Sun, as in service_hours
        start_time  TEXT NOT NULL,      -- 'HH:MM', campus time
        end_time    TEXT NOT NULL,
        room_number TEXT NOT NULL       -- rooms.room_number in campus.db
    );
    CREATE INDEX IF NOT EXISTS idx_classes_user ON classes(user_id);
    -- a calendar app's subscription to an account's week. A calendar can't sign in,
    -- so the link carries the token; it reads the timetable and nothing else, and a
    -- new link stops the old one. Kept as it is (not hashed) so the page can show
    -- the link again; it opens no more than the timetable stored beside it.
    CREATE TABLE IF NOT EXISTS calendar_feeds (
        user_id      INTEGER PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
        token        TEXT NOT NULL UNIQUE,
        lead_minutes INTEGER NOT NULL DEFAULT 10,   -- the reminder before each class
        created_at   TEXT NOT NULL
    );
    -- events an administrator adds, for the list of US19; the ones shipped in campus.db stay there
    CREATE TABLE IF NOT EXISTS campus_events (
        event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
        title       TEXT NOT NULL,
        description TEXT NOT NULL,
        place       TEXT NOT NULL,      -- in words, as the event is announced
        room_number TEXT,               -- rooms.room_number in campus.db; NULL: not on the plans
        starts_at   TEXT NOT NULL,      -- 'YYYY-MM-DD HH:MM', campus time
        ends_at     TEXT NOT NULL,
        link        TEXT,               -- the announcement on sdu.edu.kz, if any
        created_by  INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
        created_at  TEXT NOT NULL,
        -- the title and description case-folded, so a word search is one query in
        -- both databases, Cyrillic included, whatever the server's locale
        search_text TEXT NOT NULL DEFAULT '',
        -- copied from elsewhere (app/sdulife.py): 'sdulife' and its id there; NULL: added here
        source      TEXT,
        source_id   TEXT,
        organizer   TEXT,
        synced_at   TEXT,              -- campus time of the copy that last saw it
        -- 1: an administrator corrected its place and times from the poster; a copy keeps them
        corrected   INTEGER NOT NULL DEFAULT 0,
        image       TEXT               -- the poster on SDU Life, for an administrator to read
    );
    CREATE INDEX IF NOT EXISTS idx_campus_events_ends ON campus_events(ends_at);
    CREATE UNIQUE INDEX IF NOT EXISTS idx_campus_events_source ON campus_events(source, source_id);
    -- US23: an account's recent questions and starred rooms; a visitor has neither
    CREATE TABLE IF NOT EXISTS search_history (
        user_id  INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        query    TEXT NOT NULL,
        asked_at TEXT NOT NULL,
        PRIMARY KEY (user_id, query)
    );
    CREATE TABLE IF NOT EXISTS favourites (
        user_id     INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        room_number TEXT NOT NULL,      -- rooms.room_number in campus.db
        added_at    TEXT NOT NULL,
        PRIMARY KEY (user_id, room_number)
    );
    -- US26: an administrator's correction of a room or a service of campus.db, laid
    -- over it every time the campus is loaded. `fields` is JSON: only what changed.
    CREATE TABLE IF NOT EXISTS campus_edits (
        kind       TEXT NOT NULL,       -- 'room' | 'service'
        target_id  TEXT NOT NULL,       -- rooms.room_id / services.service_id in campus.db
        fields     TEXT NOT NULL,
        updated_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (kind, target_id)
    );
    -- US27: a report that a room or a service is shown in the wrong place
    CREATE TABLE IF NOT EXISTS location_reports (
        report_id   INTEGER PRIMARY KEY AUTOINCREMENT,
        kind        TEXT NOT NULL,      -- 'room' | 'service'
        target_id   TEXT NOT NULL,      -- rooms.room_number / services.service_id
        label       TEXT NOT NULL,      -- what the reporter saw it called
        comment     TEXT NOT NULL,
        user_id     INTEGER REFERENCES users(user_id) ON DELETE SET NULL,   -- NULL: a visitor
        created_at  TEXT NOT NULL,
        resolved_at TEXT,
        resolved_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
        developer_at TEXT,              -- handed to the developer: the form can't fix it (a room's place)
        developer_by INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
        reply        TEXT,              -- what the administrator says back to whoever reported it
        status_at    TEXT,              -- when the administrators last moved it on
        seen_at      TEXT,              -- when the reporter last looked at their reports
        outcome      TEXT               -- once done: 'fixed' | 'rejected' (nothing was wrong)
    );
    CREATE INDEX IF NOT EXISTS idx_location_reports_open ON location_reports(resolved_at, created_at);
    CREATE INDEX IF NOT EXISTS idx_location_reports_user ON location_reports(user_id);
"""
POSTGRES_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        user_id       BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        email         TEXT NOT NULL UNIQUE,
        student_id    TEXT NOT NULL,
        full_name     TEXT,
        password_hash TEXT NOT NULL,
        created_at    TEXT NOT NULL,
        verified_at   TEXT)""",
    """CREATE TABLE IF NOT EXISTS admin_log (
        log_id  BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        at      TEXT NOT NULL,
        user_id BIGINT REFERENCES users(user_id) ON DELETE SET NULL,
        email   TEXT NOT NULL,
        action  TEXT NOT NULL,
        target  TEXT NOT NULL,
        detail  TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_admin_log_at ON admin_log(at)",
    """CREATE TABLE IF NOT EXISTS rate_hits (
        key TEXT NOT NULL,
        at  TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_rate_hits ON rate_hits(key, at)",
    """CREATE TABLE IF NOT EXISTS pending_logins (
        token_hash TEXT PRIMARY KEY,
        user_id    BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS email_verifications (
        token_hash TEXT PRIMARY KEY,
        user_id    BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id    BIGINT REFERENCES users(user_id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)",
    """CREATE TABLE IF NOT EXISTS password_resets (
        token_hash TEXT PRIMARY KEY,
        user_id    BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS classes (
        class_id    BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        user_id     BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        subject     TEXT NOT NULL,
        day_of_week INTEGER NOT NULL,
        start_time  TEXT NOT NULL,
        end_time    TEXT NOT NULL,
        room_number TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_classes_user ON classes(user_id)",
    """CREATE TABLE IF NOT EXISTS calendar_feeds (
        user_id      BIGINT PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
        token        TEXT NOT NULL UNIQUE,
        lead_minutes INTEGER NOT NULL DEFAULT 10,
        created_at   TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS campus_events (
        event_id    BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        title       TEXT NOT NULL,
        description TEXT NOT NULL,
        place       TEXT NOT NULL,
        room_number TEXT,
        starts_at   TEXT NOT NULL,
        ends_at     TEXT NOT NULL,
        link        TEXT,
        created_by  BIGINT REFERENCES users(user_id) ON DELETE SET NULL,
        created_at  TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_campus_events_ends ON campus_events(ends_at)",
    # added after the table first went live; a table made since has it already
    "ALTER TABLE campus_events ADD COLUMN IF NOT EXISTS search_text TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE campus_events ADD COLUMN IF NOT EXISTS source TEXT",
    "ALTER TABLE campus_events ADD COLUMN IF NOT EXISTS source_id TEXT",
    "ALTER TABLE campus_events ADD COLUMN IF NOT EXISTS organizer TEXT",
    "ALTER TABLE campus_events ADD COLUMN IF NOT EXISTS synced_at TEXT",
    "ALTER TABLE campus_events ADD COLUMN IF NOT EXISTS corrected INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE campus_events ADD COLUMN IF NOT EXISTS image TEXT",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_campus_events_source ON campus_events(source, source_id)",
    """CREATE TABLE IF NOT EXISTS search_history (
        user_id  BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        query    TEXT NOT NULL,
        asked_at TEXT NOT NULL,
        PRIMARY KEY (user_id, query))""",
    """CREATE TABLE IF NOT EXISTS favourites (
        user_id     BIGINT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        room_number TEXT NOT NULL,
        added_at    TEXT NOT NULL,
        PRIMARY KEY (user_id, room_number))""",
    """CREATE TABLE IF NOT EXISTS campus_edits (
        kind       TEXT NOT NULL,
        target_id  TEXT NOT NULL,
        fields     TEXT NOT NULL,
        updated_by BIGINT REFERENCES users(user_id) ON DELETE SET NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (kind, target_id))""",
    """CREATE TABLE IF NOT EXISTS location_reports (
        report_id   BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
        kind        TEXT NOT NULL,
        target_id   TEXT NOT NULL,
        label       TEXT NOT NULL,
        comment     TEXT NOT NULL,
        user_id     BIGINT REFERENCES users(user_id) ON DELETE SET NULL,
        created_at  TEXT NOT NULL,
        resolved_at TEXT,
        resolved_by BIGINT REFERENCES users(user_id) ON DELETE SET NULL)""",
    "ALTER TABLE location_reports ADD COLUMN IF NOT EXISTS developer_at TEXT",
    "ALTER TABLE location_reports ADD COLUMN IF NOT EXISTS developer_by BIGINT REFERENCES users(user_id) ON DELETE SET NULL",
    "ALTER TABLE location_reports ADD COLUMN IF NOT EXISTS reply TEXT",
    "ALTER TABLE location_reports ADD COLUMN IF NOT EXISTS status_at TEXT",
    "ALTER TABLE location_reports ADD COLUMN IF NOT EXISTS seen_at TEXT",
    "ALTER TABLE location_reports ADD COLUMN IF NOT EXISTS outcome TEXT",
    "CREATE INDEX IF NOT EXISTS idx_location_reports_user ON location_reports(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_location_reports_open ON location_reports(resolved_at, created_at)",
]

# US23: how many recent questions an account keeps, and how many rooms it may star
HISTORY_KEEP = 10
MAX_FAVOURITES = 30

# columns location_reports gained after it first went live, for an SQLite file made before them
REPORT_COLUMNS = {"developer_at": "TEXT", "developer_by": "INTEGER REFERENCES users(user_id) ON DELETE SET NULL",
                  "reply": "TEXT", "status_at": "TEXT", "seen_at": "TEXT", "outcome": "TEXT"}

# columns campus_events gained after it first went live, for an SQLite file made before them
EVENT_COLUMNS = {"search_text": "TEXT NOT NULL DEFAULT ''", "source": "TEXT", "source_id": "TEXT",
                 "organizer": "TEXT", "synced_at": "TEXT", "corrected": "INTEGER NOT NULL DEFAULT 0", "image": "TEXT"}


REPORT_SELECT = ("SELECT r.report_id, r.kind, r.target_id, r.label, r.comment, r.created_at, r.resolved_at,"
                 " r.developer_at, r.reply, r.outcome, u.email AS reported_by, v.email AS resolved_by, w.email AS developer_by"
                 " FROM location_reports r"
                 " LEFT JOIN users u ON u.user_id = r.user_id LEFT JOIN users v ON v.user_id = r.resolved_by"
                 " LEFT JOIN users w ON w.user_id = r.developer_by")

CLASS_FIELDS = ('class_id, subject, day_of_week AS day, start_time AS start, '
                'end_time AS "end", room_number AS room')


class _Postgres:
    """A Postgres connection that takes the store's SQLite-style queries."""

    def __init__(self, conn) -> None:
        self._conn = conn

    def execute(self, sql: str, params: tuple = ()):
        return self._conn.execute(sql.replace("?", "%s"), params)


class UserStore:
    """Users, sessions, reset links and timetables: in SQLite, or in Postgres
    when given a URL."""

    def __init__(self, db_path: str | Path | None = None, database_url: str | None = None) -> None:
        self._pool = None
        if database_url:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            # prepare_threshold=None: a pooled endpoint (PgBouncer, Neon's pooler)
            # cannot keep prepared statements between transactions
            self._pool = ConnectionPool(
                database_url, min_size=1, max_size=4, open=True,
                kwargs={"row_factory": dict_row, "prepare_threshold": None},
                check=ConnectionPool.check_connection)
            with self._connect() as conn:
                # every cold start runs this; the lock keeps two of them from
                # creating the same table at the same moment
                conn.execute("SELECT pg_advisory_xact_lock(4207)")
                # accounts made before addresses were confirmed count as confirmed, once,
                # when the column arrives; afterwards a new account starts unconfirmed
                had_users = conn.execute("SELECT to_regclass('users') AS t").fetchone()["t"] is not None
                had_column = conn.execute(
                    "SELECT 1 FROM information_schema.columns WHERE table_name = 'users'"
                    " AND column_name = 'verified_at'").fetchone() is not None
                if had_users and not had_column:
                    conn.execute("ALTER TABLE users ADD COLUMN verified_at TEXT")
                    conn.execute("UPDATE users SET verified_at = created_at")
                for statement in POSTGRES_SCHEMA:
                    conn.execute(statement)
                self._fill_search_text(conn)
            return
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            self._migrate(conn)
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(campus_events)")}
            if existing:
                for column, kind in EVENT_COLUMNS.items():
                    if column not in existing:
                        conn.execute(f"ALTER TABLE campus_events ADD COLUMN {column} {kind}")
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
            if existing and "verified_at" not in existing:
                conn.execute("ALTER TABLE users ADD COLUMN verified_at TEXT")
                conn.execute("UPDATE users SET verified_at = created_at")
            existing = {r["name"] for r in conn.execute("PRAGMA table_info(location_reports)")}
            if existing:
                for column, kind in REPORT_COLUMNS.items():
                    if column not in existing:
                        conn.execute(f"ALTER TABLE location_reports ADD COLUMN {column} {kind}")
            conn.executescript(SQLITE_SCHEMA)
            self._fill_search_text(conn)

    @staticmethod
    def _fill_search_text(conn) -> None:
        """Events saved before search_text existed get theirs."""
        for row in conn.execute("SELECT event_id, title, description FROM campus_events"
                                " WHERE search_text = ''").fetchall():
            conn.execute("UPDATE campus_events SET search_text = ? WHERE event_id = ?",
                         (search_text(row["title"], row["description"]), row["event_id"]))

    @property
    def backend(self) -> str:
        return "postgres" if self._pool else "sqlite"

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Visitor sessions have no user, so user_id had to stop being NOT NULL.

        SQLite cannot relax a column in place, and a session is disposable, so
        the table is simply rebuilt — everyone signs in again once.
        """
        columns = {r["name"]: r for r in conn.execute("PRAGMA table_info(sessions)")}
        if columns and columns["user_id"]["notnull"]:
            conn.execute("DROP TABLE sessions")

    @contextmanager
    def _connect(self) -> Iterator:
        """One transaction: committed when the block ends, rolled back on an error."""
        if self._pool:
            with self._pool.connection() as conn:
                yield _Postgres(conn)
            return
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------- accounts
    def register(self, email: str, password: str, full_name: str | None, confirm: bool = False):
        """A new account. Without `confirm` it is ready at once (a developer's machine
        with no mail server). With `confirm` it waits for the owner of the address:
        the answer is (user, token), and the token, mailed as a link, opens it.

        An address registered but never confirmed can be registered again: the
        password and name are replaced and a new link goes to the address. So
        whoever typed someone else's address first can't keep it from its owner;
        only the owner's mailbox opens the account."""
        name = normalise_name(full_name)
        email = normalise_email(email)
        validate_password(password, email)
        now = _now().isoformat()
        with self._connect() as conn:
            row = conn.execute("SELECT user_id, verified_at FROM users WHERE email = ?", (email,)).fetchone()
            if row and (row["verified_at"] or not confirm):
                raise AuthError("That account already exists — sign in instead.", "email")
            if row:
                conn.execute("UPDATE users SET full_name = ?, password_hash = ? WHERE user_id = ?",
                             (name, hash_password(password), row["user_id"]))
                # whoever registered it before stops waiting: only this browser signs in
                conn.execute("DELETE FROM pending_logins WHERE user_id = ?", (row["user_id"],))
            else:
                conn.execute(
                    "INSERT INTO users (email, student_id, full_name, password_hash, created_at, verified_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (email, student_id(email), name, hash_password(password), now, None if confirm else now))
        if not confirm:
            return self.authenticate(email, password)
        with self._connect() as conn:
            user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        return self._public(user), self.issue_verification(user["user_id"], force=True)

    # ------------------------------------------------------- the administrators' log
    def log_admin(self, user: dict, action: str, target: str, detail: str | None = None) -> None:
        with self._connect() as conn:
            conn.execute("INSERT INTO admin_log (at, user_id, email, action, target, detail)"
                         " VALUES (?, ?, ?, ?, ?, ?)",
                         (_now().isoformat(), user.get("user_id"), user.get("email") or "—", action,
                          str(target)[:200], (detail or None) and str(detail)[:1000]))

    def admin_log(self, limit: int = 200) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT log_id, at, email, action, target, detail FROM admin_log"
                                " ORDER BY at DESC, log_id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------- rate limits
    def recent_hits(self, key: str, seconds: int) -> int:
        """How many times `key` was recorded in the last `seconds`. In the database,
        so every instance of the site counts the same attempts."""
        since = (_now() - timedelta(seconds=seconds)).isoformat()
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM rate_hits WHERE key = ? AND at > ?",
                               (key, since)).fetchone()
        return int(row["n"])

    def record_hit(self, *keys: str) -> None:
        now = _now()
        with self._connect() as conn:
            for key in keys:
                conn.execute("INSERT INTO rate_hits (key, at) VALUES (?, ?)", (key, now.isoformat()))
            if secrets.randbelow(50) == 0:          # now and then, forget what's a day old
                conn.execute("DELETE FROM rate_hits WHERE at < ?", ((now - timedelta(days=1)).isoformat(),))

    def clear_hits(self, key: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM rate_hits WHERE key = ?", (key,))

    def issue_verification(self, user_id: int, force: bool = False) -> str | None:
        """A one-time link token that confirms the account's address; None when one
        went out under a minute ago (unless `force`), so a form can't flood an inbox."""
        now = _now()
        with self._connect() as conn:
            if not force and conn.execute(
                    "SELECT 1 FROM email_verifications WHERE user_id = ? AND created_at > ?",
                    (user_id, (now - timedelta(seconds=RESET_COOLDOWN_SECONDS)).isoformat())).fetchone():
                return None
            token = secrets.token_urlsafe(32)
            conn.execute("DELETE FROM email_verifications WHERE user_id = ? OR expires_at < ?",
                         (user_id, now.isoformat()))
            conn.execute("INSERT INTO email_verifications (token_hash, user_id, created_at, expires_at)"
                         " VALUES (?, ?, ?, ?)",
                         (_token_hash(token), user_id, now.isoformat(),
                          (now + timedelta(hours=VERIFY_HOURS)).isoformat()))
        return token

    def start_waiting(self, user_id: int) -> str:
        """A secret for the browser that registered (or signed in before confirming):
        with it, that browser is let in once the address is confirmed anywhere."""
        token = secrets.token_urlsafe(32)
        now = _now()
        with self._connect() as conn:
            conn.execute("DELETE FROM pending_logins WHERE expires_at < ?", (now.isoformat(),))
            conn.execute("INSERT INTO pending_logins (token_hash, user_id, created_at, expires_at)"
                         " VALUES (?, ?, ?, ?)",
                         (_token_hash(token), user_id, now.isoformat(),
                          (now + timedelta(hours=VERIFY_HOURS)).isoformat()))
        return token

    def finish_waiting(self, token: str) -> dict | None | bool:
        """The account, once its address is confirmed (the secret is spent); None
        while it is not yet; False when the secret is unknown or expired."""
        if not token:
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT u.* FROM pending_logins p JOIN users u ON u.user_id = p.user_id"
                " WHERE p.token_hash = ? AND p.expires_at > ?",
                (_token_hash(token), _now().isoformat())).fetchone()
            if not row:
                return False
            if not row["verified_at"]:
                return None
            conn.execute("DELETE FROM pending_logins WHERE token_hash = ?", (_token_hash(token),))
        return self._public(row)

    def verify_email(self, token: str) -> dict:
        """Spend a confirmation link: the account opens."""
        expired = AuthError("This link has expired or has already been used. "
                            "Sign in to get a new one.", "token")
        if not token:
            raise expired
        with self._connect() as conn:
            row = conn.execute(
                "SELECT u.* FROM email_verifications v JOIN users u ON u.user_id = v.user_id"
                " WHERE v.token_hash = ? AND v.expires_at > ?",
                (_token_hash(token), _now().isoformat())).fetchone()
            if not row:
                raise expired
            conn.execute("UPDATE users SET verified_at = ? WHERE user_id = ?", (_now().isoformat(), row["user_id"]))
            conn.execute("DELETE FROM email_verifications WHERE user_id = ?", (row["user_id"],))
        return self._public(row)

    def authenticate(self, email: str, password: str) -> dict:
        try:
            email = normalise_email(email)
        except AuthError:
            raise AuthError(EMAIL_HINT, "email") from None
        if not password:
            raise AuthError("Enter your password.", "password")
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            raise AuthError("Email or password is wrong.", "password")
        if not row["verified_at"]:
            raise Unconfirmed(self._public(row))
        return self._public(row)

    # ------------------------------------------------------ deleting an account
    def delete_account(self, user_id: int) -> None:
        """The account and everything that is only its own (sessions, timetable,
        favourites, history, links) go; what others use stays without its name:
        its reports, its corrections, the events it added (ON DELETE SET NULL)."""
        with self._connect() as conn:
            conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))

    # ------------------------------------------------------ password change
    def change_password(self, user_id: int, current: str, new: str,
                        keep_token: str | None = None) -> dict:
        """Change a signed-in account's password. The current one has to be given
        and right; the new one passes the usual rules and differs from it. Every
        other session of the account ends, the one making the change stays."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            if not row:
                raise AuthError("This account no longer exists.", "current_password")
            if not current or not verify_password(current, row["password_hash"]):
                raise AuthError("Your current password is not right.", "current_password")
            try:
                validate_password(new, row["email"])
            except AuthError as err:
                raise AuthError(err.message, "new_password") from None
            if verify_password(new, row["password_hash"]):
                raise AuthError("Choose a password different from the current one.", "new_password")
            conn.execute("UPDATE users SET password_hash = ? WHERE user_id = ?",
                         (hash_password(new), user_id))
            conn.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                         (user_id, _token_hash(keep_token) if keep_token else ""))
        return self._public(row)

    # ------------------------------------------------------- password reset
    def request_reset(self, email: str) -> tuple[dict, str] | None:
        """A one-time reset token for the account, or None when there is no such
        account (or one was issued under a minute ago). The caller answers the
        same way in every case and only mails the token when there is one."""
        email = normalise_email(email)
        now = _now()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if not row:
                return None
            recent = conn.execute(
                "SELECT 1 FROM password_resets WHERE user_id = ? AND created_at > ?",
                (row["user_id"], (now - timedelta(seconds=RESET_COOLDOWN_SECONDS)).isoformat())).fetchone()
            if recent:
                return None
            token = secrets.token_urlsafe(32)
            # a new link replaces any older one
            conn.execute("DELETE FROM password_resets WHERE user_id = ? OR expires_at < ?",
                         (row["user_id"], now.isoformat()))
            conn.execute("INSERT INTO password_resets (token_hash, user_id, created_at, expires_at)"
                         " VALUES (?, ?, ?, ?)",
                         (_token_hash(token), row["user_id"], now.isoformat(),
                          (now + timedelta(minutes=RESET_MINUTES)).isoformat()))
        return self._public(row), token

    def reset_password(self, token: str, password: str) -> dict:
        """Spend a reset token on a new password. Every session of the account
        ends, so whoever knew the old password is signed out too."""
        expired = AuthError("This reset link has expired or has already been used. "
                            "Ask for a new one.", "token")
        if not token:
            raise expired
        with self._connect() as conn:
            row = conn.execute(
                "SELECT u.* FROM password_resets r JOIN users u ON u.user_id = r.user_id"
                " WHERE r.token_hash = ? AND r.expires_at > ?",
                (_token_hash(token), _now().isoformat())).fetchone()
            if not row:
                raise expired
            validate_password(password, row["email"])
            if verify_password(password, row["password_hash"]):
                raise AuthError("Choose a password you haven't used for this account.", "password")
            # the link came to the address, so it is theirs: confirmed too
            conn.execute("UPDATE users SET password_hash = ?, verified_at = COALESCE(verified_at, ?)"
                         " WHERE user_id = ?", (hash_password(password), _now().isoformat(), row["user_id"]))
            conn.execute("DELETE FROM password_resets WHERE user_id = ?", (row["user_id"],))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["user_id"],))
        return self._public(row)

    # ------------------------------------------------------------- sessions
    def start_session(self, user: dict | None = None) -> tuple[str, int]:
        """Open a session. Without a user it is a visitor's session."""
        token = secrets.token_urlsafe(32)
        expires = _now() + timedelta(days=SESSION_DAYS)
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (_now().isoformat(),))
            conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at)"
                         " VALUES (?, ?, ?, ?)",
                         (_token_hash(token), user["user_id"] if user else None,
                          _now().isoformat(), expires.isoformat()))
        return token, SESSION_DAYS * 24 * 3600

    def exists(self, email: str) -> bool:
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone() is not None

    def session_user(self, token: str | None) -> dict | None:
        """Who is on the other end: an account, a visitor, or nobody."""
        if not token:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT s.user_id, u.email, u.student_id, u.full_name"
                " FROM sessions s LEFT JOIN users u ON u.user_id = s.user_id"
                " WHERE s.token_hash = ? AND s.expires_at > ?"
                " AND (s.user_id IS NULL OR u.verified_at IS NOT NULL)",
                (_token_hash(token), _now().isoformat())).fetchone()
        if not row:
            return None
        return dict(GUEST) if row["user_id"] is None else self._public(row)

    def end_session(self, token: str | None) -> None:
        if not token:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    # ------------------------------------------------------------ timetable
    # ------------------------------------------------- calendar subscription
    FEED_LEADS = (5, 10, 15, 30)

    def calendar_feed(self, user_id: int) -> dict:
        """The account's calendar link ({token, lead}), made the first time it is asked for."""
        with self._connect() as conn:
            conn.execute("INSERT INTO calendar_feeds (user_id, token, lead_minutes, created_at)"
                         " VALUES (?, ?, 10, ?) ON CONFLICT (user_id) DO NOTHING",
                         (user_id, secrets.token_urlsafe(32), _now().isoformat()))
            row = conn.execute("SELECT token, lead_minutes FROM calendar_feeds WHERE user_id = ?",
                               (user_id,)).fetchone()
        return {"token": row["token"], "lead": row["lead_minutes"]}

    def set_feed_lead(self, user_id: int, lead: int) -> dict:
        """How long before each class the subscribed calendar reminds; the link stays."""
        if lead not in self.FEED_LEADS:
            raise AuthError("Choose 5, 10, 15 or 30 minutes.", "lead")
        self.calendar_feed(user_id)
        with self._connect() as conn:
            conn.execute("UPDATE calendar_feeds SET lead_minutes = ? WHERE user_id = ?", (lead, user_id))
        return self.calendar_feed(user_id)

    def reset_calendar_feed(self, user_id: int) -> dict:
        """A new link; the old one answers 404 from now on."""
        with self._connect() as conn:
            conn.execute("DELETE FROM calendar_feeds WHERE user_id = ?", (user_id,))
        return self.calendar_feed(user_id)

    def feed_owner(self, token: str) -> dict | None:
        """Whose week a calendar link opens, with its reminder time; None for a link that isn't one."""
        if not token or len(token) > 100:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT user_id, lead_minutes FROM calendar_feeds WHERE token = ?",
                               (token,)).fetchone()
        return {"user_id": row["user_id"], "lead": row["lead_minutes"]} if row else None

    def classes(self, user_id: int) -> list[dict]:
        """One account's week, Monday morning first."""
        with self._connect() as conn:
            rows = conn.execute(f"SELECT {CLASS_FIELDS} FROM classes WHERE user_id = ?"
                                " ORDER BY day_of_week, start_time, class_id", (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def get_class(self, user_id: int, class_id: int) -> dict | None:
        """A class of this account's; somebody else's is the same as none at all."""
        with self._connect() as conn:
            row = conn.execute(f"SELECT {CLASS_FIELDS} FROM classes WHERE class_id = ? AND user_id = ?",
                               (class_id, user_id)).fetchone()
        return dict(row) if row else None

    def add_class(self, user_id: int, fields: dict, room_number: str) -> dict:
        with self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM classes WHERE user_id = ?", (user_id,)).fetchone()
            if count["n"] >= MAX_CLASSES:
                raise AuthError("A timetable can hold at most {n} classes.", "subject", n=MAX_CLASSES)
            row = conn.execute(
                "INSERT INTO classes (user_id, subject, day_of_week, start_time, end_time, room_number)"
                f" VALUES (?, ?, ?, ?, ?, ?) RETURNING {CLASS_FIELDS}",
                (user_id, fields["subject"], fields["day"], fields["start"], fields["end"],
                 room_number)).fetchone()
        return dict(row)

    def update_class(self, user_id: int, class_id: int, fields: dict, room_number: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "UPDATE classes SET subject = ?, day_of_week = ?, start_time = ?, end_time = ?,"
                f" room_number = ? WHERE class_id = ? AND user_id = ? RETURNING {CLASS_FIELDS}",
                (fields["subject"], fields["day"], fields["start"], fields["end"], room_number,
                 class_id, user_id)).fetchone()
        return dict(row) if row else None

    def import_classes(self, user_id: int, entries: list[tuple[dict, str]], replace: bool) -> list[dict]:
        """A week read off a screenshot, saved in one go: in place of the
        timetable there was, or after it. All of it or nothing."""
        with self._connect() as conn:
            if replace:
                conn.execute("DELETE FROM classes WHERE user_id = ?", (user_id,))
            count = conn.execute("SELECT COUNT(*) AS n FROM classes WHERE user_id = ?", (user_id,)).fetchone()
            if count["n"] + len(entries) > MAX_CLASSES:
                raise AuthError("A timetable can hold at most {n} classes.", "classes", n=MAX_CLASSES)
            for fields, room_number in entries:
                conn.execute(
                    "INSERT INTO classes (user_id, subject, day_of_week, start_time, end_time, room_number)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (user_id, fields["subject"], fields["day"], fields["start"], fields["end"], room_number))
        return self.classes(user_id)

    # ---------------------------------------------------------------- events
    EVENT_FIELDS = ("event_id, title, description, place, room_number, starts_at, ends_at, link, source, organizer,"
                    " corrected, image")

    def campus_events(self, after: str | None = None, words: list[str] | tuple = (),
                      start: str | None = None, end: str | None = None) -> list[dict]:
        """The events an administrator added, soonest first, as one query (US20):
        with `after` ('YYYY-MM-DD HH:MM') only those that end after it; every one
        of `words` in the title or the description, any case; and only those that
        overlap `start`..`end` (campus times; `end` is the moment after the last day)."""
        where, args = [], []
        if after:
            where.append("ends_at > ?")
            args.append(after)
        find = "strpos(search_text, ?) > 0" if self._pool else "instr(search_text, ?) > 0"
        for word in words:
            where.append(find)
            args.append(word.casefold())
        if start:
            where.append("ends_at > ?")
            args.append(start)
        if end:
            where.append("starts_at < ?")
            args.append(end)
        sql = f"SELECT {self.EVENT_FIELDS} FROM campus_events"
        if where:
            sql += " WHERE " + " AND ".join(where)
        with self._connect() as conn:
            rows = conn.execute(sql + " ORDER BY starts_at, title", tuple(args)).fetchall()
        return [dict(r) for r in rows]

    def count_events(self, after: str) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM campus_events WHERE ends_at > ?", (after,)).fetchone()
        return row["n"]

    def add_event(self, fields: dict, room_number: str | None, user_id: int) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                "INSERT INTO campus_events (title, description, place, room_number, starts_at, ends_at, link,"
                f" created_by, created_at, search_text) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                f" RETURNING {self.EVENT_FIELDS}",
                (fields["title"], fields["description"], fields["place"], room_number, fields["starts_at"],
                 fields["ends_at"], fields["link"], user_id, _now().isoformat(),
                 search_text(fields["title"], fields["description"]))).fetchone()
        return dict(row)

    def update_event(self, event_id: int, fields: dict, room_number: str | None) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "UPDATE campus_events SET title = ?, description = ?, place = ?, room_number = ?,"
                " starts_at = ?, ends_at = ?, link = ?, search_text = ?"
                f" WHERE event_id = ? AND source IS NULL RETURNING {self.EVENT_FIELDS}",
                (fields["title"], fields["description"], fields["place"], room_number, fields["starts_at"],
                 fields["ends_at"], fields["link"], search_text(fields["title"], fields["description"]),
                 event_id)).fetchone()
        return dict(row) if row else None

    def delete_event(self, event_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute("DELETE FROM campus_events WHERE event_id = ? AND source IS NULL"
                               " RETURNING event_id",
                               (event_id,)).fetchone()
        return row is not None

    def event_image(self, event_id: int) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT image FROM campus_events WHERE event_id = ?", (event_id,)).fetchone()
        return row["image"] if row else None

    def event_source(self, event_id: int) -> str | None:
        """Where an event was copied from, or None: added here, or not there at all."""
        with self._connect() as conn:
            row = conn.execute("SELECT source FROM campus_events WHERE event_id = ?", (event_id,)).fetchone()
        return row["source"] if row else None

    def sync_events(self, source: str, events: list[dict], stamp: str) -> dict:
        """Make the events copied from `source` what it lists now, in one
        transaction: each one, by its id there, added or brought up to date. An
        upcoming one it no longer lists was called off and is deleted; one that has
        started stays, as the source only lists the last weeks. The place, room and
        times an administrator corrected (correct_event) are kept."""
        seen = [e["source_id"] for e in events]
        with self._connect() as conn:
            for e in events:
                conn.execute(
                    "INSERT INTO campus_events (title, description, place, room_number, starts_at, ends_at, link,"
                    " created_at, search_text, source, source_id, organizer, synced_at, image)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (source, source_id) DO UPDATE SET title = excluded.title,"
                    " description = excluded.description,"
                    " place = CASE WHEN campus_events.corrected = 1 THEN campus_events.place ELSE excluded.place END,"
                    " room_number = CASE WHEN campus_events.corrected = 1 THEN campus_events.room_number"
                    " ELSE excluded.room_number END,"
                    " starts_at = CASE WHEN campus_events.corrected = 1 THEN campus_events.starts_at"
                    " ELSE excluded.starts_at END,"
                    " ends_at = CASE WHEN campus_events.corrected = 1 THEN campus_events.ends_at"
                    " ELSE excluded.ends_at END,"
                    " link = excluded.link, search_text = excluded.search_text,"
                    " organizer = excluded.organizer, synced_at = excluded.synced_at, image = excluded.image",
                    (e["title"], e["description"], e["place"], e.get("room_number"), e["starts_at"],
                     e["ends_at"], e["link"], _now().isoformat(), search_text(e["title"], e["description"]),
                     source, e["source_id"], e.get("organizer"), stamp, e.get("image")))
            gone = 0
            if seen:
                marks = ", ".join("?" for _ in seen)
                gone = len(conn.execute(
                    f"DELETE FROM campus_events WHERE source = ? AND starts_at > ? AND source_id NOT IN ({marks})"
                    " RETURNING event_id", (source, stamp[:16], *seen)).fetchall())
        return {"synced": len(events), "removed": gone}

    def correct_event(self, event_id: int, place: str, room_number: str | None,
                      starts_at: str, ends_at: str) -> dict | None:
        """An administrator sets the place, room and times of a copied event from its
        poster; later copies keep them. None when it isn't a copied event."""
        with self._connect() as conn:
            row = conn.execute(
                "UPDATE campus_events SET place = ?, room_number = ?, starts_at = ?, ends_at = ?, corrected = 1"
                f" WHERE event_id = ? AND source IS NOT NULL RETURNING {self.EVENT_FIELDS}",
                (place, room_number, starts_at, ends_at, event_id)).fetchone()
        return dict(row) if row else None

    def uncorrect_event(self, event_id: int) -> bool:
        """The next copy brings the source's place and times back."""
        with self._connect() as conn:
            row = conn.execute("UPDATE campus_events SET corrected = 0 WHERE event_id = ? AND source IS NOT NULL"
                               " RETURNING event_id", (event_id,)).fetchone()
        return row is not None

    def last_sync(self, source: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT MAX(synced_at) AS synced FROM campus_events WHERE source = ?",
                               (source,)).fetchone()
        return row["synced"] if row else None

    def delete_class(self, user_id: int, class_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute("DELETE FROM classes WHERE class_id = ? AND user_id = ?"
                               " RETURNING class_id", (class_id, user_id)).fetchone()
        return row is not None

    # --------------------------------------------- search history, favourites
    def record_search(self, user_id: int, query: str) -> None:
        """US23: keep an account's question; asked again, it moves to the top.
        Only the latest HISTORY_KEEP stay."""
        query = " ".join(query.split())[:200]
        if not query:
            return
        stamp = _now().isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM search_history WHERE user_id = ? AND query = ?", (user_id, query))
            conn.execute("INSERT INTO search_history (user_id, query, asked_at) VALUES (?, ?, ?)",
                         (user_id, query, stamp))
            conn.execute(
                "DELETE FROM search_history WHERE user_id = ? AND query NOT IN"
                " (SELECT query FROM search_history WHERE user_id = ? ORDER BY asked_at DESC LIMIT ?)",
                (user_id, user_id, HISTORY_KEEP))

    def history(self, user_id: int) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT query, asked_at FROM search_history WHERE user_id = ?"
                                " ORDER BY asked_at DESC LIMIT ?", (user_id, HISTORY_KEEP)).fetchall()
        return [dict(r) for r in rows]

    def clear_history(self, user_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM search_history WHERE user_id = ?", (user_id,))

    def favourites(self, user_id: int) -> list[str]:
        """The room numbers an account starred, the first starred first."""
        with self._connect() as conn:
            rows = conn.execute("SELECT room_number FROM favourites WHERE user_id = ?"
                                " ORDER BY added_at, room_number", (user_id,)).fetchall()
        return [r["room_number"] for r in rows]

    def add_favourite(self, user_id: int, room_number: str) -> None:
        with self._connect() as conn:
            if conn.execute("SELECT 1 FROM favourites WHERE user_id = ? AND room_number = ?",
                            (user_id, room_number)).fetchone():
                return
            count = conn.execute("SELECT COUNT(*) AS n FROM favourites WHERE user_id = ?", (user_id,)).fetchone()
            if count["n"] >= MAX_FAVOURITES:
                raise AuthError("You can star at most {n} places.", "room", n=MAX_FAVOURITES)
            conn.execute("INSERT INTO favourites (user_id, room_number, added_at) VALUES (?, ?, ?)",
                         (user_id, room_number, _now().isoformat()))

    def remove_favourite(self, user_id: int, room_number: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("DELETE FROM favourites WHERE user_id = ? AND room_number = ?"
                               " RETURNING room_number", (user_id, room_number)).fetchone()
        return row is not None

    # ---------------------------------------------- US26: corrections to the campus
    def campus_edits(self) -> list[dict]:
        """Every correction an administrator made, as {kind, target_id, fields, ...}."""
        with self._connect() as conn:
            rows = conn.execute("SELECT e.kind, e.target_id, e.fields, e.updated_at, u.email AS updated_by"
                                " FROM campus_edits e LEFT JOIN users u ON u.user_id = e.updated_by"
                                " ORDER BY e.updated_at").fetchall()
        return [{**dict(r), "fields": json.loads(r["fields"])} for r in rows]

    def edits_stamp(self) -> str:
        """Changes whenever a correction is saved or undone: the latest time and the count."""
        with self._connect() as conn:
            row = conn.execute("SELECT MAX(updated_at) AS latest, COUNT(*) AS n FROM campus_edits").fetchone()
        return f"{row['latest'] or ''}#{row['n']}"

    def save_edit(self, kind: str, target_id: str, fields: dict, user_id: int) -> None:
        """Keep a correction; one row per room or service, replaced by the next."""
        with self._connect() as conn:
            conn.execute("DELETE FROM campus_edits WHERE kind = ? AND target_id = ?", (kind, target_id))
            conn.execute("INSERT INTO campus_edits (kind, target_id, fields, updated_by, updated_at)"
                         " VALUES (?, ?, ?, ?, ?)",
                         (kind, target_id, json.dumps(fields, ensure_ascii=False, sort_keys=True),
                          user_id, _now().isoformat()))

    def drop_edit(self, kind: str, target_id: str) -> bool:
        """Undo a correction: the room or service is as campus.db has it again."""
        with self._connect() as conn:
            row = conn.execute("DELETE FROM campus_edits WHERE kind = ? AND target_id = ?"
                               " RETURNING target_id", (kind, target_id)).fetchone()
        return row is not None

    # --------------------------------------------- US27: wrong-location reports
    def add_report(self, kind: str, target_id: str, label: str, comment: str, user_id: int | None) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                "INSERT INTO location_reports (kind, target_id, label, comment, user_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?) RETURNING report_id",
                (kind, target_id, label, comment, user_id, _now().isoformat())).fetchone()
        return self.report(row["report_id"])

    def open_report_like(self, kind: str, target_id: str, comment: str, user_id: int) -> dict | None:
        """The account's own report on the same place, saying the same, still open:
        a second press of Send, or the same report sent again, adds nothing."""
        with self._connect() as conn:
            row = conn.execute(
                REPORT_SELECT + " WHERE r.resolved_at IS NULL AND r.user_id = ? AND r.kind = ?"
                " AND r.target_id = ? AND r.comment = ? ORDER BY r.report_id LIMIT 1",
                (user_id, kind, target_id, comment)).fetchone()
        return dict(row) if row else None

    def report(self, report_id: int) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(REPORT_SELECT + " WHERE r.report_id = ?", (report_id,)).fetchone()
        return dict(row) if row else None

    def reports(self, resolved: bool = False, developer: bool = False) -> list[dict]:
        """Open reports oldest first (the queue to work through); resolved ones newest first.
        `developer`: only the open ones handed to the developer."""
        where = ("r.resolved_at IS NULL AND r.developer_at IS NOT NULL ORDER BY r.developer_at" if developer else
                 "r.resolved_at IS NOT NULL ORDER BY r.resolved_at DESC" if resolved
                 else "r.resolved_at IS NULL ORDER BY r.created_at")
        with self._connect() as conn:
            rows = conn.execute(f"{REPORT_SELECT} WHERE {where} LIMIT 200").fetchall()
        return [dict(r) for r in rows]

    def resolve_report(self, report_id: int, user_id: int, resolved: bool = True,
                       reply: str | None = None, outcome: str = "fixed") -> dict | None:
        """Done, as `outcome` 'fixed' (the place was put right) or 'rejected' (nothing
        was wrong), with a word back to the reporter; or opened again."""
        now = _now().isoformat()
        with self._connect() as conn:
            row = conn.execute("UPDATE location_reports SET resolved_at = ?, resolved_by = ?, reply = ?, status_at = ?,"
                               " outcome = ? WHERE report_id = ? RETURNING report_id",
                               (now if resolved else None, user_id if resolved else None,
                                (reply or None) if resolved else None, now,
                                outcome if resolved else None, report_id)).fetchone()
        return self.report(report_id) if row else None

    def hand_to_developer(self, report_id: int, user_id: int, handed: bool = True) -> dict | None:
        """A report the administrators' form can't settle (a room on another floor, in
        another place): it stays open, marked for the developer, until it is done."""
        with self._connect() as conn:
            row = conn.execute("UPDATE location_reports SET developer_at = ?, developer_by = ?, status_at = ?"
                               " WHERE report_id = ? RETURNING report_id",
                               (_now().isoformat() if handed else None, user_id if handed else None,
                                _now().isoformat(), report_id)).fetchone()
        return self.report(report_id) if row else None

    def my_reports(self, user_id: int) -> list[dict]:
        """The reports an account sent, newest first, as the sender sees them: what
        it is about, what they wrote, where it stands and the administrators' word.
        `unread`: moved on since they last looked."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT report_id, kind, target_id, label, comment, created_at, developer_at, resolved_at,"
                " reply, status_at, seen_at, outcome FROM location_reports WHERE user_id = ?"
                " ORDER BY created_at DESC LIMIT 50", (user_id,)).fetchall()
        out = []
        for r in rows:
            r = dict(r)
            # done before fixed and rejected were told apart: plain "done"
            status = (r["outcome"] or "done") if r["resolved_at"] else "developer" if r["developer_at"] else "sent"
            out.append({"report_id": r["report_id"], "kind": r["kind"], "target_id": r["target_id"],
                        "label": r["label"], "comment": r["comment"], "created_at": r["created_at"],
                        "status": status, "status_at": r["status_at"], "reply": r["reply"],
                        "unread": bool(r["status_at"] and (not r["seen_at"] or r["seen_at"] < r["status_at"]))})
        return out

    def unread_reports(self, user_id: int) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM location_reports WHERE user_id = ? AND status_at IS NOT NULL"
                               " AND (seen_at IS NULL OR seen_at < status_at)", (user_id,)).fetchone()
        return int(row["n"])

    def mark_reports_seen(self, user_id: int) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE location_reports SET seen_at = ? WHERE user_id = ?", (_now().isoformat(), user_id))

    def delete_report(self, report_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute("DELETE FROM location_reports WHERE report_id = ? RETURNING report_id",
                               (report_id,)).fetchone()
        return row is not None

    @staticmethod
    def _public(row) -> dict:
        return {"user_id": row["user_id"], "email": row["email"],
                "student_id": row["student_id"], "full_name": row["full_name"],
                "role": role_of(row["email"])}


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def default_db_path(base_dir: Path) -> Path:
    if os.environ.get("CAMPUS_USERS_DB"):
        return Path(os.environ["CAMPUS_USERS_DB"])
    if os.environ.get("VERCEL"):
        # the deployment's own files are read-only; /tmp is the one writable
        # place, and it does not outlive the instance — set DATABASE_URL
        return Path("/tmp/users.db")
    return base_dir / "data" / "users.db"


def database_url() -> str | None:
    """The Postgres the accounts live in on a deployment, if one is attached.
    Vercel's Neon integration and most hosts name it one of these."""
    for key in ("CAMPUS_DATABASE_URL", "DATABASE_URL", "POSTGRES_URL"):
        if os.environ.get(key):
            return os.environ[key]
    return None


def seed_account(store: UserStore, spec: str, full_name: str | None = None) -> str | None:
    """Make sure one fixed account exists, and return its address.

    Free hosting plans have no persistent disk: the filesystem is wiped every
    time the service restarts, which on a free plan happens whenever it wakes
    from sleep. Accounts created through the sign-up form would disappear with
    it, and a link shared with someone would stop letting them back in. Setting
    CAMPUS_SEED_ACCOUNT to "<email>:<password>" keeps one account alive across
    restarts; everything else about it is an ordinary account.

    A spec that breaks the email or password rules is reported and ignored
    rather than taking the whole deployment down.
    """
    email, _, password = (spec or "").partition(":")
    if not email or not password:
        return None
    try:
        email = normalise_email(email)
        if not store.exists(email):
            # every account has a name; the seeded one gets a plain one unless
            # CAMPUS_SEED_NAME gives it a real one
            store.register(email, password, full_name or "SDU Student")
        return email
    except AuthError as err:
        logging.getLogger(__name__).warning("CAMPUS_SEED_ACCOUNT ignored: %s", err.message)
        return None
