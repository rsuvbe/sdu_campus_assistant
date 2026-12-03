"""
Sprint 7, checked story by story against the story sheet (Новая таблица.xlsx):
every responsibility, QA scenario and (Pass)/(Fail) test script of US25 to US28,
and the maintenance tasks a program can check.

  US25 Step-Free Route Option               US26 Admin Page for Rooms and Services
  US27 Report a Wrong Location              US28 Error Handling and Performance Pass

US25 needs lifts. The university's plans show none, so the campus as shipped
has no step-free way between floors and every such request is refused with the
nearest alternative. The lift cases run on a copy of campus.db with one lift
added at the far end of the Block D wing, the way a surveyed lift will be added.
"""
import json
import shutil
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.auth import UserStore
from app.engine import CampusIndex
from app.floorplan import CampusMap
from app.main import BASE_DIR, app, index, users
from app.routing import Router

STATIC = BASE_DIR / "static"
APP_JS = (STATIC / "app.js").read_text()
ADMIN_JS = (STATIC / "admin.js").read_text()
PASSWORD = "Campus#2026"
ADMIN = "240170001@sdu.edu.kz"
STAIR_WORDS = ("stair", "steps", "лестниц", "ступен", "баспалдақ")

# the surveyed lifts (2026-12-02): one at the start of each wing from D to I,
# the same name on each of the three floors it stops at
LIFT_NAMES = {f"lift at the start of the Block {b} wing" for b in "DEFGHI"}
# a ramp a survey might add, for the ramp test
RAMP = [("RAMP_D1", "D-1", 745.0, 650.0), ("RAMP_D2", "D-2", 683.0, 726.0)]


def someone(number: int, email: str | None = None) -> TestClient:
    c = TestClient(app)
    email = email or f"24070{number:04d}@sdu.edu.kz"
    res = c.post("/api/auth/register", json={"email": email, "password": PASSWORD, "full_name": "Aidana Serikova"})
    if res.status_code != 200:
        res = c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200, res.text
    return c


def visitor() -> TestClient:
    c = TestClient(app)
    assert c.post("/api/auth/guest").status_code == 200
    return c


@pytest.fixture(scope="module")
def counter():
    return iter(range(1000, 9000))


@pytest.fixture()
def student(counter):
    return someone(next(counter))


@pytest.fixture()
def admin(monkeypatch):
    monkeypatch.setattr(main, "ADMINS", {ADMIN})
    return someone(0, ADMIN)


@pytest.fixture(autouse=True)
def clean_campus():
    """Every test starts from campus.db as shipped, with no correction and no report."""
    def wipe():
        with users._connect() as conn:
            conn.execute("DELETE FROM campus_edits")
            conn.execute("DELETE FROM location_reports")
        main.reload_campus()
    wipe()
    yield
    wipe()


@pytest.fixture(scope="module")
def lift_db(tmp_path_factory):
    """The campus as shipped: its lifts are in campus.db."""
    path = tmp_path_factory.mktemp("lift") / "campus.db"
    shutil.copy(BASE_DIR / "data" / "campus.db", path)
    return path


def without_lifts(path):
    """A copy of the campus with no lift at all: the case with no step-free way."""
    shutil.copy(BASE_DIR / "data" / "campus.db", path)
    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM landmarks WHERE type = 'elevator'")
    conn.commit()
    conn.close()
    return path


@pytest.fixture(scope="module")
def liftless(tmp_path_factory):
    return build(without_lifts(tmp_path_factory.mktemp("nolift") / "campus.db"))


@pytest.fixture()
def liftless_site(monkeypatch, tmp_path):
    monkeypatch.setattr(main, "DB_PATH", without_lifts(tmp_path / "campus.db"))
    main.reload_campus()
    yield
    monkeypatch.undo()
    main.reload_campus()


def build(db) -> CampusIndex:
    idx = CampusIndex.load(db)
    drawing = CampusMap(idx)
    idx.attach_map(drawing)
    idx.attach_router(Router(idx, drawing))
    return idx


@pytest.fixture(scope="module")
def lifted(lift_db):
    return build(lift_db)


@pytest.fixture()
def lifted_site(monkeypatch, lift_db):
    """The running site with the surveyed lift: the API answers from it."""
    monkeypatch.setattr(main, "DB_PATH", lift_db)
    main.reload_campus()
    yield
    monkeypatch.undo()
    main.reload_campus()


def no_stairs(route: dict) -> None:
    assert not route.get("step_free_none"), route["summary"]
    assert all(m["lift"] for m in route["stairs"]), "a floor change by stairs"
    text = " ".join(route["steps"]).lower()
    assert not any(w in text for w in STAIR_WORDS), route["steps"]


