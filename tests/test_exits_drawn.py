"""
Doors out on the map: each is drawn at the end of the passage it is reached by
(from a wing's end, the corridor or the open floor), can start a route, and no
two marks are drawn on one another. Stairs and lifts are drawn where the walk
steps onto them, and an answer's landmark ring is there too.
"""
import math
from pathlib import Path

from app.main import campus_map, index, router

APP_JS = (Path(__file__).resolve().parent.parent / "static" / "app.js").read_text()


def test_every_door_out_can_start_a_route_and_most_have_a_passage():
    exits = [lm for lm in campus_map.floors[1]["landmarks"] if lm["type"] == "exit"]
    assert exits and all(lm.get("key") in router.exits for lm in exits)
    with_passage = [lm for lm in exits if lm.get("from")]
    assert len(with_passage) >= len(exits) - 1          # the door at the very end of a corridor needs none
    side = next(lm for lm in exits if lm["name"] == "side exit between Blocks D and E")
    spine = campus_map.floors[1]["spines"][0]["x"]
    assert side["from"][0] == spine                       # it is reached from the central corridor


def test_a_route_starts_from_a_door_out_by_its_name():
    r = index.directions("D103", "side exit between Blocks D and E")
    assert r["kind"] == "route" and r["steps"][0] == "Come in by the side exit between Blocks D and E."


def test_stairs_are_drawn_where_the_walk_steps_onto_them():
    stairs = next(lm for lm in campus_map.floors[1]["landmarks"]
                  if lm["name"] == "stairwell at the far end of the Block F wing")
    assert stairs.get("draw") == router.mark_spots()[(1, "stairs", stairs["name"])]
    ring = index.search("F107")["map"]["landmark"]
    assert [ring["x"], ring["y"]] == stairs["draw"]


def test_the_map_moves_marks_apart_and_makes_doors_pressable():
    assert "marks that would sit on one another" in APP_JS
    assert "startFromExit(lm)" in APP_JS and "state.pendingStart" in APP_JS
    assert 'class: "passage"' in APP_JS


def _box(code):
    r = next(r for r in campus_map.floors[1]["rooms"] if r["code"] == code)
    xs, ys = [p[0] for p in r["points"]], [p[1] for p in r["points"]]
    return min(xs), max(xs), min(ys), max(ys)


def test_the_canteen_staircase_stands_against_the_cafeteria_with_table_tennis_in_front():
    stairs = next(lm for lm in campus_map.floors[1]["landmarks"] if lm["name"] == "Red Canteen staircase")
    cafeteria, tennis = _box("CAFETERIA"), _box("TABLE-TENNIS")
    assert cafeteria[3] < stairs["y"] < tennis[2]
    assert stairs["y"] - 13 - cafeteria[3] < 15            # right against the cafeteria's south wall
    assert tennis[0] <= stairs["x"] <= tennis[1]            # and table tennis in front of it


def test_from_the_west_entrance_the_canteen_stairs_are_straight_across_the_floor():
    r = index.directions("Red Canteen 3rd floor", "west entrance by Block G")
    leg = r["legs"][0]["points"]
    length = sum(math.dist(a, b) for a, b in zip(leg, leg[1:]))
    assert length < 400                                     # it went round by the corridor: about 580
    assert max(p[0] for p in leg) < campus_map.floors[1]["spines"][0]["x"] - 100


def test_the_shop_stands_against_the_cafeteria_too():
    cafeteria, shop = _box("CAFETERIA"), _box("AY-MARKET")
    assert shop[2] == cafeteria[3]                          # its north wall is the cafeteria's south wall
    stairs = next(lm for lm in campus_map.floors[1]["landmarks"] if lm["name"] == "Red Canteen staircase")
    assert stairs["x"] + 13 < shop[0]                       # beside the staircase, not over it
