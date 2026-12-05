"""
Campus search + directions engine (US1 — Conversational Location Search).

Everything is loaded from data/campus.db once at startup into memory
(~250 rooms), so every request is answered in well under a millisecond
and the engine is safe to share between server threads.

How directions are derived (nothing is invented):
  * every plan sheet has a central corridor running top-to-bottom and
    classroom wings branching off to the right (sheet_geometry table);
  * inside a wing, rooms split into two rows around the wing corridor.
    Walking into the wing (to the right on the plan) the upper row is on
    your LEFT and the lower row on your RIGHT;
  * door order = order along the wing, counted from the central corridor;
  * "opposite" = the room in the other row at the closest position;
  * landmarks = exits (floor 1), wing-end stairwells and the staircases at the
    start of each wing (floors 2-3);
  * Blocks A and B are the exception: they sit north of the lobby, along a
    foyer that runs east from it, so their rooms are counted along that foyer.
"""
from __future__ import annotations

import difflib
import math
import re
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from contextvars import ContextVar

from .i18n import current as current_lang, human_list, t, tn

# the question as it was asked, before it was put into the parser's words (US22):
# a list's title quotes it, not "laboratory" for "зертханалар"
ASKED: ContextVar[str | None] = ContextVar("asked", default=None)

def _campus_zone() -> ZoneInfo:
    """Campus time. Kazakhstan moved to UTC+5 in March 2024, and a server's own
    time-zone files can be older than that, so the copy bundled with the tzdata
    package (kept current in requirements.txt) is preferred to the system's."""
    try:
        from importlib.resources import files
        with files("tzdata.zoneinfo").joinpath("Asia/Almaty").open("rb") as fh:
            return ZoneInfo.from_file(fh, key="Asia/Almaty")
    except (ImportError, FileNotFoundError, ModuleNotFoundError):
        return ZoneInfo("Asia/Almaty")


CAMPUS_TZ = _campus_zone()
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
ORDINALS = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", 6: "sixth",
            7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth"}

DEPARTMENTS = {
    "LAW": "Faculty of Law & Social Sciences",
    "PHIL": "Faculty of Education & Humanities",
    "ENG": "Faculty of Engineering & Natural Sciences",
    "ECO": "SDU Business School",
    "MAIN": "Shared university space",
}
ROOM_TYPES = {"CLASS": "Classroom", "LAB": "Laboratory room", "HALL": "Lecture hall",
              "SPEC": "Specialised room", "SPORT": "Sport and games", "FREEDOM": "Open space",
              "FOOD": "Food and drink", "STUDY": "Study space", "LIBRARY": "Library",
              "WC": "Restroom", "WC_STAFF": "Restroom, staff only", "OFFICE": "Office",
              "INFO": "Information desk", "WARDROBE": "Wardrobe", "SHOP": "Shop", "ROOM": "Room"}

# What a room's purpose says when it says no more than the room's kind.
GENERIC_PURPOSES = set(ROOM_TYPES.values()) | {"Sports and games"}

# Words that say nothing about what a room is for. What is left of a question
# after removing them is matched against each room's purpose and name.
PURPOSE_STOPWORDS = {
    "where", "what", "which", "who", "how", "the", "and", "any", "all", "every", "list", "show", "find",
    "need", "want", "get", "there", "here", "near", "nearest", "closest", "can", "you", "tell", "please",
    "are", "is", "a", "an", "of", "in", "on", "at", "to", "for", "me", "my", "i", "do", "does", "go",
    "floor", "block", "building", "campus", "sdu", "room", "rooms", "some", "with", "open", "now",
    "где", "как", "найти", "есть", "все", "мне", "нужен", "нужна", "нужно", "покажи",
}
# Where a question names a room it is coming from, not going to: "I'm in D101".
ORIGIN_RE = re.compile(r"(?:\b(?:in|at|from|near|by|leaving)|\bиз|\bв|\bот|около|возле|рядом с)"
                       r"\s+(?:room\s+|кабинет\w*\s+|аудитори\w*\s+)?$")
CODE_FORMAT_HINT = ("Room codes are a block letter (A to I) and three digits, the first of which is the "
                    "floor: D103 is on floor 1 of Block D.")

# Blocks that do not hang off the central corridor. Blocks A and B are reached
# through the lobby: a foyer runs east from it, with B114 and the Library on its
# north side, Block B's restroom and offices on its south side, and Red Hall
# (Block A) at the far end.
NORTH_BLOCKS = {"A", "B"}
# The foyer's centre line on the floor-1 front sheet; rooms above it are on
# your left as you walk in from the lobby.
NORTH_FOYER_Y = 140.0
BLOCK_ORDER = "ABCDEFGHI"

# Cyrillic letters that look like block letters (people type "Д103", "Н304").
CYR_TO_LAT = str.maketrans({"б": "b", "с": "c", "д": "d", "е": "e", "ф": "f", "г": "g",
                            "н": "h", "и": "i", "і": "i"})
# What an OCR reads in place of a block letter: an I as a 1, an l, a bar, or the
# house icon's crumbs before it as an S or a T; a D as a 0, a B as an 8.
OCR_LOOKALIKES = {"1": "I", "L": "I", "|": "I", "!": "I", "J": "I", "T": "I", "]": "I", "[": "I", "S": "IB",
                  "0": "D", "O": "D", "8": "B", "6": "G", "E": "F", "F": "E", "H": "I"}
# a block letter B-I, not glued to a preceding letter, then 3 digits
CODE_RE = re.compile(r"(?<![^\W\d_])([b-i])\s?-?\s?(\d{3})(?!\d)")
BARE_NUMBER_RE = re.compile(r"(?<!\d)(\d{3})(?!\d)")
# "block F", "в блоке F", "корпус Д": a block named by its letter inside a sentence
# which of several numbered places: "4", "No. 4", "№4", "#4", "four", "fourth"
TWIN_NUMBER_RE = re.compile(r"(?:\bno\.?|№|#|\bnumber|\bномер)?\s*(?<![\d])(?<!floor )(?<!floor)(?<!этаж )(?<!этаже )"
                            r"([1-9])(?!\s*(?:st|nd|rd|th)?\s*(?:floor|этаж))(?![\d])"
                            r"|\b(one|two|three|four|first|second|third|fourth|один|два|три|четыре|перв\w*|втор\w*|трет\w*|четв[её]рт\w*)\b"
                            r"(?!\s*(?:floor|этаж))")
TWIN_WORDS = {"one": 1, "first": 1, "один": 1, "перв": 1, "two": 2, "second": 2, "два": 2, "втор": 2,
              "three": 3, "third": 3, "три": 3, "трет": 3, "four": 4, "fourth": 4, "четыре": 4, "четв": 4}
# "No. 4" on its own: what the plan prints in a numbered hall
TWIN_ALONE_RE = re.compile(r"^\s*(?:no\.?|№|#|number|номер)\s*([1-9])\s*[?.!]*\s*$")
# "on the 3rd floor", "floor 3", "3 этаж", "на третьем этаже"
FLOOR_WORD_RE = re.compile(r"\b([1-3])(?:st|nd|rd|th)?\s*(?:floor|этаж)|\b(?:floor|этаж[а-яё]*)\s*([1-3])\b"
                           r"|\b(first|second|third|перв|втор|трет)\w*\s+(?:floor|этаж)")
FLOOR_WORDS = {"first": 1, "second": 2, "third": 3, "перв": 1, "втор": 2, "трет": 3}
BLOCK_WORD_RE = re.compile(r"(?:\bblock|блок[а-яё]*|корпус[а-яё]*)\s*-?\s*([a-iабсдефгни])(?![\w])")
BLOCK_LETTER = str.maketrans({"а": "a", "б": "b", "с": "c", "д": "d", "е": "e", "ф": "f",
                              "г": "g", "н": "h", "и": "i"})
# The eight round lecture halls ("barrels") are also called A1..D2. The name is
# stored as a room alias in campus.db; this only finds it inside a sentence.
BARREL_RE = re.compile(r"(?<![a-z0-9])([a-d])\s?-?\s?([12])(?![0-9])")
BARREL_NAME_RE = re.compile(r"^[a-d][12]$")
# Each school has its own dean's office. A question that asks for "the dean's
# office" without saying whose gets the choice; naming the school, its block or
# its faculty ("деканат юридического", "dean's office in Block F") picks one.
DEANERY = "deanery"
DEANERY_WORDS = ["dean's office", "deans office", "dean office", "deanery", "dean", "деканат", "декан"]
CATEGORY_LABELS = {
    "cafeteria": "Canteen", "cafe": "Café", "shop": "Shop", "library": "Library",
    "health_center": "Health centre", "student_services": "Student services", "information": "Information",
    "it_support": "IT support", DEANERY: "Dean's office", "office": "Office", "administrative": "Administration",
    "sport": "Sport", "wardrobe": "Wardrobe", "restroom": "Restroom",
}
# The services page, browsed by category (US15): each group gathers the
# categories a student looks for together. Every category is in exactly one.
SERVICE_GROUPS = [
    ("food", "Food and shops", ("cafeteria", "cafe", "shop")),
    ("study", "Library and study", ("library",)),
    ("health", "Health", ("health_center",)),
    ("students", "Student services", ("student_services", "information", "it_support")),
    ("deans", "Dean's offices", (DEANERY,)),
    ("offices", "Offices", ("office", "administrative")),
    ("facilities", "Facilities", ("sport", "wardrobe", "restroom")),
]
GROUP_OF = {cat: (key, label, n) for n, (key, label, cats) in enumerate(SERVICE_GROUPS) for cat in cats}
# Kinds of room the campus offers many of — the computer and science labs, the
# study spaces — listed on the services page beside the services themselves.
# They have no opening hours: they are booked for classes.
ROOM_COLLECTIONS = [
    ("LAB", "Laboratory rooms", "laboratory", "study"),
    ("STUDY", "Study spaces", "study space", "study"),
    ("HALL", "Lecture halls", "lecture hall", "study"),
]
# Block I has no plan: its east half is copied from Block H, its west half
# placed from a sketch of the floors. Either way the position is a guess.
APPROXIMATE_SOURCES = {"approximated_from_H", "sketch"}
# US26: what an administrator may correct in the browser
ROOM_EDITABLE = ("name", "purpose", "type")

# A west-side room this close to the corridor stands against the corridor wall.
# A question that names where the asker starts as well as where they are going
# ("from G108 to F204", "I'm in D101, where is D105?", "из D101 в F204"): the
# answer is the destination, with the walk from the start (US13).
TRIP_RES = [
    re.compile(r"\b(?:nearest|closest)\s+(?P<b>.+?)\s+(?:from|to|near|for)\s+(?P<a>.+)$"),
    re.compile(r"ближайш\w*\s+(?P<b>.+?)\s+(?:от|к|около|возле|рядом с)\s+(?P<a>.+)$"),
    re.compile(r"\bbetween\s+(?P<a>.+?)\s+and\s+(?P<b>.+)$"),
    re.compile(r"\bfrom\s+(?P<a>.+?)\s+(?:to|till|until)\s+(?P<b>.+)$"),
    # the destination first: "how do I get to Red Hall from D217", "way to the library from G108"
    re.compile(r"(?:\bget\s+to|\bgo\s+to|\bwalk\s+to|\bway\s+to|\breach|\bfind|\bto)\s+(?P<b>.+?)\s+from\s+(?P<a>.+)$"),
    re.compile(r"^(?P<b>[^,]+?)\s+from\s+(?P<a>[^,]+)$"),
    re.compile(r"(?:^|\s)(?:в|во|до|к|ко|на)\s+(?P<b>.+?)\s+(?:из|от)\s+(?P<a>.+)$"),
    re.compile(r"^(?:route|directions|way)?\s*:?\s*(?P<a>[^,]+?)\s*(?:->|→|=>|—>|–>)\s*(?P<b>.+)$"),
    re.compile(r"\b(?:i'?m|i am|we'?re|we are)\s+(?:in|at|near|by|next to)\s+(?P<a>.+?)\s*[,.;]?\s*"
               r"(?:where(?:'s|\s+is)|how\s+(?:do|can|should)\s+i\s+get\s+to|how\s+to\s+get\s+to|"
               r"how\s+to\s+find|take\s+me\s+to|get\s+to)\s+(?P<b>.+)$"),
    re.compile(r"\bя\s+(?:в|во|у|около|возле|рядом с)\s+(?P<a>.+?)\s*[,.;]?\s*"
               r"(?:где|как\s+(?:пройти|дойти|попасть|добраться)(?:\s+(?:в|во|до|к|ко))?)\s+(?P<b>.+)$"),
    re.compile(r"(?:^|\s)(?:из|от)\s+(?P<a>.+?)\s+(?:в|во|до|к|ко|на)\s+(?P<b>.+)$"),
]
# A question that asks for the way, not only the place: it gets the walk from
# the main entrance, which is where a route starts unless told otherwise (US14).
ROUTE_WORDS_RE = re.compile(r"how\s+(?:do|can|should)\s+i\s+get|how\s+to\s+get|directions|\broute\b|"
                            r"\bway\s+to\b|take\s+me|как\s+(?:пройти|дойти|попасть|добраться)|маршрут|дорог")
# US25: a question that asks for a way with no stairs: "step-free route to F204",
# "F204 by lift", "without stairs", "в F204 без лестниц", "F204-ке баспалдақсыз"
STEP_FREE_RE = re.compile(
    r"\bstep[\s-]*free\b|\b(?:without|no|avoid(?:ing)?)\s+(?:any\s+)?(?:stairs|steps|staircases?)\b|"
    r"\bwheel\s?chair(?:\s+(?:route|access(?:ible)?))?\b|\baccessible\s+(?:route|way)\b|"
    r"\b(?:by|using|with|via)\s+(?:the\s+|a\s+)?(?:lift|elevator)\b|"
    r"без\s+(?:лестниц\w*|ступен\w*)|на\s+(?:инвалидн\w*\s+)?коляске|(?:на|через)\s+лифт\w*|"
    r"баспалда[қк]сыз|баспалда[қк]\s+жоқ|лифтпен|арбамен", re.I)
NOT_FOR_CLASSES = {"WC", "WC_STAFF", "WARDROBE", "INFO", "SHOP"}
# "where is my next class", "my lecture", "следующая пара", "где моя пара"
NEXT_CLASS_RE = re.compile(r"\b(?:next|upcoming|my)\s+(?:class|lesson|lecture|seminar|lab)\b|"
                           r"(?:следующ|ближайш|мо)[а-яё]*\s+(?:пар|урок|заняти|лекци|семинар)")
# "events", "what's on", "мероприятия": a question about the events page, not about a place
EVENTS_RE = re.compile(r"\bevents?\b|\bwhat(?:'s|s|\s+is)\s+(?:on|happening)\s*(?:today|tonight|this\s+week|"
                       r"on\s+campus|at\s+sdu)?\s*\??\s*$|мероприят|событи|афиш")
ENTRANCE_WORDS = ("entrance", "main entrance", "the main entrance", "front door", "main door", "the entrance",
                  "вход", "главный вход", "центральный вход", "кіреберіс", "басты кіреберіс",
                  # typed into a route's field in another case: "от главного входа", "кіреберістен"
                  "входа", "главного входа", "центрального входа", "главному входу", "входу",
                  "кіреберістен", "басты кіреберістен", "кіреберіске", "басты кіреберіске")
PLACE_FILLER_RE = re.compile(r"^(?:the|room|аудитори[яюи]|кабинет[а-я]*)\s+|[\s?!.,;:]+$")

WALL_ROOM_REACH = 30.0
# How far away a room on the west side can be and still be called its neighbour.
WEST_NEIGHBOUR_REACH = 250.0


def normalize(text: str) -> str:
    return re.sub(r"[\s\-_'’.()]", "", text.strip().lower())


ENTRANCE_KEYS = {normalize(w) for w in ENTRANCE_WORDS}