# =========================================================== US25 Step-Free Route
def test_us25_responsibility_stairs_lifts_and_ramps_are_marked_on_the_graph(lifted):
    kinds = {edge["kind"] for edges in lifted.router.adj.values() for _, _, edge in edges}
    assert {"stairs", "lift"} <= kinds
    # every edge between two floors says which it is
    for a, edges in lifted.router.adj.items():
        for b, _, edge in edges:
            if lifted.router.nodes[a]["floor"] != lifted.router.nodes[b]["floor"]:
                assert edge["kind"] in ("stairs", "lift")
    assert {info["name"] for info in lifted.router.lifts.values()} == LIFT_NAMES
    for name in LIFT_NAMES:
        floors = sorted(lifted.router.nodes[n]["floor"] for n, info in lifted.router.lifts.items()
                        if info["name"] == name)
        assert floors == [1, 2, 3], name


def test_us25_task_a_ramp_joins_floors_without_a_step(tmp_path):
    db = tmp_path / "campus.db"
    without_lifts(db)
    conn = sqlite3.connect(db)
    for lid, floor, x, y in RAMP:
        conn.execute("INSERT INTO landmarks VALUES (?, ?, 'ramp at the far end of the Block D wing', 'ramp', ?, ?)",
                     (lid, floor, x, y))
    conn.commit()
    conn.close()
    route = build(db).directions("D205", step_free=True)
    no_stairs(route)
    assert route["floors"] == [1, 2]
    assert any("ramp" in s for s in route["steps"])


def test_us25_pass_a_step_free_request_between_two_floors_goes_by_the_lift(lifted):
    for to, frm in [("D305", None), ("F204", None), ("E307", "D103"), ("G215", "H105")]:
        route = lifted.directions(to, frm, step_free=True)
        assert route["kind"] == "route" and route["step_free"]
        assert len(route["floors"]) > 1
        no_stairs(route)
        assert any("lift" in s for s in route["steps"])
        assert {"icon": "lift", "text": f"Floor {route['floors'][-1]}"} in route["signs"]


def test_us25_an_ordinary_route_still_takes_the_stairs(lifted):
    route = lifted.directions("D305")
    assert any(not m["lift"] for m in route["stairs"])


def test_us25_fail_a_step_free_route_never_contains_a_staircase(lifted):
    """Every room of the directory, from the main entrance and from a room upstairs:
    the walk has no stairs, or there is none and the answer says so."""
    for start in (None, "E307"):
        for room in lifted.rooms:
            if room["source"] in ("approximated_from_H", "sketch"):
                continue
            route = lifted.directions(room["room_number"], start, step_free=True)
            if route.get("kind") != "route" or not route["steps"]:
                continue
            if route.get("step_free_none"):
                assert "no step-free way" in route["summary"]
            else:
                no_stairs(route)


def test_us25_fail_no_step_free_route_is_said_and_an_alternative_offered(liftless):
    """QA scenario 2, on a campus with no lift: F204 is reachable only by stairs."""
    index = liftless
    route = index.directions("F204", step_free=True)
    assert route["step_free_none"] is True
    assert route["legs"] == [] and route["stairs"] == []
    assert "no step-free way from the main entrance to F204" in route["summary"]
    alt = route["alternative"]
    assert alt and alt["code"] != "F204"
    target = index.by_code[alt["code"].lower()]
    assert target["type"] == "LAB" and target["floor_number"] == 1
    # the alternative really is reachable with no stairs
    no_stairs(index.directions(alt["code"], step_free=True))
    assert alt["label"] in route["steps"][1]


def test_us25_qa_scenario_1_through_the_api(lifted_site, student):
    res = student.get("/api/route", params={"to": "D305", "step_free": 1})
    assert res.status_code == 200
    route = res.json()
    no_stairs(route)
    assert any(m["lift"] and m["name"] in LIFT_NAMES for m in route["stairs"])


def test_us25_qa_scenario_2_through_the_api(liftless_site, student):
    route = student.get("/api/route", params={"to": "D305", "step_free": 1}).json()
    assert route["step_free_none"] and route["alternative"]["code"].startswith("D1")


def test_us25_a_question_can_ask_for_it_in_three_languages(lifted_site, student):
    for q in ["step-free route to D305", "D305 without stairs", "как пройти в D305 без лестниц",
              "D305-ке баспалдақсыз қалай барамын"]:
        answer = student.get("/api/search", params={"q": q}).json()
        assert answer["kind"] == "room" and answer["map"]["code"] == "D305", q
        no_stairs(answer["directions"])


def test_us25_a_room_with_steps_is_never_a_step_free_destination(lifted):
    room = lifted.by_code["d108"]
    room["step_free"] = 0
    try:
        route = lifted.directions("D108", step_free=True)
        assert route["step_free_none"]
    finally:
        room["step_free"] = 1


def test_us25_task_the_switch_is_on_the_route_and_remembered():
    assert 'name="step_free"' in APP_JS and "step_free=1" in APP_JS
    assert "sdu-step-free" in APP_JS            # kept on the device once set
    assert "data-sf-alt" in APP_JS              # the alternative is one press away


