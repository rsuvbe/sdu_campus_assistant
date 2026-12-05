"""
The timetable on a page of its own (/schedule): the week as the student portal
draws it, a screenshot of the portal's Course Schedule read into classes, and
reminders before each class, in the browser and in the phone's calendar.

The screenshot is read in the browser (static/schedule-ocr.js with tesseract.js);
what that reader hands the server is checked here: rooms as an OCR misreads them,
the import, the calendar file. The reader's own table logic runs under Node when
Node is installed (the last tests), on a table made up here.
"""
import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import MAX_CLASSES
from app.engine import CAMPUS_TZ
from app.ics import first_meeting, timetable_calendar
from app.main import BASE_DIR, app, index, safe_next

STATIC = BASE_DIR / "static"
PASSWORD = "Campus#2026"
INF304 = {"subject": "INF 304 [04-P]", "day": 0, "start": "08:30", "end": "09:20", "room": "F202"}
ONLINE = {"subject": "CSS 280 [02-P]", "day": 0, "start": "18:30", "end": "19:20", "room": "VR 93"}
MDE289 = {"subject": "MDE 289 [12-N]", "day": 0, "start": "15:30", "end": "17:20", "room": "D214"}


def someone(number: int) -> TestClient:
    c = TestClient(app)
    res = c.post("/api/auth/register", json={"email": f"24030{number:04d}@sdu.edu.kz",
                                             "password": PASSWORD, "full_name": "Aidana Serikova"})
    assert res.status_code == 200, res.text
    return c


@pytest.fixture(scope="module")
def counter():
    return iter(range(1000, 9000))


@pytest.fixture()
def me(counter):
    return someone(next(counter))


@pytest.fixture()
def them(counter):
    return someone(next(counter))


@pytest.fixture()
def visitor():
    c = TestClient(app)
    c.post("/api/auth/guest")
    return c


# ------------------------------------------------------------- the page
def test_the_timetable_has_a_page_of_its_own(me):
    page = me.get("/schedule")
    assert page.status_code == 200 and "Your timetable" in page.text
    for script in ("schedule-ocr.js", "reminders.js", "schedule.js"):
        assert f"/static/{script}" in page.text


def test_a_visit_without_a_session_comes_back_to_the_page_after_signing_in():
    anon = TestClient(app)
    assert anon.get("/schedule", follow_redirects=False).headers["location"] == "/login?next=%2Fschedule"
    # a reminder's way to a class keeps its question through the sign-in
    res = anon.get("/?ask=How%20do%20I%20get%20to%20my%20next%20class%3F", follow_redirects=False)
    assert res.headers["location"] == "/login?next=%2F%3Fask%3DHow%2520do%2520I%2520get%2520to%2520my%2520next%2520class%253F"
    assert anon.get("/", follow_redirects=False).headers["location"] == "/login"


def test_signed_in_the_sign_in_page_sends_you_on_to_the_page_asked_for(me):
    assert me.get("/login?next=%2Fschedule", follow_redirects=False).headers["location"] == "/schedule"
    assert me.get("/login?next=%2F%2Fevil.example", follow_redirects=False).headers["location"] == "/"


@pytest.mark.parametrize("path, goes", [
    ("/schedule", "/schedule"),
    ("/?ask=How%20do%20I%20get%20to%20F202%3F", "/?ask=How%20do%20I%20get%20to%20F202%3F"),
    ("//evil.example", "/"),
    ("/\\evil.example", "/"),
    ("/\t/evil.example", "/"),
    ("/\n/evil.example", "/"),
    ("https://evil.example", "/"),
    ("evil.example", "/"),
    ("/login?next=/schedule", "/"),
    ("", "/"),
    (None, "/"),
])
def test_after_signing_in_only_a_path_on_this_site_is_followed(path, goes):
    assert safe_next(path) == goes


def test_every_page_behind_the_door_keeps_the_page_asked_for_and_loads_the_reminders():
    for name in ("index", "events", "profile", "schedule"):
        html = (STATIC / f"{name}.html").read_text()
        assert 'location.replace("/login?next="+encodeURIComponent(location.pathname+location.search))' in html, name
        assert "/static/reminders.js" in html, name


def test_the_main_page_and_the_profile_lead_to_the_timetable():
    assert 'href="/schedule"' in (STATIC / "index.html").read_text()
    assert 'href="/schedule"' in (STATIC / "profile.html").read_text()
    # an old link to the profile's timetable goes on to the page
    assert 'location.replace("/schedule")' in (STATIC / "profile.js").read_text()