# Events: SDU Life Centre is a building of its own, apart from the main one the
# plans draw; and the words around a room's name that still mean that room
LIFE_CENTRE = "SDU Life Centre"
LIFE_CENTRE_RE = re.compile(r"\blife\s*(?:cent(?:re|er)|центр)|лайф\s*центр", re.I)
# the Cyrillic letters that are typed for a block's Latin one; not "в" or "и",
# which are words ("в блоке D", "D и F")
BLOCK_CYR_MAP = {"а": "A", "б": "B", "с": "C", "д": "D", "е": "E", "ф": "F", "г": "G", "н": "H"}
BLOCK_CYR = str.maketrans({**BLOCK_CYR_MAP, **{k.upper(): v for k, v in BLOCK_CYR_MAP.items()}})
# the Wi-Fi Zone of the main lobby, also called Shanyraq Zone
WIFI_RE = re.compile(r"\bwi-?\s?fi\b|вай-?\s?фай|\bshan[yi]raq\b|шаныра[кқ]|шаңыра[кқ]", re.I)
# the halls inside SDU Life Centre
LIFE_HALLS_RE = re.compile(r"\b(sport|blue)\s*hall\b|(?:спорт\s*зал)", re.I)
PLACE_FILLER = {"sdu", "university", "university's", "hall", "зал", "залы", "зале", "аудитория",
                "ауд", "room", "кабинет", "бочка", "barrel", "in", "в", "the", "campus", "кампус"}


def base_name(name: str) -> str:
    """A place's name without the floor note: "Red Canteen (3rd floor)" -> "Red Canteen"."""
    return re.sub(r"\s*\([^)]*\)\s*$", "", name or "")


def ordinal(n: int) -> str:
    return t(ORDINALS[n]) if n in ORDINALS else t("{n}th", n=n)


def is_named(room: dict) -> bool:
    """A place known by a name rather than a room number (Library, Red Hall)."""
    return bool(room.get("name")) and room["name"] != room["room_number"] \
        and not room["room_number"].startswith("MEDCENTER")


def display_code(room: dict) -> str:
    """A room's name or code in English, as the plans and the directory have it."""
    if room["room_number"].startswith("MEDCENTER"):
        return "the Medcenter"
    return room["name"] if is_named(room) else room["room_number"]


def shown_code(room: dict) -> str:
    """display_code in the language of the answer: "Кітапхана", "D103"."""
    return t(display_code(room))


# Places whose name says what they are rather than what they are called: in a
# sentence they take "the" ("leave the staff restroom", not "leave Staff restroom").
SPOKEN = {
    "Restroom": "the restroom", "Staff restroom": "the staff restroom", "Cafeteria": "the cafeteria",
    "Wardrobe": "the wardrobe", "Information desk": "the information desk",
    "Table tennis": "the table tennis room", "Administration": "the Administration",
    "Library": "the Library", "Advising Desk": "the Advising Desk", "Study Space": "the Study Space",
}


def distinct_name(room: dict) -> str:
    """A room's name, told apart from the others that share it: "Study Space 2",
    "Restroom, Block D". Any other room keeps its own name. In English: what the
    directory and the pickers know it by."""
    return room.get("distinct") or display_code(room)


def shown_name(room: dict) -> str:
    """distinct_name in the language of the answer."""
    twin = room.get("distinct")
    if not twin:
        return shown_code(room)
    number = re.fullmatch(r"(.+) (\d+)", twin)
    if number:
        return f"{t(number.group(1))} {number.group(2)}"
    return t("{name}, Block {block}", name=t(room["name"]), block=room["building_id"])


def spoken(room: dict, start: bool = False) -> str:
    """A room's name as it is said in a sentence: "the restroom", "Red Hall", "D103",
    "Study Space 2"."""
    name = display_code(room)
    twin = room.get("distinct")
    if twin and ", Block " not in twin:
        name = shown_name(room)
    elif twin:
        name = t(SPOKEN.get(name, name)) if current_lang() == "en" else shown_name(room)
    else:
        name = t(SPOKEN.get(name, name))
    return name[0].upper() + name[1:] if start else name


def ask_text(room: dict) -> str:
    """What to type to get exactly this room back: "Study Space 2", "Red Hall", "D103"."""
    if room["room_number"].startswith("MEDCENTER"):
        return "Medcenter"
    if is_named(room):
        if room["name"] != base_name(room["name"]):
            return room["name"]          # "Red Canteen (3rd floor)" already says which one
        return " ".join(w.capitalize() for w in room["room_number"].split("-"))
    return room["room_number"]


def barrel_name(room: dict) -> str | None:
    """The A1..D2 name of a round lecture hall, from its aliases in the database."""
    for alias in room.get("aliases", ()):
        if BARREL_NAME_RE.match(alias):
            return alias.upper()
    return None


def campus_now(now: datetime | None = None) -> datetime:
    """Opening hours and timetables are campus time: a moment given in any other
    zone (a UTC server clock) is turned into Almaty time first; a naive one already is."""
    return now.astimezone(CAMPUS_TZ) if now and now.tzinfo else (now or datetime.now(CAMPUS_TZ))


def next_class(classes: list[dict], now: datetime) -> tuple[dict | None, dict, int]:
    """(the class on now, the next one to start, the days until it). Times are
    'HH:MM', so they compare as strings. A class that has already begun today
    comes round again in seven days, whichever week it is."""
    today, hhmm = now.weekday(), now.strftime("%H:%M")
    on_now = next((c for c in classes if c["day"] == today and c["start"] <= hhmm < c["end"]), None)

    def days_until(c: dict) -> int:
        return (c["day"] - today) % 7 or (0 if c["start"] > hhmm else 7)

    upcoming = min(classes, key=lambda c: (days_until(c), c["start"]))
    return on_now, upcoming, days_until(upcoming)


def day_name(day: int) -> str:
    return t(DAY_NAMES[day])


def class_day(entry: dict, days: int) -> str:
    """The day of a class, the way you'd say it from today."""
    if days == 7:
        return t("next {day}", day=day_name(entry["day"]))
    if days in (0, 1):
        return t("today") if days == 0 else t("tomorrow")
    return t("on {day}", day=day_name(entry["day"]))


def where_line(room: dict) -> str:
    """"Floor 2 · Block D"."""
    return t("Floor {floor} · Block {block}", floor=room["floor_number"], block=room["building_id"])


def capitalise(text: str) -> str:
    return text[0].upper() + text[1:]


def event_day(day: date) -> str:
    """A date the way a notice board has it: "Thu 12 Nov"."""
    return t("{weekday} {day} {month}", weekday=t(DAY_NAMES[day.weekday()][:3]), day=day.day,
             month=t(MONTH_NAMES[day.month - 1]))


def event_times(starts_at: str, ends_at: str) -> str:
    """The hours of an event, "14:00–16:00"; one that runs past its day says when it ends."""
    if starts_at[:10] == ends_at[:10]:
        return f"{starts_at[11:]}–{ends_at[11:]}"
    return f"{starts_at[11:]} – {event_day(date.fromisoformat(ends_at[:10]))}, {ends_at[11:]}"


