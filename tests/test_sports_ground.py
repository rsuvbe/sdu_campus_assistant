"""
The sports ground: a place on the grounds you can ask the way to, like the
Student House and SDU Life Centre, though it is an open field, not a building.
"""
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.site import build_grounds


@pytest.fixture()
def visitor():
    c = TestClient(app)
    c.post("/api/auth/guest")
    return c


@pytest.mark.parametrize("q", ["Sports ground", "how do I get to the sports ground", "football field",
                               "спортплощадка", "где стадион", "спорт алаңы"])
def test_the_sports_ground_is_found_in_every_language(visitor, q):
    a = visitor.get("/api/search", params={"q": q}).json()
    assert a["kind"] == "site" and a["building"]["code"] == "SPORTS-GROUND", q
    assert a["map"]["site"] and a["map"]["walk"], q


def test_the_way_there_goes_out_west_and_down_the_drive(visitor):
    r = visitor.get("/api/route", params={"to": "Sports ground", "from": "D103"}).json()
    assert r["kind"] == "route"
    assert "the sports ground" in r["summary"]
    assert r["steps"][-1] == "Follow the drive south a little way: the sports ground is on your right."
    assert any(leg.get("outside") for leg in r["legs"])
    # the other door is offered as another way
    assert [a["label"] for a in r["alternatives"]] == ["Out by the west exit beside Doner House"]


def test_the_way_there_reads_in_russian(visitor):
    visitor.cookies.set("sdu-lang", "ru")
    r = visitor.get("/api/route", params={"to": "Sports ground", "from": "D103"}).json()
    assert r["steps"][-1] == "Пройдите немного по дороге на юг: спортплощадка будет справа."


def test_a_room_inside_is_still_a_room():
    # "Sport Hall" stays in SDU Life Centre, table tennis stays in Block F
    c = TestClient(app)
    c.post("/api/auth/guest")
    assert c.get("/api/search", params={"q": "Sport Hall"}).json()["building"]["code"] == "SDU-LIFE"
    assert c.get("/api/search", params={"q": "table tennis"}).json()["kind"] == "service"


def test_it_is_drawn_once_as_a_field_you_can_tap():
    g = build_grounds()
    field = next(b for b in g["buildings"] if b["code"] == "SPORTS-GROUND")
    assert field["ground"] is True
    assert not any(gr["label"] == "Sports ground" for gr in g["grounds"])


# ------------------------------------------------------------- starting outside
@pytest.mark.parametrize("start", ["SDU Life Centre", "sdu life centre", "SDU LIFE", "Sport Hall"])
def test_a_route_can_start_at_another_place_of_the_grounds(visitor, start):
    """The start field offers SDU Life Centre and the Student House: they are starts too,
    whatever the case they are typed in."""
    r = visitor.get("/api/route", params={"to": "Sports ground", "from": start}).json()
    assert r["kind"] == "route", start
    assert r["steps"] == ["Walk out to the drive.", "Walk east along the drive.",
                          "Walk north along the drive.", "The sports ground is in front of you."]
    assert r["legs"][0]["outside"] and len(r["legs"]) == 1


def test_from_the_student_house_to_sdu_life_centre_is_south_along_the_drive(visitor):
    r = visitor.get("/api/route", params={"to": "SDU Life Centre", "from": "общежитие"}).json()
    assert r["kind"] == "route" and "Walk south along the drive." in r["steps"]
    assert r["steps"][-1] == "SDU Life Centre is in front of you."


def test_from_a_place_of_the_grounds_into_a_room_goes_in_by_the_nearest_door(visitor):
    r = visitor.get("/api/route", params={"to": "D103", "from": "SDU Life Centre"}).json()
    assert r["kind"] == "route"
    assert r["steps"][0] == "Walk out to the drive."
    assert "Come in by the west entrance by Block G." in r["steps"]
    assert r["legs"][0]["outside"] and not r["legs"][-1].get("outside")
    # from Block I's end of the campus, the door at the south end of Block I is nearer
    i = visitor.get("/api/route", params={"to": "I110", "from": "SDU Life Centre"}).json()
    assert "Come in by the exit at the south end of Block I." in i["steps"]


