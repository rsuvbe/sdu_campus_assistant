"""
"From X to Y" typed into the search box, with a place of the grounds at one end
(SDU Life Centre, the Student House, the sports ground): the answer is the
destination's card with the same walk the card's "Starting from" gives
(GET /api/route), in English, Russian and Kazakh. Before, the search box started
every such walk at the main entrance, or gave no walk at all.
"""
import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def visitor():
    c = TestClient(app)
    c.post("/api/auth/guest")
    return c


def ask(c, q):
    return c.get("/api/search", params={"q": q}).json()


# question, the card's code, where the walk starts
CASES = [
    ("from SDU Life to D103", "D103", "SDU-LIFE"),
    ("SDU Life -> F204", "F204", "SDU-LIFE"),
    ("from Blue Hall to D103", "D103", "SDU-LIFE"),
    ("from D103 to SDU Life", "SDU-LIFE", "D103"),
    ("how do I get to SDU Life from D103", "SDU-LIFE", "D103"),
    ("from SDU Life to the sports ground", "SPORTS-GROUND", "SDU-LIFE"),
    ("from the main entrance to the sports ground", "SPORTS-GROUND", None),
    ("from SDU Life to Wi-Fi Zone", "WIFI-ZONE", "SDU-LIFE"),
    ("от стадиона до D103", "D103", "SPORTS-GROUND"),
    ("из D103 на стадион", "SPORTS-GROUND", "D103"),
    ("как пройти на стадион из D103", "SPORTS-GROUND", "D103"),
    ("из сду лайф центра в F204", "F204", "SDU-LIFE"),
    ("из лайф центра на спортплощадку", "SPORTS-GROUND", "SDU-LIFE"),
    ("D103-тен стадионға қалай барамын", "SPORTS-GROUND", "D103"),
    ("жатақханадан F204-ке", "F204", "STUDENT-HOUSE"),
]


@pytest.mark.parametrize("q, to, start", CASES)
def test_the_search_box_walks_from_the_start_it_was_given(visitor, q, to, start):
    a = ask(visitor, q)
    d = a.get("directions")
    assert d and d["kind"] == "route", q
    assert a["map"]["code"] == to and d["to"]["code"] == to, q
    if start:
        assert d["from"]["code"] == start, q
    else:
        assert d["from"].get("exit") == "EXIT_F1_MAIN", q


@pytest.mark.parametrize("q, to, frm", [
    ("from SDU Life to D103", "D103", "SDU Life"),
    ("from D103 to SDU Life", "SDU Life", "D103"),
    ("from SDU Life to the sports ground", "sports ground", "SDU Life"),
])
def test_the_search_box_and_the_route_give_the_same_walk(visitor, q, to, frm):
    a = ask(visitor, q)
    r = visitor.get("/api/route", params={"to": to, "from": frm}).json()
    assert a["directions"]["steps"] == r["steps"] and a["directions"]["summary"] == r["summary"]


def test_a_start_nobody_knows_starts_at_the_entrance_and_says_so(visitor):
    a = ask(visitor, "from my dorm to SDU Life")       # "my dorm" is somebody's own (US14)
    assert a["map"]["code"] == "SDU-LIFE"
    assert a["directions"]["from"].get("exit") == "EXIT_F1_MAIN"
    assert "my dorm" in a["directions"]["note"]


def test_the_wi_fi_zone_from_outside_goes_in_by_the_nearest_door_then_to_the_lobby(visitor):
    r = visitor.get("/api/route", params={"to": "Wi-Fi Zone", "from": "SDU Life"}).json()
    assert r["kind"] == "route" and r["to"]["code"] == "WIFI-ZONE"
    assert r["legs"][0]["outside"] and not r["legs"][-1]["outside"]
    assert r["steps"][-1].startswith("The Wi-Fi Zone is")


def test_a_trip_between_rooms_is_as_before(visitor):
    a = ask(visitor, "from F204 to D103")
    assert a["map"]["code"] == "D103" and a["directions"]["from"]["code"] == "F204"


# ------------------------------------- the card's "Starting from", in any case
@pytest.mark.parametrize("frm, start", [
    ("стадиона", "SPORTS-GROUND"),
    ("от стадиона", "SPORTS-GROUND"),
    ("к стадиону", "SPORTS-GROUND"),
    ("общежития", "STUDENT-HOUSE"),
    ("из общежития", "STUDENT-HOUSE"),
    ("Студенческого дома", "STUDENT-HOUSE"),
    ("сду лайф центра", "SDU-LIFE"),
    ("спортзала", "SDU-LIFE"),
    ("SDU Life-тан", "SDU-LIFE"),
    ("жатақханадан", "STUDENT-HOUSE"),
    ("красного зала", "RED-HALL"),
    ("D103-тен", "D103"),
    ("from D103", "D103"),
])
def test_the_start_field_reads_a_place_in_any_case(visitor, frm, start):
    r = visitor.get("/api/route", params={"to": "F204", "from": frm, "lang": "ru"}).json()
    assert r["kind"] == "route", (frm, r)
    assert r["from"]["code"] == start, frm


@pytest.mark.parametrize("frm", ["главного входа", "от главного входа", "басты кіреберістен"])
def test_the_entrance_in_another_case_is_the_entrance(visitor, frm):
    r = visitor.get("/api/route", params={"to": "F204", "from": frm}).json()
    assert r["kind"] == "route" and r["from"].get("exit") == "EXIT_F1_MAIN", frm


@pytest.mark.parametrize("to, code", [("стадиона", "SPORTS-GROUND"), ("библиотеки", "LIBRARY"),
                                      ("кітапханаға", "LIBRARY")])
def test_the_destination_reads_in_any_case_too(visitor, to, code):
    r = visitor.get("/api/route", params={"to": to, "from": "D103"}).json()
    assert r["kind"] == "route" and r["to"]["code"] == code, to


def test_what_isnt_understood_is_said_back_as_it_was_typed(visitor):
    r = visitor.get("/api/route", params={"to": "F204", "from": "абракадабра", "lang": "ru"}).json()
    assert r["kind"] == "route_error" and "абракадабра" in r["title"]
    r = visitor.get("/api/route", params={"to": "абракадабры", "from": "D103", "lang": "ru"}).json()
    assert r["kind"] == "route_error" and "абракадабры" in r["title"]
