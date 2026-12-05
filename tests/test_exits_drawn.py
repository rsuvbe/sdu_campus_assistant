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
