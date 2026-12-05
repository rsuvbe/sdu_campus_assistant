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
