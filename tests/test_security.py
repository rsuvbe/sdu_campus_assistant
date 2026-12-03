"""
Security checks found missing after Sprint 7 (2026-12-03), one test per finding:

  1. A new account had to prove its address is theirs: anyone could register any
     free @sdu.edu.kz address and sign in at once, and administrators are named
     by address (CAMPUS_ADMINS).
  2. Nothing limited attempts: passwords could be guessed without end, and a
     script could fill the administrators' report list or someone's inbox.
  3. No security headers: the administrators' page could be framed by another site.
"""
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.auth import UserStore
from app.main import app, users

OWNER = "aliya.zhunis@sdu.edu.kz"
PASSWORD = "Campus#2026"
OTHER_PASSWORD = "Stolen#2026x"


@pytest.fixture()
def letters(monkeypatch):
    """The live site: mail set up, a public address. Every confirmation letter lands here."""
    sent = []
    monkeypatch.setattr(main, "mail_configured", lambda: True)
    monkeypatch.setattr(main, "PUBLIC_URL", "https://campus.example")
    monkeypatch.setattr(main, "send_verify_link", lambda email, link, hours: sent.append((email, link)))
    monkeypatch.setattr(main, "send_reset_link", lambda email, link, minutes: sent.append((email, link)))
    with users._connect() as conn:
        conn.execute("DELETE FROM users WHERE email = ?", (OWNER,))
    yield sent
    with users._connect() as conn:
        conn.execute("DELETE FROM users WHERE email = ?", (OWNER,))


def _token(link: str) -> str:
    assert link.startswith("https://campus.example/login?mode=verify#verify="), link
    return link.split("#verify=", 1)[1]


def test_a_new_account_opens_only_from_the_link_mailed_to_its_address(letters):
    c = TestClient(app)
    res = c.post("/api/auth/register", json={"email": OWNER, "password": PASSWORD, "full_name": "Aliya Zhunis"})
    assert res.status_code == 200 and res.json()["confirm"] == "email" and "user" not in res.json()
    assert OWNER in res.json()["message"]
    assert c.get("/api/auth/me").status_code == 401                    # not signed in yet
    assert [e for e, _ in letters] == [OWNER]
    # signing in before confirming says so, and sends no second letter within a minute
    res = c.post("/api/auth/login", json={"email": OWNER, "password": PASSWORD})
    assert res.status_code == 400 and res.json()["detail"]["confirm"] is True
    assert len(letters) == 1
    # the link opens it, signed in, once
    token = _token(letters[0][1])
    res = c.post("/api/auth/verify", json={"token": token})
    assert res.status_code == 200 and res.json()["user"]["email"] == OWNER
    assert c.get("/api/auth/me").json()["user"]["email"] == OWNER
    assert TestClient(app).post("/api/auth/verify", json={"token": token}).status_code == 400
    assert TestClient(app).post("/api/auth/login", json={"email": OWNER, "password": PASSWORD}).status_code == 200


def test_whoever_types_someone_elses_address_first_cannot_keep_it(letters, monkeypatch):
    """The squatter registers the address; its owner registers again with their own
    password. The new link goes to the owner's mailbox, the squatter's password and
    link stop working, and only the owner gets in."""
    squatter = TestClient(app)
    squatter.post("/api/auth/register", json={"email": OWNER, "password": OTHER_PASSWORD, "full_name": "Not Aliya"})
    first_link = letters[-1][1]
    owner = TestClient(app)
    res = owner.post("/api/auth/register", json={"email": OWNER, "password": PASSWORD, "full_name": "Aliya Zhunis"})
    assert res.json()["confirm"] == "email"
    assert squatter.post("/api/auth/verify", json={"token": _token(first_link)}).status_code == 400
    assert owner.post("/api/auth/verify", json={"token": _token(letters[-1][1])}).status_code == 200
    assert TestClient(app).post("/api/auth/login", json={"email": OWNER, "password": OTHER_PASSWORD}).status_code == 400
    me = owner.get("/api/auth/me").json()["user"]
    assert me["full_name"] == "Aliya Zhunis"
    # a confirmed address can't be registered again
    again = TestClient(app).post("/api/auth/register", json={"email": OWNER, "password": OTHER_PASSWORD,
                                                              "full_name": "Not Aliya"})
    assert again.status_code == 400 and again.json()["detail"]["field"] == "email"