def test_us25_deferred_door_widths_and_surfaces_are_not_claimed(lifted):
    route = lifted.directions("D305", step_free=True)
    assert not any(k in json.dumps(route).lower() for k in ("door width", "surface"))


# ============================================ US26 Admin Page for Rooms and Services
def test_us26_fail_a_student_cannot_open_the_admin_page(student):
    res = student.get("/admin", headers={"accept": "text/html"})
    assert res.status_code == 403
    assert "This page is for administrators" in res.text
    assert "rm-form" not in res.text and "<form" not in res.text   # QA scenario 2: no edit form
    for method, path in [("get", "/api/admin/rooms"), ("get", "/api/admin/services"),
                         ("get", "/api/admin/reports"), ("put", "/api/admin/rooms/D103"),
                         ("put", "/api/admin/services/SVC_LIBRARY")]:
        res = getattr(student, method)(path, **({"json": {}} if method == "put" else {}))
        assert res.status_code == 403, path


def test_us26_a_visitor_and_a_stranger_are_refused_too():
    assert visitor().get("/admin").status_code == 403
    res = TestClient(app).get("/admin", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].startswith("/login")


def test_us26_an_administrator_gets_the_page(admin):
    res = admin.get("/admin")
    assert res.status_code == 200 and 'id="rm-form"' in res.text and 'id="sv-form"' in res.text
    assert admin.get("/api/auth/me").json()["user"]["admin"] is True


def test_us26_pass_a_room_edit_appears_in_search_at_once(admin, student):
    before = student.get("/api/search", params={"q": "quantum garage"}).json()
    assert before["kind"] in ("not_found", "no_match")
    res = admin.put("/api/admin/rooms/D103", json={"name": "Quantum Garage", "purpose": "Robotics laboratory",
                                                   "type": "LAB"})
    assert res.status_code == 200, res.text
    assert res.json()["edited"] is True
    answer = student.get("/api/search", params={"q": "quantum garage"}).json()
    assert answer["kind"] == "room" and answer["map"]["code"] == "D103"
    assert student.get("/api/search", params={"q": "D103"}).json()["kind"] == "room"   # its code still works
    found = student.get("/api/search", params={"q": "robotics laboratory"}).json()
    assert "D103" in json.dumps(found)


def test_us26_pass_qa_scenario_1_new_hours_show_on_the_services_page_at_once(admin, student):
    hours = {str(d): [["09:00", "13:00"], ["14:00", "18:00"]] for d in range(5)}
    res = admin.put("/api/admin/services/SVC_LIBRARY",
                    json={"name": "Library", "room": "", "notes": "Closed on public holidays.", "hours": hours})
    assert res.status_code == 200, res.text
    assert res.json()["hours"] == hours
    svc = next(s for s in student.get("/api/services").json() if s["service_id"] == "SVC_LIBRARY")
    assert svc["hours"][0] == {"day": "Monday", "open": "09:00", "close": "18:00", "break": "13:00–14:00"}
    assert len(svc["hours"]) == 5 and svc["notes"] == "Closed on public holidays."
    # the stored row (QA: "the new hours are stored")
    edit = next(e for e in users.campus_edits() if e["target_id"] == "SVC_LIBRARY")
    assert edit["fields"]["hours"] == hours and edit["updated_by"] == ADMIN


def test_us26_a_service_can_be_moved_to_another_room(admin, student):
    svc = next(x for x in admin.get("/api/admin/services").json()["services"] if x["service_id"] == "SVC_MOODLE")
    assert svc["room"] == "F105"
    res = admin.put("/api/admin/services/SVC_MOODLE", json={**svc, "room": "F107"})
    assert res.status_code == 200, res.text
    answer = student.get("/api/search", params={"q": "moodle help"}).json()
    assert answer["kind"] == "service" and answer["map"]["code"] == "F107"


def test_us26_fail_a_saved_change_is_not_lost_after_a_restart(admin):
    admin.put("/api/admin/rooms/F204", json={"name": "F204", "purpose": "Chemistry laboratory", "type": "LAB"})
    # a restart: a new store on the same database, a campus built from nothing
    store = UserStore(main.default_db_path(BASE_DIR), main.database_url())
    fresh, _, _ = main.build_campus(store.campus_edits())
    assert fresh.by_code["f204"]["purpose"] == "Chemistry laboratory"
    assert CampusIndex.load(main.DB_PATH).by_code["f204"]["purpose"] != "Chemistry laboratory"   # campus.db untouched


def test_us26_another_server_instance_picks_the_change_up(admin, monkeypatch):
    users.save_edit("room", "D-1-D104", {"purpose": "Debate club room"}, None)   # saved by another instance
    assert index.by_code["d104"]["purpose"] != "Debate club room"
    monkeypatch.setitem(main._campus_stamp, "checked", time.monotonic() - main.CAMPUS_FRESH - 1)
    main.fresh_campus()
    assert index.by_code["d104"]["purpose"] == "Debate club room"