def test_the_service_worker_is_served_from_the_root(me):
    res = me.get("/sw.js")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/javascript")
    assert res.headers["cache-control"] == "no-cache"
    assert "notificationclick" in res.text


# ---------------------------------------------- rooms as an OCR reads them
@pytest.mark.parametrize("read, room", [
    ("F202", "F202"),
    ("I 301", "I301"),          # as the portal writes it
    ("11301", "I301"),          # the house icon's colon and an I, read as ones
    ("11202", "I202"),
    ("S110", "I110"),           # the icon's crumbs read as an S
    ("1 F202", "F202"),         # a crumb left in front
    ("D214", "D214"),
    ("Hall A1", "D117"),
])
def test_a_room_misread_by_the_ocr_is_put_right_against_the_directory(read, room):
    found = index.resolve_room(read)
    assert found and found["room_number"] == room


@pytest.mark.parametrize("read", ["VR 93", "", "Online", "Z999"])
def test_a_room_that_is_not_in_the_directory_is_not_guessed(read):
    assert index.resolve_room(read) is None


def test_the_import_preview_shows_where_each_room_is(me):
    rows = me.post("/api/schedule/rooms", json=[{"room": "11301"}, {"room": "VR 93"}]).json()
    assert rows[0] == {"read": "11301", "on_campus": True, "room_value": "I301", "room_label": "I301",
                       "where": "Floor 3 · Block I"}
    assert rows[1] == {"read": "VR 93", "on_campus": False, "room_value": "VR 93", "room_label": "VR 93",
                       "where": "Not in the room directory"}


def test_a_visitor_cannot_use_the_import(visitor):
    assert visitor.post("/api/schedule/rooms", json=[{"room": "F202"}]).status_code == 403
    assert visitor.post("/api/schedule/import", json={"classes": [INF304]}).status_code == 403
    assert visitor.get("/api/schedule.ics").status_code == 403


# ------------------------------------------------------------ the import
def test_an_import_replaces_the_week(me):
    me.post("/api/schedule", json={**INF304, "subject": "Old class"})
    res = me.post("/api/schedule/import", json={"classes": [INF304, MDE289]})
    assert res.status_code == 200
    week = me.get("/api/schedule").json()["classes"]
    assert [c["subject"] for c in week] == ["INF 304 [04-P]", "MDE 289 [12-N]"]
    assert week[1]["room_label"] == "Hall C2 (D214)"


def test_an_import_can_add_to_the_week_instead(me):
    me.post("/api/schedule", json={**INF304, "subject": "Kept class"})
    me.post("/api/schedule/import", json={"classes": [MDE289], "replace": False})
    assert [c["subject"] for c in me.get("/api/schedule").json()["classes"]] == ["Kept class", "MDE 289 [12-N]"]


def test_one_wrong_class_stops_the_whole_import_and_names_its_row(me):
    me.post("/api/schedule", json={**INF304, "subject": "Kept class"})
    bad = {**INF304, "start": "10:00", "end": "09:00"}
    res = me.post("/api/schedule/import", json={"classes": [INF304, bad]})
    assert res.status_code == 400
    assert res.json()["detail"]["row"] == 1 and res.json()["detail"]["field"] == "end"
    # nothing was replaced
    assert [c["subject"] for c in me.get("/api/schedule").json()["classes"]] == ["Kept class"]


def test_us17_fail_a_room_outside_the_directory_is_refused_in_an_import_too(me):
    """US17 (Fail): a class can't be saved with a room that is not in the
    directory, whether it is typed in or read off a screenshot."""
    me.post("/api/schedule", json={**INF304, "subject": "Kept class"})
    res = me.post("/api/schedule/import", json={"classes": [INF304, ONLINE]})
    assert res.status_code == 400
    assert res.json()["detail"]["field"] == "room" and res.json()["detail"]["row"] == 1
    assert me.post("/api/schedule", json=ONLINE).status_code == 400
    # extra fields asking for an exception change nothing
    assert me.post("/api/schedule", json={**ONLINE, "outside": True}).status_code == 400
    assert [c["subject"] for c in me.get("/api/schedule").json()["classes"]] == ["Kept class"]


def test_the_import_preview_holds_back_a_class_without_a_directory_room():
    js = (STATIC / "schedule.js").read_text()
    assert "keep: !!rooms[i].on_campus" in js
    assert "choose its room from the list, or untick it" in js


