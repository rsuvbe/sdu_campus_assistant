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


# ---------------------------------------------- Block I has Block H's stairs and exits
def test_block_i_has_the_exits_of_block_h_in_the_same_places():
    """The user, on campus (2026-12-06): Block I's stairs and exits are as Block H's.
    Its wing is drawn in the same places of the sheet as H's, so are they."""
    from app.main import index
    exits = index.router.exits
    assert {"EXIT_F1_I_ROW", "EXIT_F1_I_END", "EXIT_F1_I_SOUTH"} <= set(exits)
    import sqlite3
    from app.main import BASE_DIR
    with sqlite3.connect(BASE_DIR / "data" / "campus.db") as c:
        pos = {k: (x, y) for k, x, y in c.execute("SELECT landmark_id, x, y FROM landmarks")}
    for h, i in (("EXIT_F1_H_ROW", "EXIT_F1_I_ROW"), ("EXIT_F1_H_END", "EXIT_F1_I_END"),
                 ("STAIRS_H1", "STAIRS_I1"), ("STAIRS_H2", "STAIRS_I2"), ("STAIRS_H3", "STAIRS_I3")):
        assert pos[h] == pos[i], (h, i)


def test_a_walk_up_in_block_i_takes_the_stairwell_at_the_far_end_of_its_wing():
    from app.main import index
    r = index.directions("I305", "I105")
    assert r["steps"][0] == ("Leave I105, turn right and walk to the far end of the Block I wing; "
                             "take the stairwell there up to floor 3.")