def test_us26_task_write_endpoints_validate_on_the_server(admin):
    bad = [
        ("/api/admin/rooms/D103", {"name": "", "purpose": "", "type": "CLASS"}, "name"),
        ("/api/admin/rooms/D103", {"name": "D103", "purpose": "", "type": "CASTLE"}, "type"),
        ("/api/admin/rooms/D103", {"name": "x" * 81, "purpose": "", "type": "CLASS"}, "name"),
        ("/api/admin/services/SVC_LIBRARY", {"name": "Library", "room": "Z999", "hours": {}}, "room"),
        ("/api/admin/services/SVC_LIBRARY", {"name": "Library", "hours": {"0": [["9", "17:00"]]}}, "hours.0"),
        ("/api/admin/services/SVC_LIBRARY", {"name": "Library", "hours": {"1": [["17:00", "09:00"]]}}, "hours.1"),
        ("/api/admin/services/SVC_LIBRARY", {"name": "Library",
                                             "hours": {"2": [["09:00", "13:00"], ["12:00", "18:00"]]}}, "hours.2"),
        ("/api/admin/services/SVC_LIBRARY", {"name": "Library", "hours": {"7": [["09:00", "13:00"]]}}, "hours"),
    ]
    for path, body, field in bad:
        res = admin.put(path, json=body)
        assert res.status_code == 400, (body, res.text)
        assert res.json()["detail"]["field"] == field
    assert users.campus_edits() == []                       # nothing was stored
    assert admin.put("/api/admin/rooms/Z999", json={"name": "Z", "type": "CLASS"}).status_code == 404
    assert admin.put("/api/admin/services/NOPE", json={"name": "Z"}).status_code == 404


def test_us26_undo_puts_campus_db_back(admin, student):
    admin.put("/api/admin/rooms/D103", json={"name": "Quantum Garage", "purpose": "", "type": "LAB"})
    res = admin.delete("/api/admin/rooms/D103/edit")
    assert res.status_code == 200 and res.json()["edited"] is False
    assert student.get("/api/search", params={"q": "quantum garage"}).json()["kind"] != "room"
    # saving the original values again keeps no correction at all
    original = admin.get("/api/admin/rooms").json()
    d103 = next(r for r in original["rooms"] if r["code"] == "D103")
    admin.put("/api/admin/rooms/D103", json={"name": d103["name"], "purpose": d103["purpose"], "type": d103["type"]})
    assert users.campus_edits() == []


def test_us26_the_admin_page_edits_the_tables_the_application_reads(admin):
    rooms = admin.get("/api/admin/rooms").json()
    assert len(rooms["rooms"]) == len(index.rooms)
    assert {s["service_id"] for s in admin.get("/api/admin/services").json()["services"]} == set(index.services)


def test_us26_deferred_no_change_history_is_kept(admin):
    admin.put("/api/admin/rooms/D103", json={"name": "A", "purpose": "", "type": "CLASS"})
    admin.put("/api/admin/rooms/D103", json={"name": "B", "purpose": "", "type": "CLASS"})
    assert [e["fields"]["name"] for e in users.campus_edits()] == ["B"]   # the latest only, no audit log


# ============================================================ US27 Report a Wrong Location
def test_us27_pass_a_report_is_stored_and_listed_for_administrators(student, admin):
    res = student.post("/api/reports", json={"kind": "room", "target": "F204",
                                             "comment": "It is on the third floor, not the second."})
    assert res.status_code == 201 and res.json()["ok"]
    assert "Thank you" in res.json()["message"]                     # QA: a confirmation is shown
    listed = admin.get("/api/admin/reports").json()["reports"]
    assert len(listed) == 1
    row = listed[0]
    assert (row["kind"], row["target_id"], row["label"]) == ("room", "F204", "F204")
    assert row["comment"] == "It is on the third floor, not the second."
    assert row["reported_by"].startswith("24070") and row["resolved_at"] is None


def test_us27_a_service_and_a_visitor_can_report_too(admin):
    res = visitor().post("/api/reports", json={"kind": "service", "target": "SVC_LIBRARY",
                                               "comment": "The entrance moved to the foyer."})
    assert res.status_code == 201
    row = admin.get("/api/admin/reports").json()["reports"][0]
    assert row["label"] == "Library" and row["reported_by"] is None


def test_us27_the_same_report_sent_twice_is_kept_once(student, admin):
    body = {"kind": "room", "target": "F204", "comment": "It is on the third floor, not the second."}
    first = student.post("/api/reports", json=body)
    again = student.post("/api/reports", json={**body, "comment": "  It is on the third floor,  not the second. "})
    assert first.status_code == 201 and again.status_code == 200
    assert again.json()["duplicate"] and "already sent" in again.json()["message"]
    assert len(admin.get("/api/admin/reports").json()["reports"]) == 1
    # something new to say, or another place, is a report of its own
    assert student.post("/api/reports", json={**body, "comment": "Actually the room is in Block G."}).status_code == 201
    assert student.post("/api/reports", json={**body, "target": "F205"}).status_code == 201
    assert len(admin.get("/api/admin/reports").json()["reports"]) == 3


