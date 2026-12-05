"""
The exit at the south end of Block I's corridor: a door of floor 1, and the
shortest way out to SDU Life Centre from Blocks H and I.
"""
import pytest
from fastapi.testclient import TestClient

from app.main import app, campus_map


@pytest.fixture()
def visitor():
    c = TestClient(app)
    c.post("/api/auth/guest")
    return c


def test_it_is_drawn_at_the_end_of_the_corridor():
    floor = campus_map.floors[1]
    door = next(lm for lm in floor["landmarks"] if lm["name"] == "exit at the south end of Block I")
    spine = floor["spines"][0]
    assert door["type"] == "exit"
    assert abs(door["x"] - spine["x"]) < 5 and spine["y1"] - 30 < door["y"] <= spine["y1"]


def test_from_block_i_the_way_to_sdu_life_goes_out_by_it(visitor):
    r = visitor.get("/api/route", params={"to": "SDU Life Centre", "from": "I110"}).json()
    assert r["kind"] == "route"
    assert "Go out by the exit at the south end of Block I." in r["steps"]
    assert r["steps"][-1] == "SDU Life Centre is the building on your left."


def test_from_the_main_entrance_it_is_another_way_not_the_way(visitor):
    r = visitor.get("/api/route", params={"to": "SDU Life Centre"}).json()
    assert "west entrance by Block G" in r["summary"]
    assert "Out by the exit at the south end of Block I" in [a["label"] for a in r["alternatives"]]