def test_an_unconfirmed_administrator_address_gets_no_administration(letters, monkeypatch):
    monkeypatch.setattr(main, "ADMINS", {OWNER})
    c = TestClient(app)
    c.post("/api/auth/register", json={"email": OWNER, "password": OTHER_PASSWORD, "full_name": "Not Aliya"})
    assert c.get("/api/admin/reports").status_code == 401
    assert c.post("/api/auth/login", json={"email": OWNER, "password": OTHER_PASSWORD}).status_code == 400
    assert c.get("/admin", follow_redirects=False).status_code == 303


def test_a_password_reset_link_also_confirms_the_address(letters):
    TestClient(app).post("/api/auth/register", json={"email": OWNER, "password": PASSWORD, "full_name": "Aliya Zhunis"})
    c = TestClient(app)
    assert c.post("/api/auth/forgot", json={"email": OWNER}).json()["delivery"] == "email"
    token = letters[-1][1].split("#reset=", 1)[1]
    assert c.post("/api/auth/reset", json={"token": token, "password": "Library!2027"}).status_code == 200
    assert TestClient(app).post("/api/auth/login", json={"email": OWNER, "password": "Library!2027"}).status_code == 200


def test_without_a_mail_server_an_account_opens_at_once_as_before():
    """A developer's machine: nothing to confirm with, so no waiting."""
    assert not main.confirm_addresses()
    c = TestClient(app)
    with users._connect() as conn:
        conn.execute("DELETE FROM users WHERE email = ?", ("240109991@sdu.edu.kz",))
    res = c.post("/api/auth/register", json={"email": "240109991@sdu.edu.kz", "password": PASSWORD,
                                                  "full_name": "Test Student"})
    assert res.json()["user"]["email"] == "240109991@sdu.edu.kz"
    assert c.get("/api/auth/me").status_code == 200