def test_us27_an_account_is_told_where_to_follow_its_report(student):
    sent = student.post("/api/reports", json={"kind": "room", "target": "F204", "comment": "Wrong floor."}).json()
    assert sent["follow"] == "/profile" and sent["follow_label"]
    # a visitor's report is kept against nobody, so there is nothing to follow
    guest = visitor().post("/api/reports", json={"kind": "room", "target": "F204", "comment": "Wrong floor."}).json()
    assert "follow" not in guest


def test_us27_fail_an_empty_report_is_refused_and_nothing_stored(student, admin):
    for body, field in [({"kind": "room", "target": "F204", "comment": "   "}, "comment"),
                        ({"kind": "room", "target": "", "comment": ""}, "target"),
                        ({"kind": "room", "target": "Z999", "comment": "Wrong"}, "target"),
                        ({"kind": "castle", "target": "F204", "comment": "Wrong"}, "target"),
                        ({"kind": "room", "target": "F204", "comment": "x" * 1001}, "comment")]:
        res = student.post("/api/reports", json=body)
        assert res.status_code in (400, 422), body
        if res.status_code == 400:
            assert res.json()["detail"]["field"] == field
    assert admin.get("/api/admin/reports").json()["reports"] == []


def test_us27_fail_a_submitted_report_is_kept_in_the_database(student):
    student.post("/api/reports", json={"kind": "room", "target": "D103", "comment": "Door is around the corner."})
    with users._connect() as conn:
        rows = conn.execute("SELECT kind, target_id, comment FROM location_reports").fetchall()
    assert [(r["kind"], r["target_id"], r["comment"]) for r in rows] == [("room", "D103", "Door is around the corner.")]


def test_us27_administrators_mark_reports_done_and_delete_them(student, admin):
    student.post("/api/reports", json={"kind": "room", "target": "D103", "comment": "Wrong block."})
    rid = admin.get("/api/admin/reports").json()["reports"][0]["report_id"]
    assert student.post(f"/api/admin/reports/{rid}/resolve").status_code == 403
    done = admin.post(f"/api/admin/reports/{rid}/resolve", json={"resolved": True}).json()
    assert done["resolved_at"] and done["resolved_by"] == ADMIN
    assert admin.get("/api/admin/reports").json()["reports"] == []
    assert len(admin.get("/api/admin/reports", params={"resolved": 1}).json()["reports"]) == 1
    assert admin.delete(f"/api/admin/reports/{rid}").status_code == 200
    assert admin.delete(f"/api/admin/reports/{rid}").status_code == 404


def test_us27_responsibility_the_action_is_on_every_room_and_service_answer():
    assert "${reportButton(d)}" in APP_JS.split("function foot(")[1].split("\n}\n")[0]
    assert 'd.kind === "service"' in APP_JS.split("function reportTarget(")[1].split("\n}\n")[0]
    assert 'd.kind === "room"' in APP_JS.split("function reportTarget(")[1].split("\n}\n")[0]
    # QA scenario 2: the form asks for a comment before anything is sent
    form = APP_JS.split("function openReport(")[1]
    assert form.index("if (!comment)") < form.index('fetch("/api/reports"')


def test_us27_the_report_list_is_on_the_admin_page():
    page = (STATIC / "admin.html").read_text()
    assert 'id="rp-list"' in page and "/api/admin/reports" in ADMIN_JS


def test_us27_deferred_a_report_changes_nothing_by_itself(student):
    student.post("/api/reports", json={"kind": "room", "target": "F204", "comment": "It is D204 really."})
    assert users.campus_edits() == []
    assert index.by_code["f204"]["floor_number"] == 2


# ======================================================= US28 Error Handling and Performance
def test_us28_fail_an_unknown_url_shows_a_page_not_a_traceback(student):
    res = student.get("/no/such/page", headers={"accept": "text/html"})
    assert res.status_code == 404
    assert "There is no page here" in res.text and "Back to the map" in res.text
    assert "Traceback" not in res.text and '{"detail"' not in res.text
    api = student.get("/api/no-such-thing")
    assert api.status_code == 404 and api.json()["detail"] == "There is nothing at this address."


def test_us28_the_messages_are_in_the_interface_language(student):
    student.cookies.set("sdu-lang", "ru")
    try:
        res = student.get("/no/such/page", headers={"accept": "text/html"})
        assert res.status_code == 404 and 'lang="ru"' in res.text and "There is no page here" not in res.text
    finally:
        student.cookies.set("sdu-lang", "en")