def test_an_import_respects_the_size_of_a_timetable(me):
    many = [{**INF304, "start": f"{8 + i % 12:02d}:30", "end": f"{8 + i % 12:02d}:50", "day": i % 6}
            for i in range(MAX_CLASSES + 1)]
    assert me.post("/api/schedule/import", json={"classes": many}).status_code == 422
    me.post("/api/schedule", json=INF304)
    res = me.post("/api/schedule/import", json={"classes": many[:MAX_CLASSES], "replace": False})
    assert res.status_code == 400 and str(MAX_CLASSES) in res.json()["detail"]["message"]


def test_an_import_touches_only_your_own_week(me, them):
    them.post("/api/schedule", json={**INF304, "subject": "Their class"})
    me.post("/api/schedule/import", json={"classes": [INF304]})
    assert [c["subject"] for c in them.get("/api/schedule").json()["classes"]] == ["Their class"]


def test_an_empty_import_is_refused(me):
    assert me.post("/api/schedule/import", json={"classes": []}).status_code == 400


# ------------------------------------- the next class, its room gone from the directory
def test_a_next_class_whose_room_left_the_directory_leads_to_the_timetable():
    week = [{"class_id": 1, "subject": "CSS 280 [02-P]", "day": 0, "start": "18:30", "end": "19:20", "room": "VR 93"}]
    answer = index.search("where is my next class?", now=datetime(2026, 11, 2, 9, 0), timetable=lambda: week)
    assert "no longer in the room directory" in answer["summary"]
    assert answer["link"]["href"] == "/schedule"


def test_the_way_to_the_next_class_is_asked_the_way_a_reminder_asks_it():
    week = [{"class_id": 1, "subject": "INF 304", "day": 0, "start": "10:30", "end": "11:20", "room": "F202"},
            {"class_id": 2, "subject": "INF 321", "day": 0, "start": "08:30", "end": "09:20", "room": "D214"}]
    answer = index.search("How do I get to my next class?", now=datetime(2026, 11, 2, 10, 20),
                          timetable=lambda: week)
    assert answer["map"]["code"] == "F202"
    # from the class before, not the entrance
    assert answer["start"] == "D214" and answer["directions"]


# ------------------------------------------------------------ the calendar
def test_the_calendar_file_holds_every_class_weekly_with_a_reminder(me):
    me.post("/api/schedule/import", json={"classes": [INF304, MDE289]})
    res = me.get("/api/schedule.ics?lead=15")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/calendar")
    assert 'filename="sdu-timetable.ics"' in res.headers["content-disposition"]
    body = res.text
    assert body.startswith("BEGIN:VCALENDAR\r\n") and body.endswith("END:VCALENDAR\r\n")
    assert body.count("BEGIN:VEVENT") == 2 and body.count("RRULE:FREQ=WEEKLY") == 2
    assert body.count("TRIGGER:-PT15M") == 2
    # each with the way there
    unfolded = body.replace("\r\n ", "")
    assert "URL:http://testserver/?ask=How%20do%20I%20get%20to%20F202%3F" in unfolded
    assert unfolded.count("URL:") == 2


def test_a_calendar_line_is_folded_at_75_octets(me):
    me.post("/api/schedule", json={**INF304, "subject": "Д" * 80})
    for line in me.get("/api/schedule.ics").text.split("\r\n"):
        assert len(line.encode()) <= 75


def test_the_reminder_lead_is_bounded(me):
    assert me.get("/api/schedule.ics?lead=121").status_code == 422
    assert me.get("/api/schedule.ics?lead=-1").status_code == 422
    assert "VALARM" not in me.get("/api/schedule.ics?lead=0").text


def test_calendar_times_are_campus_time_written_in_utc():
    """08:30 in Almaty is 03:30 UTC (UTC+5 since March 2024): a phone with old
    time-zone files would put an "Asia/Almaty" time an hour out."""
    entry = {"class_id": 7, "subject": "INF 304", "day": 0, "start": "08:30", "end": "09:20",
             "room_label": "F202", "room_value": "F202", "where": "Floor 2 · Block F", "on_campus": True}
    wednesday = datetime(2026, 11, 4, 12, 0, tzinfo=CAMPUS_TZ)
    body = timetable_calendar([entry], "https://site.example", 10, 1, now=wednesday)
    # the series starts this week's Monday, so the week under way is in it too
    assert "DTSTART:20261102T033000Z" in body and "DTEND:20261102T042000Z" in body
    assert "UID:class-7-1@sdu-campus-assistant" in body