def test_accounts_made_before_confirmation_existed_stay_open(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE users (user_id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE,"
                 " student_id TEXT NOT NULL, full_name TEXT, password_hash TEXT NOT NULL, created_at TEXT NOT NULL)")
    from app.auth import hash_password
    conn.execute("INSERT INTO users (email, student_id, full_name, password_hash, created_at)"
                 " VALUES ('240103048@sdu.edu.kz', '240103048', 'Old One', ?, '2026-10-01T10:00:00')",
                 (hash_password(PASSWORD),))
    conn.commit(); conn.close()
    store = UserStore(path)
    assert store.authenticate("240103048@sdu.edu.kz", PASSWORD)["email"] == "240103048@sdu.edu.kz"
    # and the column is not filled again on the next start: a new unconfirmed account stays unconfirmed
    store.register("240103049@sdu.edu.kz", PASSWORD, "New One", confirm=True)
    store = UserStore(path)
    from app.auth import Unconfirmed
    with pytest.raises(Unconfirmed):
        store.authenticate("240103049@sdu.edu.kz", PASSWORD)


# ------------------------------------------------------------------ 2. limits on attempts
@pytest.fixture()
def limits(monkeypatch):
    monkeypatch.setattr(main, "RATE_LIMITS", True)
    with users._connect() as conn:
        conn.execute("DELETE FROM rate_hits")
    yield main.LIMITS
    with users._connect() as conn:
        conn.execute("DELETE FROM rate_hits")


def _account(email: str) -> TestClient:
    c = TestClient(app)
    with users._connect() as conn:
        conn.execute("DELETE FROM users WHERE email = ?", (email,))
    assert c.post("/api/auth/register", json={"email": email, "password": PASSWORD,
                                              "full_name": "Test Student"}).status_code == 200
    return c


def test_a_password_cannot_be_guessed_by_the_thousand(limits):
    email = "240109992@sdu.edu.kz"
    _account(email)
    tries, _ = limits["login:email"]
    c = TestClient(app)
    for _ in range(tries):
        assert c.post("/api/auth/login", json={"email": email, "password": "Wrong#2026x"}).status_code == 400
    res = c.post("/api/auth/login", json={"email": email, "password": "Wrong#2026x"})
    assert res.status_code == 429 and "Wait 15 minutes" in res.json()["detail"]["message"]
    # the right password waits too: otherwise the limit tells a guesser when it hit
    assert c.post("/api/auth/login", json={"email": email, "password": PASSWORD}).status_code == 429
    # another address from another network is not held up
    other = TestClient(app, headers={"x-vercel-forwarded-for": "10.0.0.9"})
    _account("240109993@sdu.edu.kz")
    assert other.post("/api/auth/login", json={"email": "240109993@sdu.edu.kz", "password": PASSWORD}).status_code == 200


def test_a_successful_sign_in_starts_the_count_again(limits):
    email = "240109994@sdu.edu.kz"
    _account(email)
    c = TestClient(app)
    for _ in range(limits["login:email"][0] - 1):
        c.post("/api/auth/login", json={"email": email, "password": "Wrong#2026x"})
    assert c.post("/api/auth/login", json={"email": email, "password": PASSWORD}).status_code == 200
    assert users.recent_hits(f"login:email:{email}", 900) == 0


def test_one_network_cannot_guess_across_many_addresses(limits, monkeypatch):
    monkeypatch.setitem(main.LIMITS, "login:ip", (3, 900))
    c = TestClient(app, headers={"x-vercel-forwarded-for": "10.0.0.7"})
    for n in range(3):
        c.post("/api/auth/login", json={"email": f"24010998{n}@sdu.edu.kz", "password": "Wrong#2026x"})
    assert c.post("/api/auth/login", json={"email": "240109989@sdu.edu.kz", "password": "x"}).status_code == 429


def test_registering_and_reset_links_are_limited_per_network(limits, monkeypatch):
    monkeypatch.setitem(main.LIMITS, "register:ip", (2, 3600))
    monkeypatch.setitem(main.LIMITS, "forgot:ip", (2, 3600))
    c = TestClient(app, headers={"x-vercel-forwarded-for": "10.0.0.8"})
    for _ in range(2):
        c.post("/api/auth/register", json={"email": "bad", "password": "x"})
        c.post("/api/auth/forgot", json={"email": "240109990@sdu.edu.kz"})
    assert c.post("/api/auth/register", json={"email": "bad", "password": "x"}).status_code == 429
    assert c.post("/api/auth/forgot", json={"email": "240109990@sdu.edu.kz"}).status_code == 429


def test_reports_cannot_flood_the_administrators(limits, monkeypatch):
    monkeypatch.setitem(main.LIMITS, "report:user", (2, 3600))
    monkeypatch.setitem(main.LIMITS, "report:ip", (3, 3600))
    c = _account("240109995@sdu.edu.kz")
    body = {"kind": "room", "target": "F204", "comment": "Wrong floor."}
    # (each says something new: the same report again is not stored at all)
    assert [c.post("/api/reports", json={**body, "comment": f"Wrong floor ({i})."}).status_code
            for i in range(3)] == [201, 201, 429]
    # visitors share their network's allowance, however many sessions they open
    v = TestClient(app, headers={"x-vercel-forwarded-for": "10.0.0.6"})
    v.post("/api/auth/guest")
    codes = [v.post("/api/reports", json=body).status_code for _ in range(3)]
    v2 = TestClient(app, headers={"x-vercel-forwarded-for": "10.0.0.6"})
    v2.post("/api/auth/guest")
    assert codes == [201, 201, 201] and v2.post("/api/reports", json=body).status_code == 429
    with users._connect() as conn:
        conn.execute("DELETE FROM location_reports")


# ------------------------------------------------------------------ 3. headers
@pytest.mark.parametrize("path", ["/login", "/api/health", "/static/app.js?v=1", "/no-such-page"])
def test_every_answer_carries_the_security_headers(path):
    res = TestClient(app).get(path, follow_redirects=False)
    assert res.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in res.headers["content-security-policy"]
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in res.headers["permissions-policy"]


def test_the_browser_that_registered_opens_by_itself_when_the_phone_confirms(letters):
    """Registered on a laptop, confirmed from the letter on a phone: the laptop,
    which keeps asking, is signed in as soon as the address is confirmed."""
    laptop = TestClient(app)
    res = laptop.post("/api/auth/register", json={"email": OWNER, "password": PASSWORD, "full_name": "Aliya Zhunis"})
    wait = res.json()["wait"]
    assert laptop.post("/api/auth/wait", json={"token": wait}).json() == {"waiting": True}
    assert laptop.get("/api/auth/me").status_code == 401
    phone = TestClient(app)
    assert phone.post("/api/auth/verify", json={"token": _token(letters[-1][1])}).status_code == 200
    res = laptop.post("/api/auth/wait", json={"token": wait})
    assert res.json()["user"]["email"] == OWNER
    assert laptop.get("/api/auth/me").json()["user"]["email"] == OWNER
    # the secret is spent; a made-up one gets nothing
    assert laptop.post("/api/auth/wait", json={"token": wait}).status_code == 400
    assert TestClient(app).post("/api/auth/wait", json={"token": "made-up"}).status_code == 400


def test_a_squatter_waiting_on_an_address_is_dropped_when_its_owner_registers(letters):
    squatter = TestClient(app)
    wait = squatter.post("/api/auth/register", json={"email": OWNER, "password": OTHER_PASSWORD,
                                                     "full_name": "Not Aliya"}).json()["wait"]
    owner = TestClient(app)
    mine = owner.post("/api/auth/register", json={"email": OWNER, "password": PASSWORD,
                                                  "full_name": "Aliya Zhunis"}).json()["wait"]
    owner.post("/api/auth/verify", json={"token": _token(letters[-1][1])})
    assert squatter.post("/api/auth/wait", json={"token": wait}).status_code == 400
    assert squatter.get("/api/auth/me").status_code == 401
    assert TestClient(app).post("/api/auth/wait", json={"token": mine}).json()["user"]["email"] == OWNER


def test_signing_in_before_confirming_waits_too(letters):
    TestClient(app).post("/api/auth/register", json={"email": OWNER, "password": PASSWORD, "full_name": "Aliya Zhunis"})
    c = TestClient(app)
    detail = c.post("/api/auth/login", json={"email": OWNER, "password": PASSWORD}).json()["detail"]
    assert detail["confirm"] and detail["wait"]
    TestClient(app).post("/api/auth/verify", json={"token": _token(letters[-1][1])})
    assert c.post("/api/auth/wait", json={"token": detail["wait"]}).json()["user"]["email"] == OWNER


# ------------------------------------------------------------------ 4. deleting your own account
def test_an_account_can_be_deleted_by_its_owner_with_the_password(student_with_things):
    c, user = student_with_things
    with users._connect() as conn:                                       # there is something to delete
        for table in ("sessions", "classes", "favourites", "search_history"):
            n = conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE user_id = ?", (user["user_id"],)).fetchone()["n"]
            assert n > 0, table
    res = c.post("/api/profile/delete", json={"password": "Wrong#2026x"})
    assert res.status_code == 400 and res.json()["detail"]["field"] == "delete_password"
    assert c.get("/api/auth/me").status_code == 200                       # nothing happened
    res = c.post("/api/profile/delete", json={"password": PASSWORD})
    assert res.status_code == 200 and res.json()["ok"]
    assert c.get("/api/auth/me").status_code == 401                       # signed out
    assert TestClient(app).post("/api/auth/login", json={"email": user["email"], "password": PASSWORD}).status_code == 400
    with users._connect() as conn:
        for table in ("sessions", "classes", "favourites", "search_history"):
            n = conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE user_id = ?", (user["user_id"],)).fetchone()["n"]
            assert n == 0, table
        report = conn.execute("SELECT user_id, comment FROM location_reports WHERE comment = 'Left behind.'").fetchone()
    assert report["user_id"] is None                                     # the report stays, nameless
    # the address is free again
    again = TestClient(app).post("/api/auth/register", json={"email": user["email"], "password": PASSWORD,
                                                            "full_name": "Test Student"})
    assert again.status_code == 200
    with users._connect() as conn:
        conn.execute("DELETE FROM location_reports WHERE comment = 'Left behind.'")


def test_a_visitor_or_a_stranger_deletes_nothing():
    v = TestClient(app)
    v.post("/api/auth/guest")
    assert v.post("/api/profile/delete", json={"password": PASSWORD}).status_code == 403
    assert TestClient(app).post("/api/profile/delete", json={"password": PASSWORD}).status_code == 401


def test_guessing_the_password_through_delete_is_limited(limits):
    c = _account("240109996@sdu.edu.kz")
    for _ in range(limits["login:email"][0]):
        c.post("/api/profile/delete", json={"password": "Wrong#2026x"})
    assert c.post("/api/profile/delete", json={"password": PASSWORD}).status_code == 429
    assert c.get("/api/auth/me").status_code == 200


@pytest.fixture()
def student_with_things():
    c = _account("240109997@sdu.edu.kz")
    user = c.get("/api/auth/me").json()["user"]
    c.post("/api/schedule", json={"subject": "Calculus", "day": 0, "start": "09:00", "end": "09:50", "room": "F204"})
    c.put("/api/favourites/F204")
    c.get("/api/search", params={"q": "F204"})
    c.post("/api/reports", json={"kind": "room", "target": "F204", "comment": "Left behind."})
    return c, user


# ------------------------------------------------------------------ 5. only the site's own scripts run
def test_every_inline_script_of_every_page_in_every_language_is_allowed_and_no_other():
    """The policy names each inline script by its hash. If a page's script or the
    translations change, the hash is read again at start-up; this checks nothing
    slipped through: every <script> without src on every page, in every language,
    is one the policy allows, and an injected one would not be."""
    import base64, hashlib, re
    from app.i18n import LANGS
    policy = main.content_security_policy()
    script_src = next(d for d in policy.split("; ") if d.startswith("script-src "))
    assert "'unsafe-inline'" not in script_src and "'unsafe-eval'" not in script_src
    c = TestClient(app)
    c.post("/api/auth/guest")
    for lang in LANGS:
        c.cookies.set("sdu-lang", lang)
        for path in ["/login", "/", "/events", "/schedule", "/profile", "/no-such-page"]:
            html = c.get(path).text
            for body in re.findall(r"<script>(.*?)</script>", html, re.S):
                digest = "'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'"
                assert digest in script_src, (lang, path, body[:60])
    injected = "'sha256-" + base64.b64encode(hashlib.sha256(b"alert(1)").digest()).decode() + "'"
    assert injected not in script_src


def test_the_fonts_are_the_sites_own_and_nothing_loads_from_google():
    import pathlib
    static = pathlib.Path(main.STATIC_DIR)
    for page in static.glob("*.html"):
        assert "fonts.googleapis" not in page.read_text() and "fonts.gstatic" not in page.read_text(), page.name
    css = (static / "fonts" / "onest.css").read_text()
    for name in set(re.findall(r"/static/fonts/(onest-[a-z-]+\.woff2)", css)):
        assert (static / "fonts" / name).read_bytes()[:4] == b"wOF2", name
    assert "cyrillic-ext" in css                                      # the Kazakh letters
    policy = main.content_security_policy()
    assert "font-src 'self'" in policy and "googleapis" not in policy


# ------------------------------------------------------------------ 6. what the administrators did
def test_every_administrators_change_is_in_the_log_with_who_and_what(monkeypatch):
    admin_email = "240170001@sdu.edu.kz"
    monkeypatch.setattr(main, "ADMINS", {admin_email})
    admin = _account(admin_email)
    student = _account("240109998@sdu.edu.kz")
    with users._connect() as conn:
        conn.execute("DELETE FROM admin_log")
    room = admin.get("/api/admin/rooms").json()["rooms"][0]
    admin.put(f"/api/admin/rooms/{room['code']}", json={"name": "Logged room", "purpose": room["purpose"] or "",
                                                       "type": room["type"]})
    admin.delete(f"/api/admin/rooms/{room['code']}/edit")
    student.post("/api/reports", json={"kind": "room", "target": "F204", "comment": "Wrong floor."})
    rid = admin.get("/api/admin/reports").json()["reports"][0]["report_id"]
    admin.post(f"/api/admin/reports/{rid}/developer", json={"developer": True})
    admin.post(f"/api/admin/reports/{rid}/resolve", json={"resolved": True, "reply": "Moved it."})
    admin.delete(f"/api/admin/reports/{rid}")
    entries = admin.get("/api/admin/log").json()["entries"]
    assert [e["action"] for e in entries] == ["report.delete", "report.done", "report.developer",
                                              "room.undo", "room.edit"]          # newest first
    assert all(e["email"] == admin_email for e in entries)
    assert entries[4]["target"] == room["code"] and entries[4]["detail"] == "name"
    assert entries[1]["detail"] == "Moved it." and entries[0]["target"] == f"#{rid} F204"
    # only administrators read it, and it outlives the account
    assert student.get("/api/admin/log").status_code == 403
    admin.post("/api/profile/delete", json={"password": PASSWORD})
    assert users.admin_log()[0]["email"] == admin_email
    with users._connect() as conn:
        conn.execute("DELETE FROM admin_log")