def test_us28_fail_a_failed_request_gives_a_readable_message_not_a_blank(monkeypatch):
    def broken():
        raise RuntimeError("database on fire")
    app.add_api_route("/api/_broken", broken)
    app.add_api_route("/_broken", broken)
    try:
        c = TestClient(app, raise_server_exceptions=False)
        c.post("/api/auth/guest")
        res = c.get("/api/_broken")
        assert res.status_code == 500
        assert res.json() == {"detail": "Something went wrong on the campus server. Try again in a moment."}
        page = c.get("/_broken", headers={"accept": "text/html"})
        assert page.status_code == 500 and "Something went wrong on our side" in page.text
        assert "database on fire" not in page.text + res.text and "Traceback" not in page.text
    finally:
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", "") not in ("/api/_broken", "/_broken")]


def test_us28_a_request_the_api_cannot_read_is_said_in_a_sentence(student):
    res = student.get("/api/search", params={"q": ""})
    assert res.status_code == 422
    assert res.json()["detail"] == "The request wasn't understood. Reload the page and try again."


def test_us28_task_every_page_says_when_a_request_failed():
    """The pages never stay blank: each loading request has a message for failure."""
    assert "err.said" in APP_JS and "function failure(" in APP_JS
    assert "box.closest(\".directory\").hidden = true" not in APP_JS      # the services list says why instead
    assert "Couldn't load the services" in APP_JS
    profile = (STATIC / "profile.js").read_text()
    assert "Couldn't load your profile" in profile
    schedule = (STATIC / "schedule.js").read_text()
    assert "if (!week.ok || !rooms.ok)" in schedule


def test_us28_task_search_and_route_say_how_long_they_took(student):
    for path, params in [("/api/search", {"q": "D103"}), ("/api/route", {"to": "F204"})]:
        res = student.get(path, params=params)
        assert res.headers["server-timing"].startswith("app;dur=")


def test_us28_pass_search_and_route_answer_within_three_seconds(student):
    """Twenty requests here; tools/measure.py does the same on the live site."""
    from tools.measure import ROUTES, SEARCHES
    times = []
    for q in SEARCHES:
        started = time.perf_counter()
        assert student.get("/api/search", params={"q": q, "record": 0}).status_code == 200
        times.append(time.perf_counter() - started)
    for to, frm, *rest in ROUTES:
        params = {"to": to, **({"from": frm} if frm else {}), **({"step_free": 1} if rest else {})}
        started = time.perf_counter()
        res = student.get("/api/route", params=params)
        assert res.status_code == 200 and res.json()["kind"] == "route", (params, res.text)
        times.append(time.perf_counter() - started)
    assert len(times) == 20 and max(times) < 3.0


def test_us28_deferred_no_load_test_tool_ships():
    assert not (BASE_DIR / "tools" / "loadtest.py").exists()


def test_us25_the_ramps_beside_the_corridor_steps_are_said_on_a_step_free_walk():
    """The floor-1 corridor has a few steps between some blocks, a ramp beside
    each (SDU colour map, 2026-12-03). A step-free walk along it is told to take
    the ramps, in the order it reaches them; an ordinary one is not told."""
    router = index.router if hasattr(index, "router") else main.router
    start, end = router.place("exit", "EXIT_F1_MAIN"), router.place("room", "H109")
    free = " ".join(router.route(start, end, step_free=True)["steps"])
    order = ["between the main lobby and Block D", "in the middle of Block D", "past the Block E wing",
             "past the Block F wing", "between Blocks G and H"]
    at = [free.find(w) for w in order]
    assert all(a >= 0 for a in at) and at == sorted(at), free
    assert "between Blocks H and I" not in free           # H109 is short of it
    assert not any(w in free for w in STAIR_WORDS), free
    plain = " ".join(router.route(start, end)["steps"])
    assert "ramp" not in plain and "between the main lobby and Block D" not in plain
    # a walk that crosses no change of level is not told of one
    assert "ramp" not in " ".join(router.route(router.place("room", "D124"), router.place("room", "D128"),
                                               step_free=True)["steps"])


def test_us27_a_report_the_form_cannot_fix_is_handed_to_the_developer(student, admin):
    """A room on the wrong floor can't be fixed from /admin: the administrator
    hands the report to the developer. It stays open, marked, until it is done,
    and can be taken back."""
    student.post("/api/reports", json={"kind": "room", "target": "F204", "comment": "One floor down."})
    rid = admin.get("/api/admin/reports").json()["reports"][0]["report_id"]
    assert users.reports(developer=True) == []
    row = admin.post(f"/api/admin/reports/{rid}/developer", json={"developer": True}).json()
    assert row["developer_at"] and row["developer_by"] == ADMIN and row["resolved_at"] is None
    assert [r["report_id"] for r in admin.get("/api/admin/reports").json()["reports"]] == [rid]   # still open
    assert [r["report_id"] for r in users.reports(developer=True)] == [rid]
    # only an administrator may, and an unknown report is a 404
    assert student.post(f"/api/admin/reports/{rid}/developer", json={"developer": True}).status_code == 403
    assert admin.post("/api/admin/reports/999999/developer", json={"developer": True}).status_code == 404
    # taken back, then done: no longer on the developer's list
    assert admin.post(f"/api/admin/reports/{rid}/developer", json={"developer": False}).json()["developer_at"] is None
    admin.post(f"/api/admin/reports/{rid}/developer", json={"developer": True})
    admin.post(f"/api/admin/reports/{rid}/resolve", json={"resolved": True})
    assert users.reports(developer=True) == []
    assert "data-developer" in ADMIN_JS and "To the developer" in ADMIN_JS