def test_the_first_meeting_is_this_weeks_day():
    sunday = datetime(2026, 11, 8, 23, 0, tzinfo=CAMPUS_TZ)
    assert first_meeting(5, "09:30", sunday).isoformat() == "2026-11-07T09:30:00+05:00"


# ------------------------------------------- the screenshot reader, under Node
NODE = shutil.which("node")


def run_reader(script: str) -> object:
    js = (STATIC / "schedule-ocr.js").as_posix()
    code = f"const O = require({json.dumps(js)});\n{script}"
    out = subprocess.run([NODE, "-e", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def portal_words(cells: dict, times: dict) -> tuple[dict, list]:
    """A made-up Course Schedule as an OCR would hand it back: the grid's lines,
    and words with their boxes. `cells` maps (column, row) to the lines of a cell."""
    xs = [27, 85, 200, 316, 431, 547, 662, 778]
    ys = [149, 184] + [184 + 55 * i for i in range(1, 15)]
    words = []

    def word(text, x, y):
        words.append({"text": text, "bbox": {"x0": x - 10, "y0": y - 6, "x1": x + 10, "y1": y + 6}})

    for col, day in enumerate(["Mo", "Tu", "We", "Th", "Fr", "Sa"], start=1):
        word(day, (xs[col] + xs[col + 1]) / 2, 166)
    for row, (start, end) in times.items():
        top = ys[row + 1]
        word(start, 56, top + 12)
        if end:
            word(end, 56, top + 28)
    for (col, row), lines in cells.items():
        top = ys[row + 1]
        for n, line in enumerate(lines):
            x = xs[col] + 20
            for token in line.split():
                word(token, x, top + 12 + n * 16)
                x += 25
    return {"xs": xs, "ys": ys}, words


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_the_reader_puts_each_cell_in_its_day_and_hour_and_joins_a_class_over_two_hours():
    grid, words = portal_words(
        cells={
            (1, 0): ["INF 304 (04.P]", "1 F202"],          # Monday 08:30, an icon crumb before the room
            (2, 1): ["INF 376 [03-N]", ": 11202"],         # Tuesday 09:30 ...
            (2, 2): ["INF 376 [03-N]", ": 11202"],         # ... and 10:30: one class
            (4, 3): ["INF 451 [15-7]", ": F304"],          # Thursday 11:30, P read as 7
            (1, 10): ["CSS 280 [02-P]", ": VR 93"],        # Monday 18:30, online
        },
        times={0: ("08:30", "09:20"), 1: ("09:30", None), 2: ("10:30", "11:20"),
               3: ("1:30", None),                          # 11:30 read as 1:30
               10: ("18:30", "19:20")})
    found = run_reader(f"console.log(JSON.stringify(O.readTable({json.dumps(words)}, {json.dumps(grid)}, 1)))")
    assert found["problem"] is None
    assert found["classes"] == [
        # the icon crumb "1" before F202 is dropped
        {"subject": "INF 304", "section": "04-P", "room": "F202", "day": 0, "start": "08:30", "end": "09:20"},
        {"subject": "CSS 280", "section": "02-P", "room": "VR 93", "day": 0, "start": "18:30", "end": "19:20"},
        {"subject": "INF 376", "section": "03-N", "room": "11202", "day": 1, "start": "09:30", "end": "11:20"},
        {"subject": "INF 451", "section": "15-P", "room": "F304", "day": 3, "start": "11:30", "end": "12:20"},
    ]
    # and the rooms as read go to the server, which finds them
    assert [index.read_room(c["room"], 40)["room_value"] for c in found["classes"]] == ["F202", "VR 93", "I202", "F304"]


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_the_reader_finds_the_table_by_its_yellow_lines_and_wipes_the_icons():
    script = """
      const w = 60, h = 40, data = new Uint8ClampedArray(w * h * 4).fill(255);
      const put = (x, y, rgb) => { const i = (y * w + x) * 4; data[i] = rgb[0]; data[i + 1] = rgb[1]; data[i + 2] = rgb[2]; };
      for (const x of [2, 20, 40, 58]) for (let y = 0; y < h; y++) put(x, y, [250, 209, 99]);
      for (const y of [1, 15, 30, 39]) for (let x = 0; x < w; x++) put(x, y, [250, 209, 99]);
      put(10, 8, [0, 0, 255]);      // a letter in the portal's blue
      put(11, 8, [40, 40, 40]);     // a grey one
      put(30, 8, [0, 28, 47]);      // the house icon
      put(31, 8, [230, 170, 120]);  // the teacher's face
      const g = O.findGrid({ width: w, height: h, data });
      const p = O.prepare({ width: w, height: h, data }, 1);
      const at = (x, y) => p.data[(y * w + x) * 4];
      console.log(JSON.stringify({ g, ink: [at(10, 8), at(11, 8), at(30, 8), at(31, 8), at(2, 20)] }));
    """
    out = run_reader(script)
    assert out["g"] == {"xs": [2, 20, 40, 58], "ys": [1, 15, 30, 39]}
    # text stays black; icons and the yellow lines turn white
    assert out["ink"] == [0, 0, 255, 255, 255]


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_the_reader_keeps_cleartype_edges_of_letters():
    """A screenshot taken on Windows draws grey text with orange and blue edges
    and the course's blue with light-blue ones. The edges are ink; a dark
    colour (the house icon) still is not."""
    script = """
      const w = 9, h = 1, data = new Uint8ClampedArray(w * h * 4).fill(255);
      const put = (x, rgb) => { data[x * 4] = rgb[0]; data[x * 4 + 1] = rgb[1]; data[x * 4 + 2] = rgb[2]; };
      put(1, [223, 175, 122]); put(2, [127, 106, 122]); put(3, [116, 164, 217]);  // a grey stroke
      put(5, [33, 117, 232]);                                                      // a blue edge
      put(7, [0, 28, 47]);                                                         // the house icon
      const p = O.prepare({ width: w, height: h, data }, 1);
      console.log(JSON.stringify([2, 5, 7].map((x) => p.data[x * 4])));
    """
    assert run_reader(script) == [0, 0, 255]


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_the_reader_finds_monday_when_its_name_is_misread():
    grid, words = portal_words(cells={(1, 0): ["INF 304 [04-P]", ": F202"]},
                               times={0: ("08:30", "09:20")})
    for word in words:
        if word["text"] == "Mo":
            word["text"] = "Ma"
    found = run_reader(f"console.log(JSON.stringify(O.readTable({json.dumps(words)}, {json.dumps(grid)}, 1)))")
    assert [(c["subject"], c["day"]) for c in found["classes"]] == [("INF 304", 0)]


# ------------------------------------------- the calendar subscription
def test_a_subscribed_calendar_reads_the_week_without_signing_in_and_follows_changes(me):
    me.post("/api/schedule", json=INF304)
    sub = me.get("/api/calendar/subscription").json()
    assert sub["lead"] == 10
    assert sub["webcal"].startswith("webcal://") and sub["webcal"].endswith(".ics")
    assert sub["google"].startswith("https://calendar.google.com/calendar/r?cid=webcal%3A%2F%2F")
    path = sub["url"].split("://", 1)[1].split("/", 1)[1]
    # the calendar app: no cookie at all
    with TestClient(app) as calendar:
        feed = calendar.get("/" + path)
        assert feed.status_code == 200
        assert feed.headers["content-type"].startswith("text/calendar")
        assert "SUMMARY:INF 304 [04-P]" in feed.text
        assert "TRIGGER:-PT10M" in feed.text
        assert "REFRESH-INTERVAL;VALUE=DURATION:PT1H" in feed.text
        # a class added on the site is in the next read, at the same link
        me.post("/api/schedule", json=MDE289)
        assert "SUMMARY:MDE 289 [12-N]" in calendar.get("/" + path).text
        # the reminder time changes, the link doesn't
        again = me.put("/api/calendar/subscription", json={"lead": 15}).json()
        assert again["url"] == sub["url"]
        assert "TRIGGER:-PT15M" in calendar.get("/" + path).text
        assert me.put("/api/calendar/subscription", json={"lead": 7}).status_code == 400
        # a new link: the old one stops
        fresh = me.post("/api/calendar/subscription/reset").json()
        assert fresh["url"] != sub["url"]
        assert calendar.get("/" + path).status_code == 404
        assert calendar.get("/" + fresh["url"].split("://", 1)[1].split("/", 1)[1]).status_code == 200
        assert calendar.get("/api/calendar/not-a-real-token.ics").status_code == 404


def test_a_calendar_link_opens_only_its_own_week(me, them, visitor):
    me.post("/api/schedule", json=INF304)
    them.post("/api/schedule", json=MDE289)
    mine = me.get("/api/calendar/subscription").json()["url"]
    theirs = them.get("/api/calendar/subscription").json()["url"]
    assert mine != theirs
    with TestClient(app) as calendar:
        body = calendar.get("/" + mine.split("://", 1)[1].split("/", 1)[1]).text
    assert "INF 304" in body and "MDE 289" not in body
    assert visitor.get("/api/calendar/subscription").status_code == 403


def test_a_visitor_sees_the_same_sections_on_every_page(visitor, me):
    """The map hid the timetable and the profile from a visitor while the events page
    showed them: every page is now marked for a visitor and the sections follow it."""
    for path in ("/", "/directory", "/events", "/schedule"):    # /profile sends a visitor to sign in
        page = visitor.get(path)
        assert page.status_code == 200, path
        assert re.search(r"<body\b[^>]* data-visitor>", page.text), path
        assert "data-visitor" not in me.get(path).text, path
    css = (Path(__file__).resolve().parent.parent / "static" / "finish.css").read_text()
    assert "body[data-visitor] .site-nav .nav-week" in css


def carried(page) -> dict | None:
    m = re.search(r'<script type="application/json" id="page-data">(.*?)</script>', page.text, re.S)
    return json.loads(m.group(1)) if m else None


def test_an_account_holders_week_comes_inside_the_page(me):
    """The timetable appeared a moment after the page: it waited for three requests
    in a row. The week now travels in the page, before any of its scripts."""
    assert carried(me.get("/schedule")) == {"classes": []}
    me.post("/api/schedule", json=INF304)
    page = me.get("/schedule")
    assert carried(page) == me.get("/api/schedule").json()
    body = page.text.index("<body")
    assert body < page.text.index('id="page-data"') < page.text.index("/static/schedule.js")


def test_a_visitors_timetable_page_carries_nothing(visitor):
    assert carried(visitor.get("/schedule")) is None


def test_a_class_name_cannot_end_the_carried_data(me):
    me.post("/api/schedule", json={**INF304, "subject": "</script><b>x"})
    page = me.get("/schedule")
    assert "</script><b>x" not in page.text
    assert carried(page)["classes"][0]["subject"] == "</script><b>x"


def test_the_sections_need_no_script_to_show():
    """The map's Timetable and Profile links, and the timetable page's two halves,
    are shown or hidden by the server's mark on <body>, not after a request."""
    index_html = (STATIC / "index.html").read_text()
    assert re.search(r'id="timetable-link"[^>]*>', index_html) and " hidden>" not in re.search(r'<a[^>]*id="timetable-link"[^>]*>', index_html).group(0)
    assert " hidden" not in re.search(r'<a[^>]*id="profile-link"[^>]*>', index_html).group(0)
    schedule_html = (STATIC / "schedule.html").read_text()
    assert '<div class="sch-page" id="member">' in schedule_html
    assert "body[data-visitor] .sch #member" in (STATIC / "finish.css").read_text()


def test_a_visitor_asking_for_the_profile_is_sent_to_sign_in(visitor):
    """US3 QA2: a visitor who opens /profile by its address is redirected to the
    sign-in page, which brings them back once they have an account; no profile shown."""
    res = visitor.get("/profile", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/login?next=%2Fprofile"
    page = visitor.get("/login?next=%2Fprofile")
    assert page.status_code == 200 and 'id="guest"' in page.text      # the sign-in page, no loop


def test_the_header_says_who_is_signed_in_on_every_page(visitor, me):
    """US1 QA1 (the name in the header) and US3 QA1 (the visitor's status), filled in
    by the server, so on every page and before any script runs."""
    for path in ("/", "/directory", "/events", "/schedule"):
        assert 'data-who="visitor"' in visitor.get(path).text, path
    for path in ("/", "/events", "/schedule", "/profile"):
        page = me.get(path).text
        assert 'data-who="account"' in page and '<span class="who-name" data-name="Aidana Serikova"></span>' in page, path



# ------------------------------------------- a screenshot taken on a phone
@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_the_reader_finds_a_phone_screenshots_pale_blurred_lines_in_a_tall_picture():
    """On a phone the portal is zoomed out: a line one pixel wide blends with the
    white (pale yellow) or the hours' blue (grey green), and the table is only a
    part of a tall screenshot, under the browser and above an empty page. A row
    line lost to the blur is put back from the even spacing of the hours."""
    script = """
      const w = 120, h = 400, data = new Uint8ClampedArray(w * h * 4).fill(255);
      const put = (x, y, rgb) => { const i = (y * w + x) * 4; data[i] = rgb[0]; data[i + 1] = rgb[1]; data[i + 2] = rgb[2]; };
      // the hours' column in blue, the table from y 100 to 220
      for (let y = 100; y <= 220; y++) for (let x = 10; x < 30; x++) put(x, y, [224, 243, 249]);
      for (const x of [10, 30, 60, 90, 118]) for (let y = 100; y <= 220; y++)
        put(x, y, x === 10 ? [221, 229, 218] : [233, 233, 209]);
      for (const y of [100, 120, 140, 160, 200, 220]) for (let x = 10; x <= 118; x++) put(x, y, [240, 243, 226]);
      // y 180 is lost to the blur; the browser's bar above is dark, the page below empty
      for (let y = 0; y < 40; y++) for (let x = 0; x < w; x++) put(x, y, [30, 30, 30]);
      console.log(JSON.stringify(O.findGrid({ width: w, height: h, data })));
    """
    g = run_reader(script)
    assert g["xs"] == [10, 30, 60, 90, 118]
    assert g["ys"] == [100, 120, 140, 160, 180, 200, 220]


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_the_reader_keeps_the_navy_a_phone_turns_the_course_blue_into():
    script = """
      const w = 5, h = 1, data = new Uint8ClampedArray(w * h * 4).fill(255);
      const put = (x, rgb) => { data[x * 4] = rgb[0]; data[x * 4 + 1] = rgb[1]; data[x * 4 + 2] = rgb[2]; };
      put(1, [96, 96, 150]);     // a course code on a phone
      put(3, [220, 240, 250]);   // the header's light blue fill
      const p = O.prepare({ width: w, height: h, data }, 1);
      console.log(JSON.stringify([1, 3].map((x) => p.data[x * 4])));
    """
    assert run_reader(script) == [0, 255]


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_the_reader_puts_right_what_a_blurred_screenshot_misreads():
    """The closing bracket read as a letter ("12-NI"), INF read as INK in a few
    cells, a group missed in one hour of two, the house icon's crumbs before a
    room, and a hall's two rooms read without their comma: the class is still
    one class, over both hours, in the department the rest of the table says."""
    grid, words = portal_words(
        cells={
            (1, 0): ["INF 304 [04-P]", ": F202"],
            (1, 1): ["INF 321 [03-P]", ": F204"],
            (2, 0): ["INK 451 [04-NI]", ": I301"],
            (4, 2): ["INF 376 [06-FI]", ": F305"],
            (2, 6): ["INF 304", ": 11101111"],               # 14:30, no group, rooms run together
            (2, 7): ["INF 304 [01-N]", ": 1110.11"],         # 15:30, the comma read as a dot
            (5, 6): ["INF 321 [01-N]", "e 1301"],            # Friday, an icon crumb before the room
            (5, 7): ["INF 321 [01-N]", ": 1301"],
        },
        times={0: ("08:30", "09:20"), 1: ("09:30", "10:20"), 6: ("14:30", "15:20"), 7: ("15:30", "16:20")})
    found = run_reader(f"console.log(JSON.stringify(O.readTable({json.dumps(words)}, {json.dumps(grid)}, 1)))")
    got = {(c["subject"], c["section"], c["day"], c["start"], c["end"]) for c in found["classes"]}
    assert ("INF 451", "04-N", 1, "08:30", "09:20") in got
    assert ("INF 376", "06-P", 3, "10:30", "11:20") in got
    assert ("INF 304", "01-N", 1, "14:30", "16:20") in got
    assert ("INF 321", "01-N", 4, "14:30", "16:20") in got
    assert len(found["classes"]) == 6


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_of_two_readings_the_one_with_real_rooms_wins():
    script = """
      const good = [{ room: "F202", section: "04-P" }, { room: "I 301", section: null }];
      const split = [{ room: "F202", section: "04-P" }, { room: "L011" }, { room: "130" }];
      console.log(JSON.stringify([O.score(good), O.score(split)]));
    """
    good, split = run_reader(script)
    assert good > split


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_a_dark_mode_screenshot_is_turned_back_to_light():
    """Samsung Internet's dark mode swaps the portal's light and dark and keeps its
    colours: the paper black, the lines dark gold, the course a light blue that
    turns back into a near-black navy."""
    script = """
      const w = 3, h = 1, data = new Uint8ClampedArray([18, 18, 18, 255,  110, 70, 0, 255,  223, 223, 255, 255]);
      const u = O.undark({ width: w, height: h, data });
      const p = O.prepare(u, 1);
      console.log(JSON.stringify({ paper: [...u.data.slice(0, 3)], line: [...u.data.slice(4, 7)], ink: p.data[8],
                                   light: O.undark({ width: 1, height: 1, data: new Uint8ClampedArray([250, 250, 250, 255]) }).data[0] }));
    """
    out = run_reader(script)
    assert out["paper"] == [237, 237, 237]
    assert out["line"][0] > 215 and out["line"][2] < 160      # the portal's yellow again
    assert out["ink"] == 0                                      # the course is writing
    assert out["light"] == 250                                  # a light picture is left alone


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_a_header_misread_lower_in_the_table_doesnt_move_the_header():
    """An icon's crumbs read as "mo" in two cells don't make a header of their row."""
    grid, words = portal_words(cells={(1, 0): ["INF 304 [04-P]", ": F202"], (2, 7): ["INF 304 [01-N] mo", ": I 110"],
                                      (2, 8): ["INF 304 [01-N] mo", ": I 110"]},
                               times={0: ("08:30", "09:20"), 7: ("15:30", "16:20")})
    found = run_reader(f"console.log(JSON.stringify(O.readTable({json.dumps(words)}, {json.dumps(grid)}, 1)))")
    assert [(c["subject"], c["day"], c["start"]) for c in found["classes"]] == [("INF 304", 0, "08:30"), ("INF 304", 1, "15:30")]


@pytest.mark.parametrize("read, room", [("221", "E221"), ("ri] 301", "I301"), ("nr F202", "F202")])
def test_a_room_read_short_or_with_crumbs_is_still_found(read, room):
    assert index.read_room(read, 40)["room_value"] == room


def test_a_bare_number_several_blocks_have_is_left_to_choose():
    assert index.read_room("301", 40)["on_campus"] is False


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_every_script_of_the_site_parses():
    """A slip in a script stops the whole page; it is caught here, not on the site."""
    for js in sorted(STATIC.glob("*.js")):
        out = subprocess.run([NODE, "--check", str(js)], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, f"{js.name}: {out.stderr}"


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_two_hours_in_one_hall_read_as_its_two_rooms_are_one_class():
    """The server knows "I 110" and "I 111" are one hall; a room it didn't know
    whose number ends the other's ("a 202" by I202) is that room."""
    script = """
      const row = (start, end, room_value, on_campus, extra = {}) =>
        ({ subject: "INF 304", section: "01-N", day: 1, start, end, room: room_value, room_value, on_campus, keep: on_campus, ...extra });
      const out = O.join([row("14:30", "15:20", "I110/I111", true), row("15:30", "16:20", "I110/I111", true),
                          { ...row("09:30", "10:20", "a 202", false), subject: "INF 376" }, { ...row("10:30", "11:20", "I202", true), subject: "INF 376" },
                          row("18:30", "19:20", "I110/I111", true)]);
      console.log(JSON.stringify(out.map((c) => [c.subject, c.start, c.end, c.room_value, c.keep])));
    """
    assert run_reader(script) == [["INF 376", "09:30", "11:20", "I202", True],
                                  ["INF 304", "14:30", "16:20", "I110/I111", True],
                                  ["INF 304", "18:30", "19:20", "I110/I111", True]]


@pytest.mark.skipif(not NODE, reason="Node isn't installed")
def test_a_table_running_off_the_picture_is_noticed():
    """Held sideways, a phone shows only the morning: the columns' borders go on
    past the last row's line to the bottom edge. A whole table has paper below it."""
    script = """
      const make = (h, bottom) => {
        const w = 120, data = new Uint8ClampedArray(w * h * 4).fill(255);
        const put = (x, y) => { const i = (y * w + x) * 4; data[i] = 250; data[i + 1] = 209; data[i + 2] = 99; };
        for (const x of [10, 40, 70, 100]) for (let y = 10; y <= Math.min(h - 1, bottom); y++) put(x, y);
        for (const y of [10, 40, 70]) for (let x = 10; x <= 100; x++) put(x, y);
        return { width: w, height: h, data };
      };
      const cut = make(90, 999), whole = make(200, 70);
      console.log(JSON.stringify([O.runsOff(cut, O.findGrid(cut)), O.runsOff(whole, O.findGrid(whole))]));
    """
    cut, whole = run_reader(script)
    assert cut is True
    assert whole is False
