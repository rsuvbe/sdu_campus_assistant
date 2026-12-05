"""
What a check of all 28 stories against the story sheet found on the live site, and
its fixes (2026-12-06): a wrong-location report on the places of the map that are
not rooms (US27), a code in a block there is not (US6), a lone "q" read as Kazakh
(US22), the plan opening too far out to read (US9), the administrators' page title
left in English (US21). The header's name and visitor's pass (US1, US3) and the
visitor sent to sign in from /profile (US3) are in tests/test_timetable_page.py.
"""
import json
import re

import pytest
from fastapi.testclient import TestClient

from app import main
from app.i18n import detect
from app.main import BASE_DIR, app, index, users

STATIC = BASE_DIR / "static"
PASSWORD = "Campus#2026"
ADMIN = "240180001@sdu.edu.kz"


def someone(email: str) -> TestClient:
    c = TestClient(app)
    res = c.post("/api/auth/register", json={"email": email, "password": PASSWORD, "full_name": "Aidana Serikova"})
    if res.status_code != 200:
        res = c.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200, res.text
    return c


@pytest.fixture()
def admin(monkeypatch):
    monkeypatch.setattr(main, "ADMINS", {ADMIN})
    return someone(ADMIN)


@pytest.fixture(autouse=True)
def no_reports():
    def wipe():
        with users._connect() as conn:
            conn.execute("DELETE FROM location_reports")
    wipe()
    yield
    wipe()


def visitor() -> TestClient:
    c = TestClient(app)
    c.post("/api/auth/guest")
    return c


# ------------------------------------------------ US27: every result can be reported
@pytest.mark.parametrize("code, label", [("SDU-LIFE", "SDU Life Centre"), ("WIFI-ZONE", "Wi-Fi Zone"),
                                         ("SPORTS-GROUND", "Sports ground"), ("STUDENT-HOUSE", "Student House")])
def test_a_place_of_the_map_that_is_not_a_room_can_be_reported(admin, code, label):
    res = visitor().post("/api/reports", json={"kind": "place", "target": code, "comment": "The door is on the other side."})
    assert res.status_code == 201, res.text
    listed = admin.get("/api/admin/reports").json()["reports"]
    assert [(r["kind"], r["target_id"], r["label"]) for r in listed] == [("place", code, label)]


def test_a_place_that_is_not_on_the_map_is_refused():
    res = visitor().post("/api/reports", json={"kind": "place", "target": "NOWHERE", "comment": "Wrong."})
    assert res.status_code == 400


@pytest.mark.parametrize("question", ["SDU Life", "Wi-Fi Zone", "sports ground"])
def test_the_answer_about_a_place_carries_what_the_report_names(question):
    """app.js reportTarget reads the place's code off a "site" answer."""
    a = index.search(question)
    assert a["kind"] == "site" and (a.get("building") or {}).get("code")
    js = (STATIC / "app.js").read_text()
    assert 'if (d.kind === "site" && (d.building?.code || d.map?.code)) return { kind: "place"' in js


def test_the_administrators_see_a_place_report_without_a_room_to_correct():
    js = (STATIC / "admin.js").read_text()
    assert 'r.kind === "place" ? t("Place")' in js and '${r.kind === "place" ? "" :' in js


# ------------------------------------------------ US6: a code in a block there is not
@pytest.mark.parametrize("question", ["Z999", "z999?", "Q 512"])
def test_a_code_in_a_block_there_is_not_is_said_to_be_not_on_file(question):
    a = index.search(question)
    assert a["kind"] == "not_found" and a["title"].startswith("No room ")
    assert "block letter" in a["summary"]                     # the format of a code
    assert a["suggestions"] == ["D103", "G215", "Red Hall", "Library"]


def test_a_question_that_is_no_code_still_gets_the_examples():
    a = index.search("what should I do today")
    assert a["kind"] == "no_match" and a["suggestions"]


# ------------------------------------------------ US22: a lone "q" is no Kazakh
@pytest.mark.parametrize("question, lang", [("Q1", None), ("q1", None), ("qaida", "kk"),
                                            ("kitaphana qaida", "kk"), ("Wo ist D103?", "en")])
def test_a_lone_q_does_not_make_a_question_kazakh(question, lang):
    assert detect(question) == lang


# ------------------------------------------------ US9: the plan opens readable
def test_the_plan_opens_close_enough_to_read_its_room_labels():
    """Room labels are 15 plan units high (styles.css); at the opening scale they
    are 9 px on the screen. The first floor opens there, on the main lobby."""
    css = (STATIC / "styles.css").read_text()
    label = float(re.search(r"\.plan \.room text \{[^}]*font-size: (\d+)px", css).group(1))
    js = (STATIC / "app.js").read_text()
    scale = float(re.search(r"const OPENING_SCALE = ([\d.]+);", js).group(1))
    assert label * scale >= 9
    assert "if (opening && !focus) openingView();" in js


# ------------------------------------------------ US21: every page title translated
@pytest.mark.parametrize("lang", ["ru", "kk"])
def test_the_administrators_page_title_is_translated_like_the_others(lang):
    pages = json.loads((STATIC / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))["pages"]
    brand = pages["SDU Campus Assistant"]
    assert pages["Administration · SDU Campus Assistant"].endswith(" · " + brand)