def test_us27_an_older_reports_table_gains_the_developer_columns(tmp_path):
    """A database made before the developer columns gets them on start-up."""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE location_reports (report_id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,"
                 " target_id TEXT NOT NULL, label TEXT NOT NULL, comment TEXT NOT NULL, user_id INTEGER,"
                 " created_at TEXT NOT NULL, resolved_at TEXT, resolved_by INTEGER)")
    conn.execute("INSERT INTO location_reports (kind, target_id, label, comment, created_at)"
                 " VALUES ('room', 'F204', 'F204', 'old', '2026-12-01T10:00:00')")
    conn.commit(); conn.close()
    store = UserStore(path)
    assert store.reports()[0]["developer_at"] is None
    assert store.hand_to_developer(store.reports()[0]["report_id"], None)["developer_at"]


def test_us27_the_reporter_sees_where_their_report_stands_and_the_answer(student, admin):
    """The loop back: the account that reported sees its reports on its profile,
    each one's status (sent, with the developer, done) and the administrators'
    answer, and a dot on the profile button until it has looked."""
    student.post("/api/reports", json={"kind": "room", "target": "F204", "comment": "One floor down."})
    mine = student.get("/api/reports/mine").json()["reports"]
    assert [(r["label"], r["status"], r["unread"], r["reply"]) for r in mine] == [("F204", "sent", False, None)]
    assert student.get("/api/auth/me").json()["user"]["reports_unread"] == 0
    rid = mine[0]["report_id"]

    admin.post(f"/api/admin/reports/{rid}/developer", json={"developer": True})
    assert student.get("/api/reports/mine").json()["reports"][0]["status"] == "developer"
    assert student.get("/api/auth/me").json()["user"]["reports_unread"] == 1
    assert student.post("/api/reports/mine/seen").json()["ok"]
    assert student.get("/api/auth/me").json()["user"]["reports_unread"] == 0

    time.sleep(0.01)
    res = admin.post(f"/api/admin/reports/{rid}/resolve", json={"resolved": True, "reply": "  Moved F204 to floor 2. "})
    assert res.json()["reply"] == "Moved F204 to floor 2."
    row = student.get("/api/reports/mine").json()["reports"][0]
    assert (row["status"], row["reply"], row["unread"]) == ("fixed", "Moved F204 to floor 2.", True)
    assert student.get("/api/auth/me").json()["user"]["reports_unread"] == 1
    # the reporter sees no administrator's address, only what they need
    assert not {"reported_by", "resolved_by", "developer_by"} & set(row)
    # opened again, the answer goes with the "done"
    admin.post(f"/api/admin/reports/{rid}/resolve", json={"resolved": False})
    assert student.get("/api/reports/mine").json()["reports"][0]["reply"] is None
    # someone else's reports are not shown, and a visitor has none to see
    assert someone(77).get("/api/reports/mine").json()["reports"] == []
    assert visitor().get("/api/reports/mine").status_code in (401, 403)
    assert visitor().get("/api/auth/me").json()["user"]["reports_unread"] == 0