class CampusIndex:
    def __init__(self) -> None:
        self.buildings: dict[str, str] = {}
        self.sheets: dict[str, dict] = {}
        self.floors: dict[str, dict] = {}
        self.rooms: list[dict] = []
        self.by_code: dict[str, dict] = {}
        self.alias_phrases: list[tuple[str, str]] = []   # (words, alias) of aliases of two words or more
        self.landmarks: dict[str, list[dict]] = {}
        self.services: dict[str, dict] = {}
        self.building_aliases: list[tuple[str, str]] = []   # (alias, building_id), longest first
        self.named: dict[str, list[dict]] = {}   # normalised name -> rooms that carry it
        self.db_path: Path | None = None
        self.edits: dict[tuple[str, str], dict] = {}   # US26: (kind, id) -> the corrected fields
        self.event_titles: dict[str, list[dict]] = {}   # normalised title -> its events, earliest first
        self.map = None          # CampusMap, attached after load (see app/main.py)
        self.router = None       # Router, attached after the map (see app/main.py)

    def attach_map(self, campus_map) -> None:
        """Let answers carry positions on the redrawn vector plan as well."""
        self.map = campus_map

    def attach_router(self, router) -> None:
        """Let answers carry walking routes (US13, US14)."""
        self.router = router

    # ------------------------------------------------------------------ load
    @classmethod
    def load(cls, db_path: str | Path, edits: list[dict] | None = None) -> "CampusIndex":
        """The campus of campus.db, with the corrections administrators made laid
        over it (US26: `edits`, kept in the accounts database)."""
        idx = cls()
        idx.db_path = Path(db_path)
        idx.edits = {(e["kind"], e["target_id"]): e["fields"] for e in (edits or [])}
        conn = sqlite3.connect(f"file:{Path(db_path)}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            idx._load(conn)
        finally:
            conn.close()
        return idx

    def _load(self, conn: sqlite3.Connection) -> None:
        self.buildings = {r["building_id"]: r["name"] for r in conn.execute("SELECT * FROM buildings")}

        for r in conn.execute("""SELECT p.*, g.west_max_x, g.wing_min_x
                                 FROM plan_sheets p LEFT JOIN sheet_geometry g USING (sheet_id)"""):
            self.sheets[r["sheet_id"]] = dict(r)

        for r in conn.execute("SELECT * FROM floors"):
            self.floors[r["floor_id"]] = dict(r)

        for r in conn.execute("""SELECT r.*, f.building_id, f.floor_number, f.sheet_id
                                 FROM rooms r JOIN floors f USING (floor_id)"""):
            room = dict(r)
            room["aliases"] = []
            room["original"] = {f: room[f] for f in ROOM_EDITABLE}
            room.update(self.edits.get(("room", room["room_id"]), {}))
            room["geo_sheet_id"] = self._geometry_sheet(room)
            room["zone"] = self._zone(room)
            self.rooms.append(room)
            self.by_code[normalize(room["room_number"])] = room

        for room in sorted(self.rooms, key=self._walk_order):
            if is_named(room):
                self.named.setdefault(normalize(base_name(room["name"])), []).append(room)
        # rooms that share a name are told apart wherever they are named: the four
        # study spaces by their number (from the lobby end), the restrooms by block
        for twins in self.named.values():
            if len(twins) < 2:
                continue
            for room in twins:
                if room["name"] != base_name(room["name"]):
                    continue                    # "Red Canteen (3rd floor)" already says which
                number = re.search(r"-(\d+)$", room["room_number"])
                room["distinct"] = (f"{room['name']} {number.group(1)}" if number
                                    else f"{room['name']}, Block {room['building_id']}")

        by_id = {room["room_id"]: room for room in self.rooms}
        for r in conn.execute("SELECT ra.alias, ra.room_id FROM room_aliases ra"):
            room = by_id.get(r["room_id"])
            if room:
                room["aliases"].append(normalize(r["alias"]))
                self.by_code.setdefault(normalize(r["alias"]), room)
                words = re.findall(r"[^\W_]+", r["alias"].casefold())
                if len(words) > 1:
                    self.alias_phrases.append((" ".join(words), r["alias"]))
        # a corrected name is found by itself, like the alias it replaces (US26)
        for room in self.rooms:
            if room["name"] != room["original"]["name"] and room["name"]:
                key = normalize(room["name"])
                room["aliases"].append(key)
                self.by_code.setdefault(key, room)
                words = re.findall(r"[^\W_]+", room["name"].casefold())
                if len(words) > 1:
                    self.alias_phrases.append((" ".join(words), room["name"]))
        # the longest first: "mini red hall" is found before a room called "Red Hall"
        self.alias_phrases.sort(key=lambda p: -len(p[0]))

        aliases = [(normalize(r["alias"]), r["building_id"])
                   for r in conn.execute("SELECT building_id, alias FROM building_aliases")]
        self.building_aliases = sorted(aliases, key=lambda a: -len(a[0]))

        for r in conn.execute("SELECT * FROM landmarks"):
            self.landmarks.setdefault(r["floor_id"], []).append(dict(r))

        for r in conn.execute("SELECT * FROM services"):
            self.services[r["service_id"]] = {**dict(r), "hours": {}, "aliases": [], "more_rooms": []}
        # a day can hold several intervals: a lunch break is the gap between two
        for r in conn.execute("SELECT * FROM service_hours ORDER BY open_time"):
            self.services[r["service_id"]]["hours"].setdefault(r["day_of_week"], []).append(
                (r["open_time"], r["close_time"]))
        has_rooms = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'service_rooms'").fetchone()
        for r in (conn.execute("SELECT * FROM service_rooms") if has_rooms else []):
            self.services[r["service_id"]]["more_rooms"].append(r["room_id"])
        for r in conn.execute("SELECT * FROM service_aliases"):
            self.services[r["service_id"]]["aliases"].append(normalize(r["alias"]))
        for svc in self.services.values():
            svc["original"] = {"name": svc["name"], "notes": svc["notes"], "room_id": svc["room_id"],
                               "hours": {d: list(v) for d, v in svc["hours"].items()}}
            fields = self.edits.get(("service", svc["service_id"]))
            if not fields:
                continue
            for key in ("name", "notes", "room_id"):
                if key in fields:
                    svc[key] = fields[key]
            if "hours" in fields:
                # stored as JSON: day numbers are strings there, intervals lists
                svc["hours"] = {int(d): [tuple(iv) for iv in ivs] for d, ivs in fields["hours"].items() if ivs}
                svc["hours_confirmed"] = 1
            if svc["name"] != svc["original"]["name"]:
                svc["aliases"].append(normalize(svc["name"]))

        # kept for one thing: a press on an event's title finds the event again.
        # The events page itself asks the database every time (see events()).
        for r in conn.execute("SELECT * FROM events ORDER BY starts_at"):
            self.event_titles.setdefault(normalize(r["title"]), []).append(dict(r))

    @staticmethod
    def _walk_order(room: dict) -> tuple:
        """Floor, then block along the corridor, then position on the sheet."""
        return (room["floor_number"], BLOCK_ORDER.find(room["building_id"]), room["y"])

    def _geometry_sheet(self, room: dict) -> str | None:
        # Block I has no digitised plan of its own; it mirrors Block H.
        if room["building_id"] == "I":
            h_floor = self.floors.get(f"H-{room['floor_number']}")
            return h_floor["sheet_id"] if h_floor else None
        return room["sheet_id"]

    def _zone(self, room: dict) -> str:
        if room["building_id"] in NORTH_BLOCKS:
            return "north"
        geo = self.sheets.get(room["geo_sheet_id"] or "")
        if not geo or geo.get("wing_min_x") is None:
            return "unknown"
        if room["x"] >= geo["wing_min_x"]:
            return "wing"
        if room["x"] <= geo["west_max_x"]:
            return "west"
        return "corridor"

    # ---------------------------------------------------------------- public
    def stats(self) -> dict:
        return {
            "rooms": len(self.rooms),
            "blocks": len(self.buildings),
            "floors": len({f["floor_number"] for f in self.floors.values()}),
            "measured_rooms": sum(1 for r in self.rooms if r["source"] not in APPROXIMATE_SOURCES),
        }

    def sheet_list(self) -> list[dict]:
        out = []
        for sid, s in self.sheets.items():
            if not s.get("image_path"):
                continue
            rooms = [{"room_number": r["room_number"], "x": r["x"], "y": r["y"], "building_id": r["building_id"]}
                     for r in self.rooms if r["sheet_id"] == sid]
            out.append({
                "sheet_id": sid, "floor_number": s["floor_number"], "section": s["section"],
                "image": f"/static/{s['image_path']}", "width": s["width_px"], "height": s["height_px"],
                "blocks": sorted({r["building_id"] for r in rooms}), "rooms": rooms,
            })
        return sorted(out, key=lambda s: (s["floor_number"], s["section"] != "front"))

    def directory_room(self, text: str | None) -> dict | None:
        """The room someone picked for a class: by its code, its hall name or an
        alias, in Latin or Cyrillic letters. None when the directory has no such room."""
        key = normalize(text or "")
        found = self.by_code.get(key) or self.by_code.get(key.translate(CYR_TO_LAT))
        if found:
            return found
        # "Hall A1", as the form's hint writes it, is hall A1
        hall = re.sub(r"^(?:hall|зал)", "", key)
        return (self.by_code.get(hall) or self.by_code.get(hall.translate(CYR_TO_LAT))) if hall != key else None

    def event_place(self, place: str | None) -> dict:
        """Where an event's place, as an organiser wrote it on SDU Life, is on the
        plans. `room`: a room it names ("Бочка С1" is hall C1, "F202, SDU") — a
        name with a word in front that the directory doesn't know is another
        place ("Mini Red Hall" is not Red Hall). Otherwise `blocks`, the blocks
        it names ("G block аллея", "G-H block", "от блока D до блока F"), and
        `block`, the one shown: the middle of a run of three or more. `building`
        for SDU Life Centre, a building of its own off these plans."""
        text = place or ""
        hall = LIFE_HALLS_RE.search(text)
        if hall:
            return {"building": LIFE_CENTRE, "hall": f"{(hall.group(1) or 'sport').capitalize()} Hall"}
        if LIFE_CENTRE_RE.search(text):
            return {"building": LIFE_CENTRE}
        # a Cyrillic letter typed for a Latin one: a hall's ("С1"), a block's ("блок Е")
        text = re.sub(r"(?<![^\W\d_])[абсдефгнАБСДЕФГН](?=\d)",
                      lambda m: m.group().translate(BLOCK_CYR), text)
        words = re.findall(r"[^\W_]+", text)
        for size in (3, 2, 1):
            for at in range(len(words) - size + 1):
                room = self.directory_room(" ".join(words[at:at + size]))
                if not room:
                    continue
                rest = [w for i, w in enumerate(words) if not at <= i < at + size]
                if any(ch.isdigit() for ch in room["room_number"] + "".join(words[at:at + size])) \
                        or all(normalize(w) in PLACE_FILLER for w in rest):
                    return {"room": room}
        blocks: list[str] = []
        letters = "".join(sorted(self.buildings))
        cyr = "".join(k for k, v in BLOCK_CYR_MAP.items() if v in letters)
        letters_any = letters + cyr
        for a, b in re.findall(rf"(?<![^\W\d_])([{letters_any}])\s*[-–—]\s*([{letters_any}])(?![^\W\d_])(?=\s*(?:block|блок|корпус))",
                               text, re.I):
            a, b = sorted((a.translate(BLOCK_CYR).upper(), b.translate(BLOCK_CYR).upper()))
            blocks += [ch for ch in letters if a <= ch <= b]
        for a, b in re.findall(rf"(?:(?<![^\W\d_])([{letters_any}])\s*(?:block|блок)|(?:block|блок\w*|корпус\w*)\s+([{letters_any}]))(?![^\W\d_])",
                               text, re.I):
            blocks.append((a or b).translate(BLOCK_CYR).upper())
        if re.search(r"\b(?:от|from)\s+блок\w*\s+\w\s+(?:до|to)\b", text, re.I) or \
                re.search(r"\bfrom\s+block\s+\w\s+to\b", text, re.I):
            ends = sorted({ch for ch in blocks})
            blocks += [ch for ch in letters if ends[0] <= ch <= ends[-1]]
        blocks = sorted(set(blocks))
        # the Wi-Fi Zone is shown exactly (in the main lobby); "Wi-Fi zone - F block"
        # runs from it to Block F, which is said too
        if WIFI_RE.search(text):
            return {"spot": "WIFI-ZONE", **({"to_blocks": blocks} if blocks else {})}
        if not blocks:
            return {}
        return {"blocks": blocks, "block": blocks[len(blocks) // 2] if len(blocks) > 2 else blocks[0]}

    def _blocks_area(self, blocks: list[str], map_: dict | None) -> dict | None:
        """The plan for an event that names blocks, not a room: every room of those
        blocks on that floor lit as one area, the flag over the middle of them and
        saying the blocks. `code` stays the block's way in, for the route there."""
        if not map_ or not self.map:
            return map_
        drawn = [b for b in self.map.floors.get(map_["floor"], {}).get("blocks", []) if b["id"] in blocks]
        if not drawn:
            return map_
        middle = next((b for b in drawn if b["id"] == blocks[len(blocks) // 2]), drawn[0]) \
            if len(blocks) > 2 else drawn[0]
        rooms = [r["room_number"] for r in self.rooms
                 if r["building_id"] in blocks and r["floor_number"] == map_["floor"]
                 and self.map.room_point(r["room_number"])]
        y = (min(b["y0"] for b in drawn) + max(b["y1"] for b in drawn)) / 2 if len(blocks) == 2 \
            else (middle["y0"] + middle["y1"]) / 2
        return {**map_, "area": True, "label": self.blocks_label(blocks),
                "x": middle["focus_x"], "y": y, "radius": None, "landmark": None,
                "highlights": [{"room_number": code, "role": "area"} for code in rooms]}

    @staticmethod
    def blocks_label(blocks: list[str]) -> str:
        """"Block G", "Blocks G and H", "Blocks D–F"."""
        if len(blocks) == 1:
            return t("Block {block}", block=blocks[0])
        if len(blocks) == 2:
            return t("Blocks {a} and {b}", a=blocks[0], b=blocks[1])
        return t("Blocks {a}–{b}", a=blocks[0], b=blocks[-1])

    def resolve_room(self, text: str | None) -> dict | None:
        """A room as an OCR read it off the portal's timetable, put right: "I 301"
        that came out as "11301" or "S110" (the house icon's crumbs and an I read
        as a 1), "1 F202". The digits at the end are trusted; the character before
        them is the block letter, or a look-alike of one. None when nothing in the
        directory fits, as for "VR 93", which is not a campus room."""
        room = self.directory_room(text)
        if room:
            return room
        compact = re.sub(r"\s+", "", (text or "")).upper()
        if re.fullmatch(r"\d{3}", compact):
            # the block letter lost altogether ("221"): a number only one block has is that room
            found = [r for r in (self.directory_room(b + compact) for b in "BCDEFGHI") if r]
            return found[0] if len(found) == 1 else None
        match = re.search(r"(.)(\d{3})$", compact)
        if not match:
            return None
        letter, digits = match.groups()
        for guess in (letter, *OCR_LOOKALIKES.get(letter, "")):
            room = self.directory_room(guess + digits)
            if room:
                return room
        return None

    def read_room(self, text: str, longest: int) -> dict:
        """A room read off a screenshot, as the import preview shows it: the
        directory's room when one fits, or the text as written (cut to `longest`)."""
        room = self.resolve_room(text)
        written = re.sub(r"\s+", " ", text or "").strip()[:longest]
        return {"on_campus": room is not None,
                "room_value": self._picker_value(room) if room else written,
                "room_label": self._class_room(room) if room else written,
                "where": where_line(room) if room else t("Not in the room directory")}

    def favourite_payload(self, code: str) -> dict | None:
        """A starred room (US23) as the assistant page lists it: its name, where it
        is, and what to ask to open it again. None when it has left the directory."""
        room = self.by_code.get(normalize(code or ""))
        if not room:
            return None
        return {"code": room["room_number"], "label": shown_name(room), "ask": ask_text(room),
                "where": where_line(room)}

    def _picker_value(self, room: dict) -> str:
        """What to type for a room: its name, or its number where the name alone
        doesn't lead back to it ("I110/I111")."""
        name = distinct_name(room)
        return name if self.directory_room(name) is room else room["room_number"]

    def room_list(self) -> list[dict]:
        """The directory for a room picker: what to type, and what it is. Places
        nobody holds a class in stay out of the list."""
        return [{"value": self._picker_value(r),
                 "label": t("{what} · Floor {floor}, Block {block}",
                            what=self._class_room(r, shown=True) if barrel_name(r) else t(r.get("purpose") or "Room"),
                            floor=r["floor_number"], block=r["building_id"])}
                for r in sorted(self.rooms, key=self._walk_order) if r["type"] not in NOT_FOR_CLASSES]

    @staticmethod
    def _class_room(room: dict, shown: bool = False) -> str:
        """A class's room as a timetable says it: a round hall by the name people use.
        `shown`: in the language of the answer, not as the directory knows it."""
        hall = barrel_name(room)
        if hall:
            return t("Hall {hall} ({code})", hall=hall, code=room["room_number"]) if shown \
                else f"Hall {hall} ({room['room_number']})"
        return shown_name(room) if shown else distinct_name(room)

    def class_payload(self, entry: dict) -> dict:
        """A class of a timetable as the pages show it. A room that has left the
        directory since the class was saved says so instead of breaking the week."""
        room = self.directory_room(entry["room"])
        return {**entry, "day_name": day_name(entry["day"]),
                "room_label": self._class_room(room, shown=True) if room else entry["room"],
                "room_value": self._picker_value(room) if room else entry["room"],
                "where": where_line(room) if room else t("No longer in the room directory"),
                "on_campus": room is not None}

    def service_list(self, now: datetime | None = None) -> list[dict]:
        """The services page: every service with where it is and whether it is
        open, in category order, then the kinds of room there are many of."""
        out = [self._service_payload(s, now) for s in self.services.values()]
        for rtype, label, ask, group in ROOM_COLLECTIONS:
            rooms = sorted((r for r in self.rooms if r["type"] == rtype), key=self._walk_order)
            if not rooms:
                continue
            key, group_label, order = next((k, l, n) for n, (k, l, _) in enumerate(SERVICE_GROUPS) if k == group)
            out.append({
                "kind": "rooms", "service_id": f"ROOMS_{rtype}", "name": t(label), "short_name": None,
                "category": rtype.lower(), "category_label": t(label),
                "group": key, "group_label": t(group_label), "group_order": order,
                "open_now": None, "status": tn(len(rooms), "{n} room, booked for classes",
                                               "{n} rooms, booked for classes"), "hours": [],
                "notes": None, "ask": ask,
                "location": self._spread(rooms),
            })
        # services first within a group, the kinds of room after them
        out.sort(key=lambda s: (s["group_order"], s["kind"] == "rooms", s["category_label"] or "", s["name"]))
        return out

    def _spread(self, rooms: list[dict]) -> dict:
        """Where a set of rooms is, in one line: the blocks and floors they cover."""
        blocks = sorted({r["building_id"] for r in rooms}, key=BLOCK_ORDER.find)
        floors = sorted({r["floor_number"] for r in rooms})
        blk = (t("Block {block}", block=blocks[0]) if len(blocks) == 1 else
               t("Blocks {a}–{b}", a=blocks[0], b=blocks[-1]) if len(blocks) > 2 and
               "".join(blocks) in BLOCK_ORDER else t("Blocks {list}", list=human_list(blocks)))
        flr = (t("Floor {n}", n=floors[0]) if len(floors) == 1 else
               t("Floors {a}–{b}", a=floors[0], b=floors[-1]) if floors == list(range(floors[0], floors[-1] + 1))
               else t("Floors {list}", list=human_list([str(f) for f in floors])))
        return {"count": len(rooms), "blocks": blocks, "floors": floors, "text": f"{blk} · {flr}"}

    def _service_location(self, svc: dict) -> dict | None:
        """Room, block and floor of a service; for one with a room in many blocks
        (the restrooms), the blocks and floors it covers."""
        room = next((r for r in self.rooms if r["room_id"] == svc.get("room_id")), None)
        if room:
            return {"room": shown_code(room), "code": room["room_number"],
                    "building_id": room["building_id"], "floor_number": room["floor_number"],
                    "text": t("Block {block} · Floor {floor}", block=room["building_id"], floor=room["floor_number"])
                            + (f" · {room['room_number']}" if not is_named(room)
                               and not room["room_number"].startswith("MEDCENTER") else "")}
        rooms = self.named.get(normalize(svc["name"]), [])
        return self._spread(rooms) if rooms else None

    def search(self, query: str, now: datetime | None = None, context: str | None = None,
               timetable: Callable[[], list[dict] | None] | None = None,
               events: Callable[[], list[dict]] | None = None, lang: str | None = None) -> dict:
        """Answer a question. `context` is the room number a previous answer
        asked the user to pick a block for, so "204" then "Engineering" works.
        `timetable` fetches the asker's classes, None for a visitor; only a
        question about the next class calls it. US22: the answer is written in
        the question's own language (`lang` when it has none, else the
        interface's), and a Kazakh or Russian question is first put into the
        words the parser knows (app/questions/)."""
        from .i18n import answer_lang, detect, use
        from .questions import rewrite
        written = detect(query)     # the patterns to read it with
        asked = answer_lang(query, lang or current_lang())
        token = ASKED.set(query.strip(" ?.!") if asked != "en" else None)
        # US25: "without stairs" is how to go, not where: it is taken out of the question
        step_free = bool(STEP_FREE_RE.search(query))
        place_words = " ".join(STEP_FREE_RE.sub(" ", query).split()) if step_free else query
        try:
            with use(asked):
                result = self._answer(rewrite(place_words or query, written or asked), now, context,
                                      timetable, events, step_free)
        finally:
            ASKED.reset(token)
        result["query"] = query
        result["lang"] = asked
        return result

    def _answer(self, query: str, now: datetime | None, context: str | None,
                timetable: Callable[[], list[dict] | None] | None,
                events: Callable[[], list[dict]] | None, step_free: bool = False) -> dict:
        t0 = time.perf_counter()
        if NEXT_CLASS_RE.search(query.lower()):
            result = self._next_class_answer(timetable() if timetable else None, now)
        else:
            result = (self._event_answer(query, now, events) or self._trip(query, now, step_free)
                      or self._site_answer(query) or self._search(query, now, context))
        if (self.router and step_free and "directions" not in result and self._place_of(result)
                and not (result.get("map") or {}).get("site")):
            # asked for a way without stairs: the way is the answer, from the entrance
            start = result.get("start")
            result["directions"] = self.step_free_route(
                self.router.place("room", start) if start else self.entrance(), self._place_of(result))
        if (self.router and "directions" not in result and ROUTE_WORDS_RE.search(query.lower())
                and (result.get("map") or {}).get("site")):
            from .site import building
            result["directions"] = self.place_route(building(result["map"]["code"]),
                                                    self.router.place("room", result["start"])
                                                    if result.get("start") else self.entrance())
        if (self.router and "directions" not in result and ROUTE_WORDS_RE.search(query.lower())
                and self._place_of(result)):
            start = result.get("start")
            result["directions"] = self.router.route(self.router.place("room", start) if start else self.entrance(),
                                                     self._place_of(result))
        result.setdefault("context", None)
        result["query"] = query
        result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 3)
        return result

    # ---------------------------------------------------------------- events
    def events(self, q: str | None = None, start: date | None = None, end: date | None = None,
               now: datetime | None = None, added: list[dict] | None = None,
               added_total: int = 0) -> dict:
        """US19, US20: the upcoming campus events, soonest first. Each call asks the
        events table: every word of `q` must be in the title or the description, and
        `start`..`end` are campus dates, both included, that an event only has to
        overlap. An event is upcoming until it ends. Times are 'YYYY-MM-DD HH:MM'
        in campus time, so they compare as text. `added` are the events an
        administrator added that the same query found in the accounts database
        (UserStore.campus_events), and `added_total` how many of them are upcoming."""
        now = campus_now(now)
        stamp = now.strftime("%Y-%m-%d %H:%M")
        where, args = ["ends_at > ?"], [stamp]
        for word in (q or "").casefold().split():
            where.append("(instr(fold(title), ?) > 0 OR instr(fold(description), ?) > 0)")
            args += [word, word]
        if start:
            where.append("ends_at > ?")
            args.append(f"{start:%Y-%m-%d} 00:00")
        if end:
            where.append("starts_at < ?")
            args.append(f"{end + timedelta(days=1):%Y-%m-%d} 00:00")

        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        # SQLite's LIKE folds only ASCII, so Cyrillic would be case-sensitive
        conn.create_function("fold", 1, str.casefold, deterministic=True)
        try:
            rows = conn.execute(f"SELECT * FROM events WHERE {' AND '.join(where)} ORDER BY starts_at, title",
                                args).fetchall()
            total = conn.execute("SELECT count(*) FROM events WHERE ends_at > ?", (stamp,)).fetchone()[0]
        finally:
            conn.close()

        rows = [dict(r) for r in rows] + [self.added_event(e) for e in (added or [])]
        rows.sort(key=lambda r: (r["starts_at"], r["title"]))
        total += added_total

        by_id = {r["room_id"]: r for r in self.rooms}
        today = now.date()
        monday = today - timedelta(days=today.weekday())
        month_end = (today.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        return {
            "events": [self._event_payload(r, by_id.get(r["room_id"]), stamp, self.event_place(r["place"]))
                       for r in rows],
            "count": len(rows), "total": total,
            "ranges": {name: {"from": a.isoformat(), "to": b.isoformat()} for name, (a, b) in {
                "today": (today, today),
                "week": (monday, monday + timedelta(days=6)),
                "month": (today, month_end),
            }.items()},
        }

    def event_payload(self, row: dict, stamp: str) -> dict:
        """An event as the events page shows it."""
        room = self.directory_room(row.get("room_value") or row.get("room_number") or "") \
            if (row.get("room_number") or row.get("room_value")) else None
        return self._event_payload(row, room, stamp, self.event_place(row["place"]))

    def class_room(self, room: dict) -> str:
        return self._class_room(room)

    def added_event(self, row: dict) -> dict:
        """An event of the accounts database (added by an administrator, or copied
        from SDU Life), shaped like a row of the events table: its room by the
        directory's id, its id marked so it isn't taken for one shipped in
        campus.db. A copied one is changed at its source, not here."""
        room = self.directory_room(row.get("room_number")) if row.get("room_number") \
            else self.event_place(row.get("place")).get("room")
        return {**row, "event_id": f"a{row['event_id']}", "room_id": room["room_id"] if room else None,
                "editable": not row.get("source")}

    def _event_payload(self, row: dict, room: dict | None, stamp: str, spot: dict | None = None) -> dict:
        return {"event_id": row["event_id"], "title": row["title"], "description": row["description"],
                "link": row.get("link"), "editable": bool(row.get("editable")),
                "source": row.get("source"), "organizer": row.get("organizer"),
                "corrected": bool(row.get("corrected")),
                # the poster through this site (GET /api/events/{id}/poster), for an administrator
                "poster": f"/api/events/{row['event_id']}/poster" if row.get("image") else None,
                "room_value": row.get("room_number") or (room["room_number"] if room else None),
                "starts_input": row["starts_at"].replace(" ", "T"), "ends_input": row["ends_at"].replace(" ", "T"),
                "place": t(row["place"]) if row["place"] == "Place not announced" else row["place"],
                "room": room["room_number"] if room else None,
                "date": event_day(date.fromisoformat(row["starts_at"][:10])),
                "time": event_times(row["starts_at"], row["ends_at"]),
                "starts_at": row["starts_at"], "ends_at": row["ends_at"],
                "on_now": row["starts_at"] <= stamp < row["ends_at"],
                "where": self._event_where(room, spot or {}),
                "ask": row["title"]}

    def _event_where(self, room: dict | None, spot: dict) -> str | None:
        """Where on campus an event is, beside the place as SDU Life gives it."""
        if room:
            return where_line(room)
        if spot.get("blocks"):
            return self.blocks_label(spot["blocks"])
        if spot.get("spot"):
            return (t("Wi-Fi Zone to {blocks}", blocks=self.blocks_label(spot["to_blocks"]))
                    if spot.get("to_blocks") else t("Wi-Fi Zone"))
        if spot.get("hall"):
            return t(spot["building"])
        if spot.get("building"):
            return t("a separate building")
        return None

    def _event_answer(self, query: str, now: datetime | None,
                      added: Callable[[], list[dict]] | None = None) -> dict | None:
        """The question is an event's title (a press on the events page): its room on
        the plan, or a card that says the place is not on the plans. None otherwise.
        `added` fetches the events an administrator added; it is only called when
        the question could be a title at all (no shipped event has it)."""
        stamp = campus_now(now).strftime("%Y-%m-%d %H:%M")
        key = normalize(query)
        event = next((e for e in self.event_titles.get(key, []) if e["ends_at"] > stamp), None)
        if not event and added and len(query) >= 3:
            event = next((self.added_event(e) for e in added()
                          if e["ends_at"] > stamp and normalize(e["title"]) == key), None)
        if not event:
            return None
        day = event_day(date.fromisoformat(event["starts_at"][:10]))
        when = f"{day}, {event_times(event['starts_at'], event['ends_at'])}"
        occasion = {"label": t("Event"), "title": event["title"], "when": when, "aside": event["description"]}
        room = next((r for r in self.rooms if r["room_id"] == event["room_id"]), None)
        spot = self.event_place(event["place"]) if not room else {}
        title = event["title"]
        if spot.get("blocks"):
            answer = self._block_answer(spot["block"])
            answer["summary"] = t("{title} is on {when}, at {place}. SDU Life names no room, so the plan "
                                  "shows {blocks}.", title=title, when=when, place=event["place"],
                                  blocks=self.blocks_label(spot["blocks"]))
            answer["occasion"] = occasion
            answer["map"] = self._blocks_area(spot["blocks"], answer["map"])
            return answer
        if spot.get("spot"):
            answer = self._site_answer(spot["spot"])
            summary = (t("{title} is on {when}, from the Wi-Fi Zone to {blocks}.", title=title, when=when,
                         blocks=self.blocks_label(spot["to_blocks"])) if spot.get("to_blocks")
                       else t("{title} is on {when}.", title=title, when=when))
            answer.update({"kind": "event", "title": event["title"], "occasion": occasion,
                           "place": event["place"], "summary": f"{summary} {answer['summary']}"})
            return answer
        if not room:
            if spot.get("building"):
                answer = self._site_answer(spot["building"])
                answer.update({"kind": "event", "title": event["title"], "occasion": occasion,
                               "place": event["place"],
                               "summary": (t("{title} is on {when}, in {hall}, in {building}.", title=title,
                                             when=when, hall=t(spot["hall"]), building=t(spot["building"]))
                                           if spot.get("hall") else
                                           t("{title} is on {when}, at {building}.", title=title, when=when,
                                             building=t(spot["building"]))) + " " + answer["summary"]})
                return answer
            elif event["place"] == "Place not announced":
                summary = t("{title} is on {when}. SDU Life doesn't say where yet.", title=title, when=when)
            else:
                summary = t("{title} is on {when}, at {place}. That isn't on the plans, so there's no room "
                            "to show and no route to it.", title=title, when=when, place=event["place"])
            return {"kind": "event", "title": event["title"], "summary": summary,
                    "occasion": occasion, "place": event["place"], "suggestions": []}
        answer = self._room_answer(room)
        answer["summary"] = t("{title} is on {when}, in {room}.", title=title, when=when, room=answer["title"])
        answer["occasion"] = occasion
        return answer

    def _site_answer(self, query: str) -> dict | None:
        """A building of the grounds ("SDU Life", "общежитие"), a hall in one ("Blue
        Hall"), or a place of the main building the plans draw without listing it
        as a room ("Wi-Fi zone"): shown on the map, and reached like a room."""
        from .site import find_place
        found = find_place(query)
        if not found:
            return None
        b, hall = found
        about = t(b["about"]) if not hall else t("{hall} is in {building}.", hall=t(hall),
                                                 building=t(b["label"])) + " " + t(b["about"])
        return {"kind": "site", "title": t(hall or b["label"]), "summary": about, "map": self._place_map(b),
                "building": {"code": b["code"], "label": t(b["label"]), "sub": t(b["sub"]) if b["sub"] else "",
                             "hall": t(hall) if hall else hall},
                "suggestions": []}

    def _place_map(self, b: dict) -> dict:
        from .site import outline_map
        if "outline" in b:
            drawn = outline_map(b["code"])
            return {**drawn, "room_number": t(drawn["room_number"]), "label": t(drawn["label"])}
        # a spot: where the plan draws it, its whole round lit
        drawn = next((f for f in (self.map.floors[1]["features"] if self.map else [])
                      if f["kind"] == b["feature"]), None)
        x, y, r = (drawn["cx"], drawn["cy"], drawn["r"]) if drawn else (0, 0, None)
        return {"floor": 1, "site": True, "code": b["code"], "room_number": t(b["label"]), "label": t(b["label"]),
                "x": x, "y": y, "radius": r, "highlights": [], "landmark": None, "walk": None}

    def place_route(self, b: dict, origin: dict, via: str | None = None) -> dict:
        """The walk to a building of the grounds, or a spot of the main building:
        through the main building to one of its doors, then outside to it. Every
        way it has (a door of floor 1, and the walk from there) is worked out; the
        shortest is the route, unless `via` names another door, and the others are
        offered as other ways."""
        from .site import to_site
        exits = {ex["name"]: key for key, ex in self.router.exits.items()}
        target = self._place_map(b)
        tried = []
        for way in b["ways"]:
            door = self.router.place("exit", exits.get(way["exit"], ""))
            if not door:
                continue
            outside = [to_site(*p) for p in way.get("walk", [])]
            node = self.router.nodes[door["node"]]
            if way.get("inside"):
                outside = [[node["x"], node["y"]], [target["x"], target["y"]]]
            length = self.router.distance(origin, door) + sum(
                ((a[0] - c[0]) ** 2 + (a[1] - c[1]) ** 2) ** 0.5 for a, c in zip(outside, outside[1:]))
            tried.append((length, way, door, outside))
        if not tried:
            return {"kind": "route_error", "title": t("I couldn't find a way to {place}", place=t(b["label"])),
                    "summary": t("None of its doors is on the plans."), "suggestions": []}
        tried.sort(key=lambda t: t[0])
        chosen = next((t for t in tried if via and t[1]["exit"] == via), tried[0])
        length, way, door, outside = chosen
        inner = self.router.route(origin, door)
        at_door = origin["node"] == door["node"]
        steps = [] if at_door else list(inner["steps"])
        floors_of = [] if at_door else list(inner["step_floors"])
        if way.get("inside"):
            if at_door:
                steps.append(t("Come in through the main entrance into the main lobby."))
        else:
            steps.append(t("Go out by {door}.", door=door["label"]))
        steps += [t(step) for step in way["say"]]
        floors_of += [1] * (len(steps) - len(floors_of))
        legs = [] if at_door else list(inner["legs"])
        legs.append({"floor": 1, "points": outside, "outside": not way.get("inside")})
        floors = list(inner["floors"]) if not at_door else [1]
        if floors[-1] != 1:
            floors.append(1)
        signs = ([] if at_door else list(inner["signs"])) + [
            {"icon": "exit" if not way.get("inside") else "entrance", "text": capitalise(door["sign"])},
            {"icon": "door", "text": t(b["label"])}]
        spoken = t(b.get("spoken", b["label"]))
        summary = (t("From {start} to {place}.", start=inner["from"]["label"], place=spoken) if way.get("inside")
                   else t("From {start} to {place}, out by {door}.", start=inner["from"]["label"], place=spoken,
                          door=door["label"]))
        return {"kind": "route", "from": inner["from"],
                "to": {"kind": "place", "label": t(b["label"]), "floor": 1, "x": target["x"], "y": target["y"],
                       "code": b["code"]},
                "steps": steps, "step_floors": floors_of, "signs": signs, "legs": legs,
                "stairs": [] if at_door else inner["stairs"], "floors": floors, "note": inner.get("note"),
                "summary": summary,
                "via": way["exit"],
                "alternatives": [{"via": w[1]["exit"], "label": capitalise(t("out by {door}", door=w[2]["label"])),
                                  "longer": round((w[0] - length) / max(length, 1) * 100)}
                                 for w in tried if w is not chosen and not w[1].get("inside")]}

    # ------------------------------------------------------------ next class
    def _next_class_answer(self, classes: list[dict] | None, now: datetime | None) -> dict:
        """US18: where the asker's next class is, out of their own timetable. A
        class that has begun is not the next one: it is named as the one on now,
        and the way to the next one starts from its room."""
        if classes is None:
            return {"kind": "needs_account", "title": t("This needs an account"),
                    "summary": t("Your next class comes from your own timetable, and a visitor pass "
                                 "doesn't have one. Sign in with your SDU account and add your classes "
                                 "to your profile."),
                    "link": {"href": "/login", "label": t("Sign in")}, "suggestions": []}
        if not classes:
            return {"kind": "needs_account", "title": t("Your timetable is empty"),
                    "summary": t("Add your classes to your timetable, or import a screenshot of it, "
                                 "and I'll tell you where the next one is."),
                    "link": {"href": "/schedule", "label": t("Add your classes")}, "suggestions": []}
        now = campus_now(now)
        on_now, upcoming, days = next_class(classes, now)
        room = self.directory_room(upcoming["room"])
        when = class_day(upcoming, days)
        if not room:
            return {"kind": "needs_account",
                    "title": t("{subject}, {when} at {start}", subject=upcoming["subject"], when=when,
                               start=upcoming["start"]),
                    "summary": t("Its room, {room}, is no longer in the room directory. "
                                 "Choose the new one in your timetable.", room=upcoming["room"]),
                    "link": {"href": "/schedule", "label": t("Open your timetable")}, "suggestions": []}
        answer = self._room_answer(room)
        answer["summary"] = t("Your next class is {subject}, {when} at {start}, in {room}.",
                              subject=upcoming["subject"], when=when, start=upcoming["start"],
                              room=self._class_room(room, shown=True))
        answer["occasion"] = {"label": t("Your next class"), "title": upcoming["subject"],
                              "when": f"{capitalise(when)}, {upcoming['start']}–{upcoming['end']}",
                              "aside": t("On now: {subject} until {end}", subject=on_now["subject"],
                                         end=on_now["end"]) if on_now else None}
        answer["start"] = self._class_start(classes, upcoming, days, now)
        return answer

    def _class_start(self, classes: list[dict], upcoming: dict, days: int, now: datetime) -> str | None:
        """Where the walk to a class later today starts: the room of today's latest
        class so far. None when today holds no earlier class, and from the same room."""
        if days:
            return None
        hhmm = now.strftime("%H:%M")
        earlier = [c for c in classes if c["day"] == now.weekday() and c["start"] <= hhmm]
        if not earlier:
            return None
        room = self.directory_room(max(earlier, key=lambda c: c["start"])["room"])
        return room["room_number"] if room and room is not self.directory_room(upcoming["room"]) else None

    # ------------------------------------------------------------ directions
    def entrance(self) -> dict:
        from .routing import MAIN_ENTRANCE
        return self.router.place("exit", MAIN_ENTRANCE)

    def _place_of(self, answer: dict) -> dict | None:
        """The room an answer puts on the plan, as a place a route can end at
        (of several places with one name, the first; a start picks the nearest)."""
        if not self.router or (answer.get("kind") not in ("room", "service", "block")
                               and not answer.get("several")):
            return None
        code = (answer.get("map") or {}).get("code")
        return self.router.place("room", code) if code else None

    def _understood(self, text: str | None, known) -> str | None:
        """The first reading of a place typed into a route's field that `known` accepts:
        put into the parser's words in the language it looks like ("стадиона" ->
        "sports ground"), as typed, in Kazakh ("кітапханадан" -> "library"), or with a
        Kazakh ending taken off a Latin name ("SDU Life-тан"). As typed when none is."""
        if not text or not text.strip():
            return text
        from .i18n import detect
        from .questions import rewrite
        raw = text.strip()
        # the word before the place, typed into the field too: "от стадиона", "from D103"
        bare = re.sub(r"^(?:from|to|от|из|со?|до|ко?|во?|на)\s+", "", raw, flags=re.I) or raw
        lang = detect(bare)
        tries = [rewrite(bare, lang) if lang else bare, bare, raw, rewrite(bare, "kk"),
                 re.sub(r"(?<=[A-Za-z0-9])-[^\W\d_A-Za-z]+", "", bare)]
        for word in dict.fromkeys(w for w in tries if w):
            if known(word):
                return word
        return text

    def resolve_place(self, text: str | None) -> tuple[dict | None, dict | None]:
        """Where a route starts or ends, from what someone typed: the main
        entrance (also when nothing is typed), an exit by its name, or anything
        the search understands. Returns (place, the search answer if it failed)."""
        raw = PLACE_FILLER_RE.sub("", (text or "").strip())
        raw = PLACE_FILLER_RE.sub("", raw)
        key = normalize(raw)
        if not key or key in ENTRANCE_KEYS:
            return self.entrance(), None
        for exit_id, ex in self.router.exits.items():
            if key in (normalize(ex["name"]), normalize("the " + ex["name"])):
                return self.router.place("exit", exit_id), None
        # a spot of the main building the plans draw without a room (the Wi-Fi Zone, in
        # the main lobby): the walk starts at the door it is by, under the spot's name
        from .site import find_place
        spot = find_place(raw)
        if spot and "outline" not in spot[0] and spot[0].get("ways"):
            exits = {ex["name"]: k for k, ex in self.router.exits.items()}
            door = self.router.place("exit", exits.get(spot[0]["ways"][0]["exit"], ""))
            if door:
                return {**door, "label": t(spot[0].get("spoken", spot[0]["label"])), "spot": spot[0]["code"]}, None
        answer = self._search(raw, None)
        place = self._place_of(answer)
        return place, (None if place else answer)

    def _nearest_of_name(self, origin: dict, dest: dict, now: datetime | None,
                         asked: str = "") -> tuple[dict, dict | None]:
        """Several rooms share a name (restrooms, study spaces): from a known start,
        the one to walk to is the nearest, not the first from the lobby. A question
        that names which one ("Red Canteen 3rd floor", RED-CANTEEN-3) gets that one."""
        room = next(r for r in self.rooms if r["room_number"] == dest["key"])
        # "Study Space 4", STUDY-SPACE-4, "Red Canteen 3rd floor" name which one:
        # only a name any of them answers to ("study space") is the nearest
        if not is_named(room) or asked.strip().upper() == room["room_number"] or (
                asked and normalize(asked) != normalize(base_name(room["name"]))):
            return dest, None
        same = self.named.get(normalize(base_name(room.get("name") or ""))) if is_named(room) else None
        if not same or len(same) < 2:
            return dest, None
        places = [p for p in (self.router.place("room", r["room_number"]) for r in same) if p]
        best = min(places, key=lambda p: self.router.distance(origin, p))
        if best["key"] == dest["key"]:
            return dest, None
        chosen = next(r for r in same if r["room_number"] == best["key"])
        answer = self._room_or_service(chosen, now)
        answer["note"] = " ".join(filter(None, [
            answer.get("note"), tn(len(same), "The plans mark {n} place called {name}; this is the nearest one to {start}.",
                                   "The plans mark {n} places called {name}; this is the nearest one to {start}.",
                                   name=t(base_name(room["name"])), start=origin["label"])]))
        answer["suggestions"] = [ask_text(r) for r in same]
        return best, answer

    def _trip(self, query: str, now: datetime | None, step_free: bool = False) -> dict | None:
        """A question that names a start and a destination: the destination's
        answer, with the walk from the start. None when it is not such a question."""
        if not self.router:
            return None
        lowered = query.lower().strip()
        m = next((m for m in (r.search(lowered) for r in TRIP_RES) if m), None)
        if not m:
            return None
        frm, to = m.group("a"), m.group("b")
        outside = self._grounds_trip(frm, to, now, step_free)
        if outside:
            return outside
        answer = self._search(PLACE_FILLER_RE.sub("", to.strip()), now)
        dest = self._place_of(answer)
        if not dest:
            return None
        origin, _ = self.resolve_place(frm)
        note = None
        if origin is None:
            origin = self.entrance()
            note = t("I couldn't tell where \u201c{start}\u201d is, so the route starts at the main entrance. "
                     "Pick your start under the route to change it.", start=frm.strip(" ,.?"))
        elif answer.get("several"):
            dest, answer = self._nearest_of_several(origin, answer["several"], now)
        else:
            dest, nearer = self._nearest_of_name(origin, dest, now, PLACE_FILLER_RE.sub("", to.strip()))
            if nearer:
                answer = nearer
        if answer.get("several"):
            # no start to measure from: the first of them, on a card of its own
            answer = self._room_or_service(next(r for r in self.rooms if r["room_number"] == dest["key"]), now)
        answer["directions"] = (self.step_free_route(origin, dest) if step_free
                                else self.router.route(origin, dest))
        if note:
            answer["directions"]["note"] = " ".join(filter(None, [note, answer["directions"].get("note")]))
        return answer

    def _grounds_trip(self, frm: str, to: str, now: datetime | None, step_free: bool = False) -> dict | None:
        """A trip with a place of the grounds at one end ("from SDU Life to D103",
        "from D103 to the sports ground", "from the dorm to SDU Life"): the
        destination's card with the same walk GET /api/route gives, so the search
        box and the card's "Starting from" agree. None when neither end is outside."""
        from .site import find_place
        dest_words = PLACE_FILLER_RE.sub("", to.strip())
        start_site = self._grounds_place(frm)
        dest_site = find_place(dest_words)
        if not start_site and not (dest_site and "outline" in dest_site[0]):
            return None     # both inside (a spot like the Wi-Fi Zone is inside): the usual trip
        answer = self._site_answer(dest_words) if dest_site else self._search(dest_words, now)
        if not dest_site and not self._place_of(answer):
            return None
        route = self.directions(dest_words, frm, step_free=step_free)
        if route.get("kind") == "route_error":
            if start_site:
                return None
            # the start isn't a place we know: from the main entrance, and say so
            route = self.directions(dest_words, None, step_free=step_free)
            if route.get("kind") == "route_error":
                return None
            note = t("I couldn't tell where \u201c{start}\u201d is, so the route starts at the main entrance. "
                     "Pick your start under the route to change it.", start=frm.strip(" ,.?"))
            route["note"] = " ".join(filter(None, [note, route.get("note")]))
        if answer.get("several"):
            # the walk went to the nearest of them: the card is that one
            key = (route.get("to") or {}).get("code")
            room = next((r for r in self.rooms if r["room_number"] == key), None)
            if room:
                answer = self._room_or_service(room, now)
        answer["directions"] = route
        return answer

    def step_free_route(self, origin: dict, dest: dict) -> dict:
        """US25: the walk with no stairs on it. When there is none, the answer says
        so and offers the nearest place of the same kind that can be reached
        without a step (`alternative`), or says that none can."""
        route = self.router.route(origin, dest, step_free=True)
        if not route.get("step_free_none"):
            return route
        alt = self.step_free_alternative(origin, dest)
        route["alternative"] = alt
        route["steps"] = [route["summary"],
                          t("The nearest {kind} you can reach without stairs is {place}, {where}.",
                            kind=alt["kind"], place=alt["label"], where=alt["where"]) if alt else
                          t("No other place of that kind can be reached without stairs either.")]
        route["step_floors"] = [origin["floor"]] * len(route["steps"])
        return route

    def step_free_alternative(self, origin: dict, dest: dict) -> dict | None:
        """The nearest room like `dest` that a step-free walk from `origin` reaches:
        another of the same name (a restroom, a study space), else another of the
        same kind and purpose (a laboratory, a lecture hall)."""
        room = next((r for r in self.rooms if r["room_number"] == dest.get("key")), None)
        if not room or not self.router:
            return None
        if is_named(room) and len(self.named.get(normalize(base_name(room["name"])), [])) > 1:
            like = self.named[normalize(base_name(room["name"]))]
            kind = t(base_name(room["name"])).lower()
        elif room["type"] in ROOM_TYPES and room["type"] != "ROOM":
            like = [r for r in self.rooms if r["type"] == room["type"]
                    and (r.get("purpose") or "") == (room.get("purpose") or "")]
            kind = t(ROOM_TYPES[room["type"]]).lower()
        else:
            return None
        best, best_d = None, math.inf
        for other in like:
            if other is room or other["source"] in APPROXIMATE_SOURCES:
                continue
            place = self.router.place("room", other["room_number"])
            if not place or not self.router.step_free_place(place):
                continue
            d = self.router.distance(origin, place, step_free=True)
            if d < best_d:
                best, best_d = other, d
        if not best:
            return None
        return {"code": best["room_number"], "label": spoken(best), "ask": ask_text(best), "kind": kind,
                "where": t("floor {floor} of {building}", floor=best["floor_number"],
                           building=self.building_name(best["building_id"]))}

    def directions(self, to: str, frm: str | None = None, via: str | None = None,
                   step_free: bool = False) -> dict:
        """GET /api/route: the walk to a place, from the main entrance unless a
        start is given (US14: the start can be any room). A building of the grounds
        or a spot like the Wi-Fi Zone goes by a door of floor 1 (`via` picks one).
        `step_free` (US25): no stairs on the way."""
        from .site import find_place
        # what was typed in another case ("от стадиона", "кітапханадан") as the parser reads it;
        # what failed is said back as it was typed
        said_to, said_from = to, frm
        to = self._understood(to, lambda w: bool(find_place(w) or self._place_of(self._search(w, None))))
        frm = self._understood(frm, lambda w: bool(self._grounds_place(w) or self.resolve_place(w)[0]))
        found = find_place(PLACE_FILLER_RE.sub("", (to or "").strip()))
        # a start outside: a building or field of the grounds ("from SDU Life Centre")
        start_site = self._grounds_place(frm)
        if start_site:
            if found and "outline" not in found[0]:
                return self.grounds_to_spot(start_site, found[0])
            if found:
                return self.grounds_route(start_site, found[0])
            dest_answer = self._search(PLACE_FILLER_RE.sub("", (to or "").strip()), None)
            dest = self._place_of(dest_answer)
            if not dest:
                return {"kind": "route_error", "title": t("I couldn't find \u201c{place}\u201d", place=said_to),
                        "summary": t("Name the place you're going to the way you'd search for it: a room code "
                                     "like D103, a hall like A1, or a service like the library."),
                        "suggestions": dest_answer.get("suggestions", [])}
            return self.grounds_in_route(start_site, dest, step_free)
        if found:
            origin, failed = self.resolve_place(frm)
            if origin is None:
                return self._bad_start(said_from, failed)
            return self.place_route(found[0], origin, via)
        dest_answer = self._search(PLACE_FILLER_RE.sub("", (to or "").strip()), None)
        dest = self._place_of(dest_answer)
        if not dest:
            return {"kind": "route_error", "title": t("I couldn't find \u201c{place}\u201d", place=said_to),
                    "summary": t("Name the place you're going to the way you'd search for it: a room code "
                                 "like D103, a hall like A1, or a service like the library."),
                    "suggestions": dest_answer.get("suggestions", [])}
        origin, failed = self.resolve_place(frm)
        if origin is None:
            return self._bad_start(said_from, failed)
        if dest_answer.get("several"):
            dest, _ = self._nearest_of_several(origin, dest_answer["several"], None)
        else:
            dest, _ = self._nearest_of_name(origin, dest, None, PLACE_FILLER_RE.sub("", (to or "").strip()))
        return self.step_free_route(origin, dest) if step_free else self.router.route(origin, dest)

    # ------------------------------------------------------------ starting outside
    @staticmethod
    def _grounds_place(text: str | None) -> dict | None:
        """The building or field of the grounds a start names, or None (a spot of the
        main building, like the Wi-Fi Zone, starts inside and is not one)."""
        if not text:
            return None
        from .site import find_place
        raw = PLACE_FILLER_RE.sub("", text.strip())
        found = find_place(raw)
        if not found or "outline" not in found[0]:
            return None
        # a start is the place's whole name ("SDU Life Centre", "общежитие", "Sport Hall"),
        # not a phrase that has one of its words in it ("my dorm" is somebody's own)
        b, key = found[0], " ".join(raw.casefold().split())
        from .site import translated_names
        names = {b["code"].casefold(), b["label"].casefold(), *b["aliases"], *b.get("halls", {}),
                 *translated_names(b)}
        return b if key in names else None

    @staticmethod
    def _walk_steps(pixels: list, end_label: str | None) -> list[str]:
        """Steps for a walk outside, from its points: out to the drive, each stretch
        along it by the way it runs (north is up on the traced map), and the place at
        the end. The first and last stretches are only the way off and on the drive."""
        legs = []
        for (ax, ay), (bx, by) in zip(pixels, pixels[1:]):
            dx, dy = bx - ax, by - ay
            if abs(dx) < 1 and abs(dy) < 1:
                continue
            way = ("east" if dx > 0 else "west") if abs(dx) >= abs(dy) else ("south" if dy > 0 else "north")
            if legs and legs[-1] == way:
                continue
            legs.append(way)
        middle = legs[1:-1] if len(legs) > 2 else legs[1:] if end_label is None else []
        steps = [t("Walk out to the drive.")]
        # each text written out inside t(), so tools/i18n.py finds it
        say = {"north": lambda: t("Walk north along the drive."), "south": lambda: t("Walk south along the drive."),
               "east": lambda: t("Walk east along the drive."), "west": lambda: t("Walk west along the drive.")}
        steps += [say[w]() for w in middle]
        if end_label:
            steps.append(t("{place} is in front of you.", place=capitalise(end_label)))
        return steps

    def grounds_route(self, start: dict, end: dict) -> dict:
        """From one place of the grounds to another: the walk outside, along the drives."""
        from .site import outdoor_path, to_site
        to_place = self._place_map(end)
        here = {"kind": "place", "label": t(start["label"]), "floor": 1, "code": start["code"]}
        there = {"kind": "place", "label": t(end["label"]), "floor": 1, "x": to_place["x"], "y": to_place["y"],
                 "code": end["code"]}
        if start["code"] == end["code"]:
            said = t("You're already at {place}.", place=t(end["label"]))
            return {"kind": "route", "from": {**here, "x": to_place["x"], "y": to_place["y"]}, "to": there,
                    "steps": [said], "step_floors": [1], "signs": [], "legs": [], "stairs": [], "floors": [1],
                    "note": None, "summary": said, "alternatives": []}
        pixels = outdoor_path(start, end)
        if not pixels:
            return {"kind": "route_error", "title": t("I couldn't find a way to {place}", place=t(end["label"])),
                    "summary": t("None of its doors is on the plans."), "suggestions": []}
        points = [to_site(*p) for p in pixels]
        steps = self._walk_steps(pixels, t(end.get("spoken", end["label"])))
        return {"kind": "route", "from": {**here, "x": points[0][0], "y": points[0][1]}, "to": there,
                "steps": steps, "step_floors": [1] * len(steps),
                "signs": [{"icon": "door", "text": t(start["label"])}, {"icon": "door", "text": t(end["label"])}],
                "legs": [{"floor": 1, "points": points, "outside": True}], "stairs": [], "floors": [1],
                "note": None, "alternatives": [],
                "summary": t("From {start} to {place}, along the drive.", start=t(start["label"]),
                             place=t(end.get("spoken", end["label"])))}

    def grounds_in_route(self, start: dict, dest: dict, step_free: bool = False) -> dict:
        """From a place of the grounds into the main building: outside to the nearest of
        its doors (the ways to that place, walked back), then inside to the room."""
        from .site import to_site
        exits = {ex["name"]: key for key, ex in self.router.exits.items()}
        tried = []
        for way in start["ways"]:
            door = self.router.place("exit", exits.get(way["exit"], ""))
            if not door or not way.get("walk"):
                continue
            pixels = list(reversed(way["walk"]))
            outside = sum(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 for a, b in zip(pixels, pixels[1:]))
            tried.append((outside * 4.5 + self.router.distance(door, dest, step_free), pixels, door))
        if not tried:
            return {"kind": "route_error", "title": t("I couldn't find a way to {place}", place=dest["label"]),
                    "summary": t("None of its doors is on the plans."), "suggestions": []}
        _, pixels, door = min(tried, key=lambda x: x[0])
        inner = self.step_free_route(door, dest) if step_free else self.router.route(door, dest, step_free)
        outside = self._walk_steps(pixels, None)
        steps = outside + list(inner["steps"])
        legs = [{"floor": 1, "points": [to_site(*p) for p in pixels], "outside": True}] + list(inner["legs"])
        floors = list(inner["floors"]) or [1]   # the door is on floor 1, where inside begins
        return {**inner, "from": {"kind": "place", "label": t(start["label"]), "floor": 1, "code": start["code"],
                                  "x": legs[0]["points"][0][0], "y": legs[0]["points"][0][1]},
                "steps": steps, "step_floors": [1] * len(outside) + list(inner["step_floors"]),
                "signs": [{"icon": "door", "text": t(start["label"])}] + list(inner["signs"]),
                "legs": legs, "floors": floors, "alternatives": [],
                "summary": t("From {start} to {place}, in by {door}.", start=t(start["label"]),
                             place=dest["label"], door=door["label"])}

    def grounds_to_spot(self, start: dict, spot: dict) -> dict:
        """From a place of the grounds to a spot of the main building (the Wi-Fi Zone):
        in by the door its way names, then the few steps inside to it."""
        exits = {ex["name"]: key for key, ex in self.router.exits.items()}
        way = next((w for w in spot["ways"] if self.router.place("exit", exits.get(w["exit"], ""))), None)
        if not way:
            return {"kind": "route_error", "title": t("I couldn't find a way to {place}", place=t(spot["label"])),
                    "summary": t("None of its doors is on the plans."), "suggestions": []}
        door = self.router.place("exit", exits[way["exit"]])
        route = self.grounds_in_route(start, door)
        if route.get("kind") == "route_error":
            return route
        target = self._place_map(spot)
        node = self.router.nodes[door["node"]]
        said = [t(step) for step in way["say"]]
        spoken = t(spot.get("spoken", spot["label"]))
        return {**route,
                "to": {"kind": "place", "label": t(spot["label"]), "floor": 1, "x": target["x"], "y": target["y"],
                       "code": spot["code"]},
                "steps": list(route["steps"]) + said, "step_floors": list(route["step_floors"]) + [1] * len(said),
                "legs": list(route["legs"]) + [{"floor": 1, "points": [[node["x"], node["y"]],
                                                                       [target["x"], target["y"]]], "outside": False}],
                "signs": list(route["signs"]) + [{"icon": "door", "text": t(spot["label"])}],
                # the door in is the one nearest the start, said in the steps; not the spot's own
                "summary": t("From {start} to {place}.", start=t(start["label"]), place=spoken)}

    @staticmethod
    def _bad_start(frm: str | None, failed: dict | None) -> dict:
        return {"kind": "route_error", "title": t("I couldn't tell where \u201c{place}\u201d is", place=frm),
                "summary": t("Start from a room code like D103, a named place like the Library, "
                             "or the main entrance."),
                "suggestions": (failed or {}).get("suggestions", [])}

    def _nearest_of_several(self, origin: dict, codes: list[str], now: datetime | None) -> tuple[dict, dict]:
        """Of several places that answer a question, the one nearest the start, and
        its card, which says there are others."""
        places = [p for p in (self.router.place("room", c) for c in codes) if p]
        best = min(places, key=lambda p: self.router.distance(origin, p))
        room = next(r for r in self.rooms if r["room_number"] == best["key"])
        answer = self._room_or_service(room, now)
        others = [ask_text(r) for r in self.rooms if r["room_number"] in codes]
        answer["note"] = " ".join(filter(None, [
            answer.get("note"), tn(len(codes), "The plans mark {n} place like this; this is the nearest one to {start}.",
                                   "The plans mark {n} places like this; this is the nearest one to {start}.",
                                   start=origin["label"])]))
        answer["suggestions"] = others
        return best, answer

    # --------------------------------------------------------------- search
    def _search(self, query: str, now: datetime | None, context: str | None = None) -> dict:
        qn = normalize(query)
        # a room's other name of several words, inside a longer question ("how do
        # I get to Mini Red Hall"): that room, not one whose name is part of it
        if qn not in self.by_code:
            words = " " + " ".join(re.findall(r"[^\W_]+", query.casefold())) + " "
            alias = next((a for phrase, a in self.alias_phrases if f" {phrase} " in words), None)
            if alias:
                query, qn = alias, normalize(alias)
        lowered = query.lower().translate(CYR_TO_LAT)

        # exactly a room's code or alias: "D103", "A1", "Red Hall", "Study Space 2" —
        # unless it is the name several places share ("Red Canteen"): then all of them
        room = self.by_code.get(qn)
        if room:
            twins = self.named.get(qn, []) if is_named(room) else []
            if len(twins) > 1 and room in twins and query.strip().upper() != room["room_number"]:
                return self._named_answer(twins, now, floors=self._floors_in(query), query=query)
            return self._room_or_service(room, now)

        m = self._target(lowered, list(CODE_RE.finditer(lowered)))
        if m:
            code = m.group(1) + m.group(2)
            room = self.by_code.get(code)
            if room:
                return self._room_answer(room)
            return self._not_found(code.upper())

        m = BARREL_RE.search(lowered)
        if m:
            hall = self.by_code.get(m.group(1) + m.group(2))
            if hall:
                return self._room_answer(hall)

        # "room 204 in the Engineering building" — and the same thing split over
        # two turns, where the number came from the question before this one.
        blocks = self._buildings_in(qn, normalize(lowered), query.lower())
        found_number = self._target(query.lower(), list(BARE_NUMBER_RE.finditer(query)))
        digits = found_number.group(1) if found_number else (context or None)
        if digits and blocks:
            rooms = [self.by_code[key] for key in (normalize(b + digits) for b in blocks)
                     if key in self.by_code]
            if len(rooms) == 1:
                return self._room_answer(rooms[0])
            if rooms:
                return self._ambiguous(digits, rooms)
            if len(blocks) == 1:
                return self._not_found(f"{blocks[0]}{digits}")

        # the most specific service wins: "red canteen" before "canteen"
        best, best_len, best_alias = None, 0, ""
        for svc in self.services.values():
            for alias in svc["aliases"] + [normalize(svc["name"])]:
                if alias in qn and len(alias) > best_len:
                    best, best_len, best_alias = svc, len(alias), alias
        # a named room asked for more exactly than any service: "how do I get to red
        # canteen 3rd floor" is the 3rd-floor hall, not the 1st-floor Red Canteen
        named_room, named_len = None, best_len
        for alias, room in self.by_code.items():
            if len(alias) > named_len and is_named(room) and alias in qn \
                    and not re.search(re.escape(alias) + r"(?<=\d)(?:\d|st|nd|rd|th)", qn):
                # "studyspace3" is not in "study space 3rd floor"
                named_room, named_len = room, len(alias)
        if named_room:
            return self._room_or_service(named_room, now)
        generic = max((len(normalize(w)) for w in DEANERY_WORDS if normalize(w) in qn), default=0)
        # a school named in the question settles whose dean's office it is
        if generic and (best is None or best["category"] != DEANERY):
            return self._deanery_answer(blocks, now)
        if best:
            if not best.get("room_id") and normalize(best["name"]) in self.named:
                # restrooms: one service, a room in almost every block
                return self._named_answer(self.named[normalize(best["name"])], now, blocks,
                                          self._floors_in(query), query)
            home = next((r for r in self.rooms if r["room_id"] == best.get("room_id")), None)
            if home is not None and is_named(home) and not blocks:
                twins = self.named.get(normalize(base_name(home["name"])), [home])
                # a word that is also part of other places' names: "canteen" is the
                # Cafeteria, and the two Red Canteens too
                alike = [] if best_alias == normalize(base_name(home["name"])) else [
                    r for key, rooms in self.named.items() if best_alias in key for r in rooms if r not in twins]
                if alike:
                    return self._several(twins + alike, now, tn(len(twins + alike), "{n} place for \u201c{query}\u201d",
                                                                "{n} places for \u201c{query}\u201d",
                                                                query=ASKED.get() or query.strip(" ?.!")))
                if len(twins) > 1:
                    # "Red Canteen": one on floor 1, one on floor 3
                    return self._named_answer(twins, now, blocks, self._floors_in(query), query)
            return self._service_answer(best, now)

        names = [name for name in self.named if name in qn]
        if names:
            return self._named_answer(self.named[max(names, key=len)], now, blocks, self._floors_in(query), query)

        if found_number:
            matches = [r for r in self.rooms
                       if re.search(rf"(?<!\d){found_number.group(1)}$", r["room_number"])]
            matches = [r for r in matches if r["source"] not in APPROXIMATE_SOURCES] or matches
            if len(matches) == 1:
                return self._room_answer(matches[0])
            if matches:
                return self._ambiguous(found_number.group(1), matches)

        alone = TWIN_ALONE_RE.match(lowered)
        if alone:
            n = alone.group(1)
            halls = [r for r in self.rooms if re.search(rf" {n}$", r.get("distinct") or "")]
            if len(halls) == 1:
                return self._room_or_service(halls[0], now)

        if EVENTS_RE.search(query.lower()):
            return {"kind": "needs_account", "title": t("Campus events"),
                    "summary": t("What is on at SDU, soonest first, with where and when. "
                                 "Search by a word or pick a period, and tap one to see its place on the plan."),
                    "link": {"href": "/events", "label": t("See upcoming events")}, "suggestions": []}

        listing = self._purpose_answer(lowered, blocks)
        if listing:
            # every match one of several places with one name ("No4 study"): that group
            codes = {r["code"] for r in listing["results"]}
            group = next((rooms for rooms in self.named.values()
                          if len(rooms) > 1 and codes == {r["room_number"] for r in rooms}), None)
            if group:
                return self._named_answer(group, now, blocks, self._floors_in(query), query)
            return listing

        if blocks:
            return self._block_answer(blocks[0])

        # shaped like a room code but in no block there is ("Z999", "K204"): that room
        # is not on file, said as plainly as for "D999", with the format of a code (US6)
        shaped = re.fullmatch(r"\s*([a-z])\s?-?\s?(\d{3})\s*[?.!]*\s*", lowered)
        if shaped:
            # no block of that letter, so nothing near it to offer: the usual places instead
            return {**self._not_found((shaped.group(1) + shaped.group(2)).upper()),
                    "suggestions": ["D103", "G215", t("Red Hall"), t("Library")]}

        return {
            "kind": "no_match",
            "title": t("I couldn't tell which place you mean"),
            "summary": t("Try a room code like D103 or H304, a faculty such as the Business School, "
                         "or a service like library, cafeteria, dean's office or medcenter."),
            "suggestions": ["D103", "G215", t("Red Hall"), t("Library")],
        }

    def _deanery_answer(self, blocks: list[str], now: datetime | None) -> dict:
        """'Where is the dean's office?' — whose? One per school."""
        by_id = {r["room_id"]: r for r in self.rooms}
        offices = sorted((s for s in self.services.values() if s["category"] == DEANERY),
                         key=lambda s: self._walk_order(by_id[s["room_id"]]))
        mine = [s for s in offices if by_id[s["room_id"]]["building_id"] in blocks]
        if len(mine) == 1:
            return self._service_answer(mine[0], now)
        where = [t("{name} ({room}, floor {floor})", name=t(s["name"]), room=shown_code(by_id[s["room_id"]]),
                   floor=by_id[s["room_id"]]["floor_number"]) for s in offices]
        return {
            "kind": "ambiguous",
            "title": t("Each school has its own dean's office"),
            "summary": tn(len(offices), "There is {n}: {list}. Which school are you in?",
                          "There are {n}: {list}. Which school are you in?", list=human_list(where)),
            "suggestions": [s["name"] for s in offices],
        }

    @staticmethod
    def _floors_in(query: str) -> list[int]:
        """Which floors a question names: "on the 3rd floor", "floor 1", "3 этаж"."""
        found = []
        for m in FLOOR_WORD_RE.finditer(query.lower()):
            digit = m.group(1) or m.group(2)
            n = int(digit) if digit else FLOOR_WORDS[m.group(3)]
            if n not in found:
                found.append(n)
        return found

    def _buildings_in(self, qn: str, latin: str, raw: str = "") -> list[str]:
        """Which blocks a question names, most specific alias first."""
        found: list[str] = []
        for alias, building_id in self.building_aliases:
            if alias and alias in qn and building_id not in found:
                found.append(building_id)
        for m in BLOCK_WORD_RE.finditer(raw):
            letter = m.group(1).translate(BLOCK_LETTER).upper()
            if letter in self.buildings and letter not in found:
                found.append(letter)
        # a one-letter reply to "which block did you mean?"
        if not found and re.fullmatch(r"[a-i]", latin):
            found.append(latin.upper())
        return found

    @staticmethod
    def _target(text: str, matches: list) -> "re.Match | None":
        """Of several room codes in one question, the one asked about: not the
        one the asker is in ("I'm in D101, where is D105?"), else the last."""
        if len(matches) < 2:
            return matches[0] if matches else None
        going = [m for m in matches if not ORIGIN_RE.search(text[:m.start()])]
        return (going or matches)[-1]

    def _ambiguous(self, digits: str, matches: list[dict]) -> dict:
        codes = sorted(r["room_number"] for r in matches)
        floors = sorted({r["floor_number"] for r in matches})
        on = (t("all on floor {floor}", floor=floors[0]) if len(floors) == 1
              else t("on floors {list}", list=human_list([str(f) for f in floors])))
        return {
            "kind": "ambiguous",
            "title": t("Several blocks have a room {digits}", digits=digits),
            "summary": tn(len(codes), "There's a {digits} in {n} block: {list}, {on}. Which one did you mean? "
                                      "Naming the block or the faculty is enough.",
                          "There's a {digits} in {n} blocks: {list}, {on}. Which one did you mean? "
                          "Naming the block or the faculty is enough.",
                          digits=digits, list=human_list(codes), on=on),
            "suggestions": codes,
            "context": digits,
        }

    def _purpose_answer(self, lowered: str, blocks: list[str]) -> dict | None:
        """Every room whose purpose or name holds a word of the question ("computer
        lab", "lecture halls in Block D"), the closest textual match first."""
        words = [w for w in re.findall(r"[a-zа-яёәіңғүұқөһ']+", lowered)
                 if len(w) >= 3 and w not in PURPOSE_STOPWORDS]
        if not words:
            return None
        phrase = " ".join(words)
        stems = [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in words]   # "labs" finds "Laboratory room"
        scored = []
        for room in self.rooms:
            if blocks and room["building_id"] not in blocks:
                continue
            purpose = (room.get("purpose") or "").lower()
            name = (room.get("name") or "").lower() if is_named(room) else ""
            hits = [w for w in stems if w in purpose or w in name]
            if not hits:
                continue
            score = len(hits)
            if purpose == phrase or name == phrase:
                score += 3            # the whole question is the purpose: "lecture hall"
            elif phrase in purpose or phrase in name:
                score += 2
            if any(purpose.startswith(w) or name.startswith(w) for w in hits):
                score += 1
            scored.append((score, room))
        if not scored:
            return None
        top = max(s for s, _ in scored)
        rooms = [r for s, r in sorted(scored, key=lambda sr: (-sr[0], self._walk_order(sr[1])))
                 if s >= top - 1]                     # keep the close matches, drop the stragglers
        first = rooms[0]
        what = t(first.get("purpose") or "Room")
        answer = self._room_answer(first)
        quoted = ASKED.get()            # the whole question: it already names the block
        phrase = quoted or phrase
        if answer.get("map"):
            for r in rooms[1:]:
                point = self.map.room_point(r["room_number"])
                if point and point["floor"] == first["floor_number"]:
                    answer["map"]["highlights"].append({"room_number": r["room_number"], "role": "neighbour",
                                                        "x": point["x"], "y": point["y"]})
        title = (tn(len(rooms), "{n} match for \u201c{phrase}\u201d in Block {blocks}",
                    "{n} matches for \u201c{phrase}\u201d in Block {blocks}", phrase=phrase,
                    blocks=human_list(blocks)) if blocks and not quoted else
                 tn(len(rooms), "{n} match for \u201c{phrase}\u201d", "{n} matches for \u201c{phrase}\u201d",
                    phrase=phrase))
        return {
            "kind": "list",
            "title": title,
            "summary": t("Every room whose purpose or name matches, closest first. The first is {room}, "
                         "a {what} on floor {floor} of Block {block}; tap any other to see its way.",
                         room=shown_code(first), what=what.lower(),
                         floor=first["floor_number"], block=first["building_id"]),
            "results": [{"room_number": capitalise(shown_code(r).removeprefix("the "))
                         if r["room_number"].startswith("MEDCENTER") else shown_code(r),
                         "code": r["room_number"], "ask": ask_text(r), "purpose": t(r.get("purpose") or "Room"),
                         "building_id": r["building_id"], "floor_number": r["floor_number"]} for r in rooms],
            "map": answer.get("map"), "route": answer.get("route"), "room": answer.get("room"),
            "suggestions": [],
        }

    def _block_answer(self, building_id: str) -> dict:
        """Where a whole block or faculty is, when the question names no room."""
        rooms = [r for r in self.rooms if r["building_id"] == building_id]
        name = self.building_name(building_id)
        floors = sorted({r["floor_number"] for r in rooms})
        entry = min((r for r in rooms if r["zone"] in ("wing", "north")),
                    key=lambda r: (r["floor_number"], r["x"]), default=rooms[0])
        directions = self._room_answer(entry)
        floor_text = (t("floor {n}", n=floors[0]) if len(floors) == 1
                      else t("floors {a} to {b}", a=floors[0], b=floors[-1]))
        start = (t("you reach it through the foyer, at {room}", room=shown_code(entry)) if entry["zone"] == "north"
                 else t("its wings start at {room}", room=shown_code(entry)))
        return {
            "kind": "block",
            "title": t("Block {block}", block=building_id),
            "summary": tn(len(rooms), "{name}. {n} room on {floors}; {start}.", "{name}. {n} rooms on {floors}; {start}.",
                          name=name, floors=floor_text, start=start),
            "block": {"building_id": building_id, "name": name,
                      "floors": floors, "rooms": len(rooms)},
            "steps": directions["steps"][:3],
            "route": directions["route"],
            "map": directions["map"],
            "suggestions": [ask_text(r) for r in sorted(
                (r for r in rooms if r["zone"] in ("wing", "north") and r["floor_number"] == floors[0]),
                key=lambda r: r["x"])][:4],
            "note": None,
        }

    def _not_found(self, code: str) -> dict:
        close = difflib.get_close_matches(code.lower(), list(self.by_code.keys()), n=6, cutoff=0.5)
        seen, suggestions = set(), []
        for key in close:
            near = self.by_code[key]
            rn = near["room_number"]
            if rn not in seen and not rn.startswith("MEDCENTER") and not is_named(near):
                seen.add(rn)
                suggestions.append(rn)
        suggestions = suggestions[:3]
        summary = t("There's no room {code} on the evacuation plans I've digitised.", code=code) + " " + t(CODE_FORMAT_HINT)
        if suggestions:
            summary += " " + t("The closest real rooms are {list} — one of those might be the one you need.",
                               list=human_list(suggestions))
        return {"kind": "not_found", "title": t("No room {code} on file", code=code), "summary": summary,
                "suggestions": suggestions}

    # ------------------------------------------------------------ directions
    def building_name(self, bid: str) -> str:
        """"Block D — Faculty of Law & Social Sciences", in the language of the answer."""
        return t(self.buildings.get(bid) or "Block {block}", block=bid)

    def _room_answer(self, room: dict) -> dict:
        bid, floor = room["building_id"], room["floor_number"]
        english_building = self.buildings.get(bid, f"Block {bid}")
        building_name = self.building_name(bid)
        code = shown_code(room)
        steps: list[str] = []
        highlights: list[dict] = []

        steps.append(t("Come in through the main entrance into the Block C lobby (Wi-Fi Zone and wardrobe) "
                       "— the central corridor starts here and runs past every block."))
        if floor == 1:
            steps.append(t("Stay on the ground floor (floor 1)."))
        elif floor == 3:
            steps.append(t("Go up to floor {floor}. There are stairs along the central corridor and at the far "
                           "end of every wing, and from floor 2 also at the start of every wing, by the corridor.",
                           floor=floor))
        else:
            steps.append(t("Go up to floor {floor}. There are stairs along the central corridor "
                           "and at the far end of every wing.", floor=floor))

        block_label = t("Block {block}", block=bid)
        if bid == "I":
            steps.append(t("Keep going down the central corridor past Block H — Block I carries on from there "
                           "and its classroom wings repeat the Block H layout."))

        zone = room["zone"]
        door: dict = {}
        if zone == "wing":
            if bid != "I":
                steps.append(t("Follow the central corridor to Block {block} and turn into the Block {block} wing.",
                               block=bid))
            steps.append(self._wing_step(room, highlights, door))
        elif zone == "corridor":
            steps.append(self._corridor_step(room, block_label, highlights))
        elif zone == "west":
            steps.append(self._west_step(room, block_label, highlights, door))
        elif zone == "north":
            steps.append(self._north_step(room, highlights, door))
        else:
            steps.append(t("Find {room} in Block {block}.", room=code, block=bid))
        route = self._route(room, door)

        landmark = self._nearest_landmark(room)
        if landmark:
            mark = t(landmark["name"])
            if zone == "wing" and landmark["x"] > room["x"] + 15:
                steps.append(t("Landmark: the {landmark} is a little further along the wing — handy if you get "
                               "turned around.", landmark=mark))
            elif zone == "wing" and landmark["x"] < room["x"] - 15:
                steps.append(t("Landmark: the {landmark} is just back towards the central corridor — handy if you "
                               "get turned around.", landmark=mark))
            else:
                steps.append(t("Landmark: the {landmark} is close by — handy if you get turned around.", landmark=mark))
        else:
            steps.append(t("Landmark: {landmark} — handy if you get turned around.",
                           landmark=self._fallback_landmark(room)))

        dept = DEPARTMENTS.get(room.get("department") or "")
        rtype = ROOM_TYPES.get(room.get("type") or "")
        # a room with a purpose of its own says it rather than its kind:
        # "Freedom Experts Workshop", "Dean's office", not "Specialised room", "Office"
        if room.get("purpose") and room["purpose"] not in GENERIC_PURPOSES:
            rtype = room["purpose"]
        hall = barrel_name(room)
        facts = [t("{type} {hall} — one of the round \u201cbarrels\u201d", type=t(rtype), hall=hall)] \
            if hall and rtype else ([t(rtype)] if rtype else [])
        if dept and dept.split(" ")[-1] not in english_building:  # only when it differs from the block's own faculty
            facts.append(t(dept))
        svc = self.service_of(room)
        if svc and svc["name"] != display_code(room):
            facts.append(t(svc["name"]))

        note = None
        if room["source"] == "approximated_from_H":
            note = t("Block I isn't digitised yet — this position is copied from the matching Block H room, "
                     "so treat the door order as a best guess.")
        elif room["source"] == "sketch":
            note = t("Block I isn't digitised yet — this room is placed from a sketch of the floor, "
                     "so treat the door order as a best guess.")

        plan = None
        sheet = self.sheets.get(room["sheet_id"])
        if sheet and sheet.get("image_path"):
            plan = {
                "sheet_id": room["sheet_id"], "floor_number": floor, "section": sheet["section"],
                "image": f"/static/{sheet['image_path']}", "width": sheet["width_px"], "height": sheet["height_px"],
                "x": room["x"], "y": room["y"], "highlights": highlights,
                "landmark": {"name": landmark["name"], "type": landmark["type"],
                             "x": landmark["x"], "y": landmark["y"]} if landmark else None,
            }

        name = shown_name(room)
        return {
            "kind": "room",
            "map": self._map_payload(room, highlights, landmark),
            "title": name,
            "summary": (t("{room} (hall {hall}) is on floor {floor} of {building}.", room=name, hall=hall,
                          floor=floor, building=building_name) if hall else
                        t("{room} is on floor {floor} of {building}.", room=name, floor=floor,
                          building=building_name)),
            "room": {"room_number": name, "building_id": bid, "building_name": building_name,
                     "purpose": t(room.get("purpose") or "Room"),
                     "floor_number": floor, "zone": zone, "facts": facts, "source": room["source"]},
            "steps": steps, "route": route, "note": note, "plan": plan, "suggestions": [],
        }

    def _map_payload(self, room: dict, highlights: list[dict], landmark: dict | None) -> dict | None:
        """The same answer, in the coordinates of the redrawn vector floor plan."""
        if self.map is None:
            return None
        here = self.map.room_point(room["room_number"])
        if here is None:
            return None
        payload = {"floor": room["floor_number"], "room_number": shown_name(room),
                   "code": room["room_number"],
                   "x": here["x"], "y": here["y"], "radius": here["r"],
                   "highlights": [], "landmark": None}
        for hl in highlights:
            point = self.map.room_point(hl["room_number"])
            if point:
                payload["highlights"].append({"room_number": hl["room_number"],
                                              "role": hl["role"], "x": point["x"], "y": point["y"]})
        if landmark:
            point = self.map.to_map(room["sheet_id"], landmark["x"], landmark["y"])
            # drawn where the walk steps onto it, as the map draws the mark (Router.mark_spots)
            spot = self.router.mark_spots().get((room["floor_number"], landmark["type"], landmark["name"])) if (
                self.router and point) else None
            if spot:
                point = spot
            if point:
                payload["landmark"] = {"name": t(landmark["name"]), "type": landmark["type"],
                                       "x": point[0], "y": point[1]}
        return payload

    def _same_floor(self, room: dict, zone: str) -> list[dict]:
        return [r for r in self.rooms if r["floor_id"] == room["floor_id"] and r["zone"] == zone]

    def _wing_step(self, room: dict, highlights: list[dict], door: dict | None = None) -> str:
        wing = self._same_floor(room, "wing")
        ys = sorted(r["y"] for r in wing)
        split = None
        gaps = [(ys[i + 1] - ys[i], (ys[i + 1] + ys[i]) / 2) for i in range(len(ys) - 1)]
        if gaps and max(gaps)[0] >= 25:
            split = max(gaps)[1]
        if split is None:
            row, other = wing, []
            side = None
        else:
            upper = [r for r in wing if r["y"] < split]
            lower = [r for r in wing if r["y"] >= split]
            row, other = (upper, lower) if room["y"] < split else (lower, upper)
            side = "left" if room["y"] < split else "right"

        row = sorted(row, key=lambda r: r["x"])
        pos = row.index(room) + 1
        if door is not None:
            door.update(pos=pos, side=side, last=pos == len(row) and pos > 1)
        before = [r["room_number"] for r in row[:pos - 1]][-2:]
        code = shown_code(room)
        side_txt = (t(" on your left") if side == "left" else t(" on your right")) if side else ""
        values = {"room": code, "side": side_txt, "nth": ordinal(pos), "pos": pos, "list": human_list(before)}

        if pos == 1:
            sentence = t("{room} is the first door{side}, right as you enter the wing.", **values)
        elif pos == len(row):
            sentence = t("{room} is the last door{side}, at the far end of the wing — "
                         "you'll pass {list} on the way.", **values)
        else:
            sentence = t("{room} is the {nth} door{side}, just after {list}.", **values)

        for rn in before:
            r = next(x for x in row if x["room_number"] == rn)
            highlights.append({"room_number": rn, "x": r["x"], "y": r["y"], "role": "passed"})

        if other:
            opp = min(other, key=lambda r: abs(r["x"] - room["x"]))
            if abs(opp["x"] - room["x"]) <= 45:
                sentence += " " + t("Directly across the corridor is {room}.", room=opp["room_number"])
                highlights.append({"room_number": opp["room_number"], "x": opp["x"], "y": opp["y"], "role": "opposite"})
        return sentence

    def _route(self, room: dict, door: dict) -> list[dict]:
        """The answer as a directional sign: three or four short panels, each an
        arrow and a few words, read left to right like the signs in the corridor.
        The sentences in `steps` say the same thing in full."""
        bid, floor, zone = room["building_id"], room["floor_number"], room["zone"]
        route = [{"icon": "entrance", "text": t("Main lobby")}]
        if floor > 1:
            route.append({"icon": "stairs", "text": t("Floor {n}", n=floor)})
        if zone == "north":
            route.append({"icon": "ahead", "text": t("Block B foyer")})
        elif zone == "wing":
            route.append({"icon": "ahead", "text": t("Block {block} wing", block=bid)})
        else:
            route.append({"icon": "ahead", "text": t("Block {block}", block=bid)})

        if door.get("last"):
            route.append({"icon": "ahead", "text": t("Far end") if zone == "north" else t("Last door")})
        elif door.get("pos"):
            side = door.get("side")
            values = {"nth": capitalise(ordinal(door["pos"])), "pos": door["pos"]}
            text = (t("{nth} door, left", **values) if side == "left" else t("{nth} door, right", **values)) \
                if side else t("{nth} door", **values)
            route.append({"icon": side or "ahead", "text": text})
        elif zone == "corridor":
            route.append({"icon": "door", "text": t("On the corridor")})
        elif zone == "west" and door.get("opposite"):
            route.append({"icon": "door", "text": t("Opposite {room}", room=door["opposite"])})
        elif zone == "west":
            route.append({"icon": "door", "text": t("Across the corridor")})
        return route

    def _peers(self, room: dict) -> list[dict]:
        """Other rooms drawn on the same sheet; the two Medcenter rooms don't count as each other's neighbour."""
        is_med = room["room_number"].startswith("MEDCENTER")
        return [r for r in self.rooms if r["sheet_id"] == room["sheet_id"] and r is not room
                and not (is_med and r["room_number"].startswith("MEDCENTER"))]

    def _corridor_step(self, room: dict, block_label: str, highlights: list[dict]) -> str:
        peers = [r for r in self._peers(room) if r["zone"] == "corridor" and abs(r["y"] - room["y"]) <= 90]
        above = sorted([r for r in peers if r["y"] < room["y"]], key=lambda r: room["y"] - r["y"])[:1]
        below = sorted([r for r in peers if r["y"] > room["y"]], key=lambda r: r["y"] - room["y"])[:1]
        for r in above + below:
            highlights.append({"room_number": r["room_number"], "x": r["x"], "y": r["y"], "role": "neighbour"})
        code = spoken(room)
        base = t("When you reach {block}, look along the central corridor itself — "
                 "{room} opens straight onto it rather than into a wing.", block=block_label, room=code)
        if above and below:
            return base + " " + t("It's between {a} and {b}.", a=spoken(above[0]), b=spoken(below[0]))
        if above or below:
            return base + " " + t("It's right next to {room}.", room=spoken((above or below)[0]))
        return base

    def _across(self, room: dict) -> dict | None:
        """For a room built against the corridor's west wall: the corridor room
        facing it on the other side, if one is close."""
        geo = self.sheets.get(room["geo_sheet_id"] or "")
        if not geo or room["x"] < geo["west_max_x"] - WALL_ROOM_REACH:
            return None
        facing = [r for r in self.rooms if r["floor_id"] == room["floor_id"] and r["zone"] == "corridor"]
        best = min(facing, key=lambda r: abs(r["y"] - room["y"]), default=None)
        return best if best and abs(best["y"] - room["y"]) <= 40 else None

    def _west_step(self, room: dict, block_label: str, highlights: list[dict],
                   door: dict | None = None) -> str:
        code = spoken(room)
        opposite = self._across(room)
        if opposite:
            highlights.append({"room_number": opposite["room_number"], "x": opposite["x"],
                               "y": opposite["y"], "role": "opposite"})
            if door is not None:
                door["opposite"] = shown_code(opposite)
            return t("When you reach {block}, keep to the left-hand wall of the central corridor — "
                     "{room} is right there, directly across from {other}.", block=block_label, room=code,
                     other=spoken(opposite))
        if room["building_id"] == "C" and room["floor_number"] == 1:
            near = sorted((r for r in self._peers(room) if r["zone"] == "west" and r["building_id"] == "C"),
                          key=lambda r: (r["x"] - room["x"]) ** 2 + (r["y"] - room["y"]) ** 2)[:1]
            for r in near:
                highlights.append({"room_number": r["room_number"], "x": r["x"], "y": r["y"], "role": "neighbour"})
            if near:
                return t("{room} is in the main lobby itself, on the entrance side, next to {other}.",
                         room=spoken(room, start=True), other=spoken(near[0]))
            return t("{room} is in the main lobby itself, on the entrance side.", room=spoken(room, start=True))
        if room["building_id"] in ("D", "E") and room["floor_number"] in (1, 2):
            place = t("the round lecture halls (the \"barrels\")")
        elif room["building_id"] in ("D", "E") and room["floor_number"] == 3:
            place = t("the round study spaces")
        else:
            place = t("the rooms on that side")
        sentence = t("At {block}, cross to the opposite side of the central corridor from the classroom wings — "
                     "{room} is among {place}.", block=block_label, room=code, place=place)

        twins = self._twins(room)
        if twins:
            # four rooms all called "Study Space": say which one, not "next to Study Space"
            pos = twins.index(room)
            for r in twins[max(pos - 1, 0):pos] + twins[pos + 1:pos + 2]:
                highlights.append({"room_number": r["room_number"], "x": r["x"], "y": r["y"], "role": "neighbour"})
            return sentence + " " + tn(len(twins), "There is {n} of them on this floor; this is the {nth} from the lobby end.",
                                       "There are {n} of them on this floor; this is the {nth} from the lobby end.",
                                       nth=ordinal(pos + 1), pos=pos + 1)

        peers = [r for r in self._peers(room) if r["zone"] == "west"
                 and math.hypot(r["x"] - room["x"], r["y"] - room["y"]) <= WEST_NEIGHBOUR_REACH]
        # prefer neighbours from the same block, fall back to anything close on the sheet
        near = sorted(peers, key=lambda r: (r["building_id"] != room["building_id"],
                                            (r["x"] - room["x"]) ** 2 + (r["y"] - room["y"]) ** 2))[:2]
        for r in near:
            highlights.append({"room_number": r["room_number"], "x": r["x"], "y": r["y"], "role": "neighbour"})
        if near:
            sentence += " " + t("Look for it next to {list}.", list=human_list([spoken(r) for r in near]))
        return sentence

    def _twins(self, room: dict) -> list[dict]:
        """The rooms on this floor that share the room's name, in walking order —
        empty unless there is more than one."""
        if not is_named(room):
            return []
        same = [r for r in self.named.get(normalize(base_name(room["name"])), [])
                if r["floor_number"] == room["floor_number"]]
        return same if len(same) > 1 else []

    def _north_step(self, room: dict, highlights: list[dict], door: dict | None = None) -> str:
        """Blocks A and B: count the doors along the foyer that runs east from the lobby."""
        row = sorted((r for r in self.rooms if r["zone"] == "north"
                      and r["floor_number"] == room["floor_number"]), key=lambda r: r["x"])
        code = spoken(room, start=True)       # it starts the sentence after the intro
        intro = t("From the lobby, go through to the Block B foyer — the wide hall that runs east "
                  "from the lobby's north-east side.")
        if room is row[-1] and len(row) > 1:
            if door is not None:
                door.update(pos=len(row), side=None, last=True)
            before = [r for r in row[:-1] if r["y"] < NORTH_FOYER_Y][-2:] or row[-3:-1]
            for r in before:
                highlights.append({"room_number": r["room_number"], "x": r["x"], "y": r["y"], "role": "passed"})
            return intro + " " + t("{room} is at the far end of it; you'll pass {list} on the way.",
                                   room=code, list=human_list([spoken(r) for r in before]))
        north = room["y"] < NORTH_FOYER_Y
        side = "left" if north else "right"
        same = [r for r in row[:-1] if (r["y"] < NORTH_FOYER_Y) == north]
        pos = same.index(room) + 1
        if door is not None:
            door.update(pos=pos, side=side, last=False)
        before = same[:pos - 1][-2:]
        for r in before:
            highlights.append({"room_number": r["room_number"], "x": r["x"], "y": r["y"], "role": "passed"})
        side_txt = t(" on your left") if side == "left" else t(" on your right")
        if pos == 1:
            return intro + " " + t("{room} is the first door{side}.", room=code, side=side_txt)
        return intro + " " + t("{room} is the {nth} door{side}, just after {list}.", room=code, side=side_txt,
                               nth=ordinal(pos), pos=pos, list=human_list([spoken(r) for r in before]))

    def _fallback_landmark(self, room: dict) -> str:
        """US1 wants a recognisable landmark with every answer. Where no exit or
        stairwell is close enough, the room's own surroundings are the landmark."""
        block = room["building_id"]
        if room["zone"] == "north":
            return t("the main lobby with the Wi-Fi Zone, at the west end of the foyer")
        if room["zone"] == "west":
            halls = [r for r in self.rooms if r["floor_id"] == room["floor_id"]
                     and r is not room and barrel_name(r)]
            if halls:
                near = min(halls, key=lambda r: (r["x"] - room["x"]) ** 2 + (r["y"] - room["y"]) ** 2)
                return t("the round lecture halls on that side of the corridor — the nearest is "
                         "{room}, the one everyone calls {hall}", room=near["room_number"], hall=barrel_name(near))
        if room["zone"] == "corridor":
            return t("the central corridor itself, along the Block {block} stretch of it", block=block)
        if room["building_id"] == "I":
            return t("the far end of the central corridor, past Block H")
        return t("the mouth of the Block {block} wing, where it opens off the central corridor", block=block)

    def _nearest_landmark(self, room: dict) -> dict | None:
        candidates = self.landmarks.get(room["floor_id"], [])
        if room["zone"] == "north":
            # Blocks A and B share one foyer, and its exits
            candidates = [lm for fid, items in self.landmarks.items()
                          if self.floors[fid]["building_id"] in NORTH_BLOCKS
                          and self.floors[fid]["floor_number"] == room["floor_number"] for lm in items]
        if room["building_id"] == "I":
            candidates = []  # no plan of our own, don't point at Block H's exits
        best, best_d = None, None
        for lm in candidates:
            if lm["type"] == "level":
                continue  # a change of level is a stretch of corridor, not a thing to look for
            if lm["name"].lower() == display_code(room).lower():
                continue  # the wardrobe is no landmark for the wardrobe
            d = ((lm["x"] - room["x"]) ** 2 + (lm["y"] - room["y"]) ** 2) ** 0.5
            if best_d is None or d < best_d:
                best, best_d = lm, d
        return best if best_d is not None and best_d <= 320 else None

    # --------------------------------------------------------------- services
    def _service_payload(self, svc: dict, now: datetime | None) -> dict:
        now = campus_now(now)
        hours = svc["hours"]
        status, open_now = t("Opening hours aren't on file yet"), None
        if hours:
            dow, hhmm = now.weekday(), now.strftime("%H:%M")
            today = hours.get(dow, [])
            current = next(((o, c) for o, c in today if o <= hhmm < c), None)
            later = [o for o, _ in today if o > hhmm]
            if current:
                open_now = True
                # "until 12:30" before lunch would read as closing for the day
                gap = next((o for o, _ in today if o >= current[1]), None)
                status = (t("Open until {time}, back at {back} after lunch", time=current[1], back=gap) if gap
                          else t("Open until {time}", time=current[1]))
            elif later and today and today[0][0] <= hhmm:
                open_now, status = False, t("Lunch break, back at {time}", time=later[0])
            elif later:
                open_now, status = False, t("Closed, opens today at {time}", time=later[0])
            else:
                open_now = False
                for i in range(1, 8):
                    d = (dow + i) % 7
                    if hours.get(d):
                        status = (t("Closed, opens tomorrow at {time}", time=hours[d][0][0]) if i == 1 else
                                  t("Closed, opens {day} at {time}", day=day_name(d), time=hours[d][0][0]))
                        break
        table = []
        for d, intervals in sorted(hours.items()):
            breaks = [f"{intervals[i][1]}–{intervals[i + 1][0]}" for i in range(len(intervals) - 1)]
            table.append({"day": DAY_NAMES[d], "open": intervals[0][0], "close": intervals[-1][1],
                          "break": breaks[0] if breaks else None})
        group, group_label, order = GROUP_OF.get(svc["category"], ("other", "Other", len(SERVICE_GROUPS)))
        category = CATEGORY_LABELS.get(svc["category"])
        return {"kind": "service", "service_id": svc["service_id"], "name": t(svc["name"]),
                "short_name": t(svc["short_name"]) if svc.get("short_name") else None,
                "category": svc["category"], "category_label": t(category) if category else None,
                "group": group, "group_label": t(group_label), "group_order": order,
                "open_now": open_now, "status": status, "hours": table,
                "notes": t(svc["notes"]) if svc.get("notes") else None, "ask": svc["name"],
                "location": self._service_location(svc)}

    def _service_answer(self, svc: dict, now: datetime | None) -> dict:
        payload = self._service_payload(svc, now)
        notes = []
        room = next((r for r in self.rooms if r["room_id"] == svc.get("room_id")), None)
        more = [r for r in self.rooms if r["room_id"] in svc["more_rooms"]]
        if room and more:
            notes.append(t("It takes {list}; the route goes to {room}, the next door is the same office.",
                           list=human_list([shown_code(room)] + [shown_code(r) for r in more]),
                           room=shown_code(room)))
        others = [r for r in self.named.get(normalize(base_name(room["name"])), [])
                  if r["floor_number"] != room["floor_number"]] if room else []
        if others:
            notes.append(t("The plans also mark {name} on floor {list}.", name=t(base_name(svc["name"])),
                           list=human_list(sorted({str(r["floor_number"]) for r in others}))))
        result = {"kind": "service", "title": t(svc["name"]), "service": payload,
                  "suggestions": [ask_text(r) for r in others], "note": " ".join(notes) or None}
        if room:
            directions = self._room_answer(room)
            result.update({"summary": t("{name} is on floor {floor} of {building}.", name=t(svc["name"]),
                                        floor=room["floor_number"], building=self.building_name(room["building_id"]))
                                      + f" {payload['status']}.",
                           "steps": directions["steps"], "route": directions["route"],
                           "plan": directions["plan"],
                           "map": directions["map"], "room": directions["room"]})
            if directions.get("note"):   # e.g. Block I's position is a copy of Block H's
                result["note"] = " ".join(filter(None, [result["note"], directions["note"]]))
            for r in more:
                point = self.map.room_point(r["room_number"]) if self.map else None
                if point and result["map"]:
                    result["map"]["highlights"].append({"room_number": r["room_number"], "role": "neighbour",
                                                        "x": point["x"], "y": point["y"]})
        else:
            result.update({"summary": f"{payload['status']}. " + t("Its exact room isn't on the digitised plans yet."),
                           "steps": [], "plan": None, "map": None})
        return result

    def service_of(self, room: dict) -> dict | None:
        """The service a room houses. Rooms of one place on the same floor (the
        two Medcenter rooms) share it; the same name on another floor does not."""
        by_id = {r["room_id"]: r for r in self.rooms}
        for svc in self.services.values():
            if room["room_id"] in svc["more_rooms"]:
                return svc
            home = by_id.get(svc.get("room_id"))
            if home and (home is room or (home["floor_number"] == room["floor_number"]
                                          and display_code(home) == display_code(room))):
                return svc
        return None

    def hosted_service(self, room: dict) -> dict | None:
        """The service a room answers as. A place known by its name (the Library,
        the Medcenter) is the service; a numbered room that also holds one (D109,
        home of Student Support) stays a room and names the service among its facts."""
        named = is_named(room) or room["room_number"].startswith("MEDCENTER")
        return self.service_of(room) if named else None

    def _room_or_service(self, room: dict, now: datetime | None) -> dict:
        """A room that is a service answers as the service, hours included."""
        svc = self.hosted_service(room)
        return self._service_answer(svc, now) if svc else self._room_answer(room)

    @staticmethod
    def _twin_numbers_in(query: str) -> list[int]:
        """The numbers a question gives for one of several numbered places."""
        found = []
        for m in TWIN_NUMBER_RE.finditer(query.lower()):
            if m.group(1):
                n = int(m.group(1))
            else:
                word = m.group(2)
                n = TWIN_WORDS.get(word) or next((v for k, v in TWIN_WORDS.items() if word.startswith(k)), None)
            if n and n not in found:
                found.append(n)
        return found

    def _named_answer(self, rooms: list[dict], now: datetime | None,
                      blocks: list[str] | None = None, floors: list[int] | None = None,
                      query: str = "") -> dict:
        """A place asked for by name. Several rooms can share one ("Study Space",
        "Restroom", "Red Canteen"): the one whose number the question gives
        ("study space No. 4"), the ones in the block or on the floor it names,
        or else every one of them, so none is missed."""
        numbered = {int(re.search(r"(\d+)$", r["distinct"]).group(1)): r for r in rooms
                    if re.search(r" \d+$", r.get("distinct") or "")}
        picked = [numbered[n] for n in self._twin_numbers_in(query) if n in numbered]
        if len(picked) == 1:
            return self._room_or_service(picked[0], now)
        inside = [r for r in rooms if r["building_id"] in (blocks or [])]
        rooms = inside or rooms
        rooms = [r for r in rooms if r["floor_number"] in (floors or [])] or rooms
        if len(rooms) == 1:
            return self._room_or_service(rooms[0], now)
        name = t(base_name(rooms[0]["name"]))
        title = (tn(len(rooms), "{n} place called {name} in Block {blocks}", "{n} places called {name} in Block {blocks}",
                    name=name, blocks=human_list(blocks)) if inside else
                 tn(len(rooms), "{n} place called {name}", "{n} places called {name}", name=name))
        return self._several(rooms, now, title)

    def _several(self, rooms: list[dict], now: datetime | None, title: str) -> dict:
        """Several places that answer one question, all of them: a short list, each
        with where it is (and whether it is open), and every one on the first's
        floor lit on the plan. A tap on one opens it, with the way there."""
        first = rooms[0]
        floors = sorted({r["floor_number"] for r in rooms})
        blocks = sorted({r["building_id"] for r in rooms})
        on = (t("All on floor {floor}", floor=floors[0]) if len(floors) == 1
              else t("On floors {list}", list=human_list([str(f) for f in floors])))
        where = (t("{on}, in Blocks {list}", on=on, list=human_list(blocks)) if len(blocks) > 1
                 else t("{on}, in Block {list}", on=on, list=human_list(blocks)))
        answer = self._room_or_service(first, now)
        if answer.get("map"):
            shown = {h["room_number"] for h in answer["map"]["highlights"]}
            for r in rooms[1:]:
                point = self.map.room_point(r["room_number"])
                if point and point["floor"] == first["floor_number"] and r["room_number"] not in shown:
                    answer["map"]["highlights"].append({"room_number": r["room_number"], "role": "neighbour",
                                                        "x": point["x"], "y": point["y"]})
        results = []
        for r in rooms:
            svc = self.service_of(r)
            status = self._service_payload(svc, now) if svc else None
            results.append({"room_number": capitalise(shown_name(r).removeprefix("the "))
                            if r["room_number"].startswith("MEDCENTER") else shown_name(r),
                            "code": r["room_number"], "ask": ask_text(r), "purpose": t(r.get("purpose") or "Room"),
                            "status": status["status"] if status and status["hours"] else None,
                            "open": status["open_now"] if status and status["hours"] else None,
                            "building_id": r["building_id"], "floor_number": r["floor_number"]})
        shown_floor = (" " + t("The plan shows the ones on floor {floor}.", floor=first["floor_number"])
                       if len(floors) > 1 and answer.get("map") else "")
        return {
            "kind": "list", "title": title,
            "summary": f"{where}. " + t("Tap one to see it on the plan and the way there.") + shown_floor,
            "results": results, "several": [r["room_number"] for r in rooms],
            "map": answer.get("map"), "route": answer.get("route"), "room": answer.get("room"),
            "suggestions": [],
        }