def test_starting_where_you_are_going(visitor):
    r = visitor.get("/api/route", params={"to": "Sports ground", "from": "sports ground"}).json()
    assert r["steps"] == ["You're already at Sports ground."]


# ------------------------------------------------------------- in every language
@pytest.mark.parametrize("lang, start, to", [
    ("ru", "Студенческий дом", "D103"), ("ru", "студенческий дом", "Спортплощадка"),
    ("ru", "D103", "Студенческий дом"), ("ru", "Спортплощадка", "Студенческий дом"),
    ("kk", "Студенттер үйі", "D103"), ("kk", "D103", "Студенттер үйі"),
    ("kk", "Спорт алаңы", "Студенттер үйі"), ("kk", "спорт аланы", "SDU Life Centre"),
    ("en", "Student House", "D103"), ("en", "sports ground", "SDU Life Centre"),
])
def test_a_place_is_understood_by_the_name_the_site_shows_it_by(visitor, lang, start, to):
    """In Russian and Kazakh the interface calls the Student House «Студенческий дом» and
    «Студенттер үйі»: typed back as a start or a destination, they are understood."""
    visitor.cookies.set("sdu-lang", lang)
    r = visitor.get("/api/route", params={"to": to, "from": start}).json()
    assert r["kind"] == "route", (lang, start, to)


@pytest.mark.parametrize("lang, start", [("en", "Wi-Fi zone"), ("ru", "Wi-Fi зона"), ("kk", "шаңырақ")])
def test_the_wi_fi_zone_is_a_start_too(visitor, lang, start):
    visitor.cookies.set("sdu-lang", lang)
    r = visitor.get("/api/route", params={"to": "D103", "from": start}).json()
    assert r["kind"] == "route", (lang, start)


@pytest.mark.parametrize("lang, start, first", [
    ("en", "Wi-Fi zone", "Start at the Wi-Fi Zone."),
    ("ru", "Wi-Fi зона", "Отправная точка: Wi-Fi зона."),
    ("kk", "шаңырақ", "Бастау нүктесі: Wi-Fi аймағы."),
])
def test_from_the_wi_fi_zone_you_are_already_inside(visitor, lang, start, first):
    """The Wi-Fi Zone is in the main lobby: the walk from it doesn't begin by coming in."""
    visitor.cookies.set("sdu-lang", lang)
    r = visitor.get("/api/route", params={"to": "D103", "from": start}).json()
    assert r["steps"][0] == first


@pytest.mark.parametrize("q", ["from the wi-fi zone to D103", "от вай-фай зоны до D103", "шаңырақ зонадан D103-ке"])
def test_a_question_from_the_wi_fi_zone_starts_there(visitor, q):
    a = visitor.get("/api/search", params={"q": q}).json()
    assert (a.get("directions") or a)["steps"][0] != "Come in through the main entrance into the main lobby."
    assert "Wi-Fi" in (a.get("directions") or a)["steps"][0]


def test_from_the_main_entrance_you_still_come_in(visitor):
    r = visitor.get("/api/route", params={"to": "D103", "from": "main entrance"}).json()
    assert r["steps"][0] == "Come in through the main entrance into the main lobby."


def test_the_courts_north_of_the_field_are_part_of_the_sports_ground():
    """The two courts above the field are drawn apart, as they are, but they are the
    sports ground: no longer empty unnamed grounds."""
    g = build_grounds()
    field = next(b for b in g["buildings"] if b["code"] == "SPORTS-GROUND")
    assert len(field["parts"]) == 2
    tops = [min(p[1] for p in part) for part in field["parts"]]
    assert all(t < min(p[1] for p in field["points"]) for t in tops)
    courts = {tuple(map(tuple, part)) for part in field["parts"]}
    assert not any(tuple(map(tuple, gr["points"])) in courts for gr in g["grounds"])
    # the other buildings carry no parts
    assert all(b["parts"] == [] for b in g["buildings"] if b["code"] != "SPORTS-GROUND")