def test_us27_a_report_is_closed_as_fixed_or_rejected_and_a_refusal_says_why(student, admin):
    """The reporter must be able to tell "we put it right" from "nothing was wrong":
    the administrator closes a report as fixed or rejected, and a rejection
    needs a reason, which the reporter sees."""
    for comment in ("One floor down.", "It is in Block G."):
        student.post("/api/reports", json={"kind": "room", "target": "F204", "comment": comment})
    fixed, rejected = [r["report_id"] for r in admin.get("/api/admin/reports").json()["reports"]]

    res = admin.post(f"/api/admin/reports/{rejected}/resolve", json={"resolved": True, "outcome": "rejected", "reply": "  "})
    assert res.status_code == 400 and res.json()["detail"]["field"] == "reply"
    assert len(admin.get("/api/admin/reports").json()["reports"]) == 2          # nothing closed
    assert admin.post(f"/api/admin/reports/{rejected}/resolve",
                      json={"resolved": True, "outcome": "maybe"}).status_code == 422

    assert admin.post(f"/api/admin/reports/{fixed}/resolve", json={"resolved": True, "outcome": "fixed"}).json()["outcome"] == "fixed"
    row = admin.post(f"/api/admin/reports/{rejected}/resolve",
                     json={"resolved": True, "outcome": "rejected", "reply": "F204 really is on floor 2."}).json()
    assert row["outcome"] == "rejected"
    mine = {r["report_id"]: r for r in student.get("/api/reports/mine").json()["reports"]}
    assert (mine[fixed]["status"], mine[fixed]["reply"]) == ("fixed", None)          # a fix may go without a word
    assert (mine[rejected]["status"], mine[rejected]["reply"]) == ("rejected", "F204 really is on floor 2.")
    assert [e["action"] for e in admin.get("/api/admin/log").json()["entries"][:2]] == ["report.rejected", "report.done"]
    # opened again, it is neither
    admin.post(f"/api/admin/reports/{rejected}/resolve", json={"resolved": False})
    assert {r["report_id"]: r for r in student.get("/api/reports/mine").json()["reports"]}[rejected]["status"] == "sent"
    assert users.report(rejected)["outcome"] is None
    # the pages offer both, and the profile names both
    assert 'data-outcome="fixed"' in ADMIN_JS and 'data-outcome="rejected"' in ADMIN_JS
    profile_js = (BASE_DIR / "static" / "profile.js").read_text()
    assert "Fixed: the plan is put right" in profile_js and "Rejected: nothing needed changing" in profile_js


def test_us27_a_report_closed_before_outcomes_existed_reads_done(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE location_reports (report_id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,"
                 " target_id TEXT NOT NULL, label TEXT NOT NULL, comment TEXT NOT NULL, user_id INTEGER,"
                 " created_at TEXT NOT NULL, resolved_at TEXT, resolved_by INTEGER)")
    conn.execute("INSERT INTO location_reports (kind, target_id, label, comment, user_id, created_at, resolved_at)"
                 " VALUES ('room', 'F204', 'F204', 'old', 5, '2026-12-01T10:00:00', '2026-12-02T10:00:00')")
    conn.commit(); conn.close()
    store = UserStore(path)
    assert store.my_reports(5)[0]["status"] == "done"


def test_us27_the_developer_is_emailed_when_a_report_is_handed_over(student, admin, monkeypatch):
    sent = []
    monkeypatch.setattr(main, "DEVELOPERS", ["dev@example.com", "dev2@example.com"])
    monkeypatch.setattr(main, "mail_configured", lambda: True)
    monkeypatch.setattr(main, "PUBLIC_URL", "https://campus.example")
    monkeypatch.setattr(main, "send_developer_note", lambda email, report, link: sent.append((email, report, link)))
    student.post("/api/reports", json={"kind": "room", "target": "F204", "comment": "One floor down."})
    rid = admin.get("/api/admin/reports").json()["reports"][0]["report_id"]

    assert admin.post(f"/api/admin/reports/{rid}/developer", json={"developer": True}).json()["mailed"] == 2
    assert [e for e, _, _ in sent] == ["dev@example.com", "dev2@example.com"]
    _, report, link = sent[0]
    assert (report["label"], report["comment"], report["developer_by"]) == ("F204", "One floor down.", ADMIN)
    assert link == f"https://campus.example/admin#report-{rid}"
    # pressed again while it is already with them, or taken back: no second mail
    assert admin.post(f"/api/admin/reports/{rid}/developer", json={"developer": True}).json()["mailed"] == 0
    assert admin.post(f"/api/admin/reports/{rid}/developer", json={"developer": False}).json()["mailed"] == 0
    assert len(sent) == 2
    # with nobody named, or no mail service, nobody is written to, and the page says so
    monkeypatch.setattr(main, "DEVELOPERS", [])
    assert admin.post(f"/api/admin/reports/{rid}/developer", json={"developer": True}).json()["mailed"] == 0
    assert "CAMPUS_DEVELOPERS" in ADMIN_JS and "#report-" in ADMIN_JS


def test_us27_the_developer_email_says_what_and_where():
    from app.mailer import _developer_texts
    subject, text, html = _developer_texts({"report_id": 7, "kind": "room", "target_id": "F204", "label": "F204",
                                            "comment": "<b>One floor down.</b>", "developer_by": "admin@sdu.edu.kz"},
                                           "https://campus.example/admin#report-7")
    assert "#7" in subject and "F204" in subject
    assert "One floor down." in text and "https://campus.example/admin#report-7" in text and "data/campus.sql" in text
    assert "&lt;b&gt;One floor down." in html and "<b>One floor down." not in html     # the reporter's words are escaped


def test_us27_the_pages_carry_the_loop_back():
    assert "askReply" in ADMIN_JS and "reply" in ADMIN_JS
    profile_js = (STATIC / "profile.js").read_text()
    assert "/api/reports/mine" in profile_js and "/api/reports/mine/seen" in profile_js
    assert "has-news" in APP_JS and 'id="my-reports"' in (STATIC / "profile.html").read_text()
