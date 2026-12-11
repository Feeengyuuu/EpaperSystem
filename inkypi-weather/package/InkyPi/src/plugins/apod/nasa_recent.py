"""NASA's newest library pictures: the stand-in while the day's APOD is not there to show.

images-assets.nasa.gov/recent.json lists the image library's 100 newest uploads with their
size variants. Most of them are event photography (signings, briefings, crew portraits); the
page wants a view: Earth from the station, a rocket on its pad, an aircraft in flight. The
pick is the same all day, and people and press pictures are passed over where the record's own
words give them away.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Mapping

RECENT_URL = "https://images-assets.nasa.gov/recent.json"
MAX_RECENT_BYTES = 768 * 1024
RECENT_TIMEOUT_SECONDS = 12
MEDIA_HOST_PREFIX = "https://images-assets.nasa.gov/image/"
# The variant asked for (1280 px on the long side, about 100 KB) and the least it may measure:
# the page's photo cell, with a margin.
VARIANT_SUFFIX = "~medium.jpg"
MIN_WIDTH, MIN_HEIGHT = 800, 500
MIN_ASPECT = 1.2
MAX_CANDIDATES = 4
# NASA Headquarters' photo desk covers events and people; its uploads are passed over whole.
PEOPLE_CENTERS = frozenset({"HQ"})
_PEOPLE = re.compile(
    r"\b(astronauts?|cosmonauts?|crew(members?)?|portraits?|press|conference|briefing|discussion|remarks|"
    r"ceremony|signs?|signing|agreement|administrator|ambassador|director|officials?|viewing|watch(es|ing)?|"
    r"gather(s|ed)?|members|employees?|visits?|tour|meeting|inspector|engineers?|technicians?|students?|"
    r"awards?|speaks?|poses?|panel|interview|team|guests?|attendees?|participants?|leadership|"
    r"photographer|workers?)\b",
    re.IGNORECASE,
)
_VIEW = re.compile(
    r"\b(earth|orbit|aurora|galaxy|nebula|moon|lunar|mars|sun|solar|comet|planet|telescope image|clouds?|"
    r"coast|valley|mountains?|island|river|city lights|launch(es)?|liftoff|rocket|rollout|flight|"
    r"flies|aircraft|landing)\b",
    re.IGNORECASE,
)
# The station's own frames (iss075e0292191) are the crew's photographs out of the window or of
# each other; the people pattern sorts the second kind out.
_STATION_FRAME = re.compile(r"^iss\d{3}e\d+$", re.IGNORECASE)


def _text(value: Any, maximum: int) -> str:
    return " ".join(str(value or "").split())[:maximum]


def _lead(description: str) -> str:
    """The description's opening, past the station's "iss075e... (Dec. 7, 2026) ---" stamp."""
    return description.split("---", 1)[-1].strip()[:220]


def _variant(links: Any) -> tuple[str, int, int] | None:
    for link in links if isinstance(links, list) else []:
        if not isinstance(link, Mapping):
            continue
        href = str(link.get("href") or "")
        if not (href.startswith(MEDIA_HOST_PREFIX) and href.endswith(VARIANT_SUFFIX)):
            continue
        try:
            width, height = int(link.get("width")), int(link.get("height"))
        except (TypeError, ValueError):
            return None
        return href, width, height
    return None


def parse_recent(payload: Any) -> list[dict[str, Any]]:
    """The landscape pictures in the listing that are not of people or events, best first within
    the listing's own (newest first) order: each with its title, day, description, credit, the
    picture's address and a score for how much of a view it is."""
    collection = payload.get("collection") if isinstance(payload, Mapping) else None
    items = collection.get("items") if isinstance(collection, Mapping) else None
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items if isinstance(items, list) else []:
        data = item.get("data") if isinstance(item, Mapping) else None
        facts = data[0] if isinstance(data, list) and data and isinstance(data[0], Mapping) else None
        if facts is None or str(facts.get("media_type") or "").casefold() != "image":
            continue
        title = _text(facts.get("title"), 300)
        center = _text(facts.get("center"), 16).upper()
        try:
            day = date.fromisoformat(str(facts.get("date_created") or "")[:10]).isoformat()
        except ValueError:
            continue
        variant = _variant(item.get("links"))
        if not title or variant is None or center in PEOPLE_CENTERS:
            continue
        url, width, height = variant
        if width < MIN_WIDTH or height < MIN_HEIGHT or width < height * MIN_ASPECT:
            continue
        description = _text(facts.get("description"), 4000)
        keywords = facts.get("keywords") if isinstance(facts.get("keywords"), list) else []
        words = " ".join([title, _lead(description), *(str(word) for word in keywords[:24])])
        if _PEOPLE.search(words):
            continue
        # One picture of a set: the listing repeats a title for every frame of an event.
        if title.casefold() in seen:
            continue
        seen.add(title.casefold())
        score = (2 if _STATION_FRAME.match(str(facts.get("nasa_id") or "")) else 0) + (
            1 if _VIEW.search(words) else 0)
        credit = _text(facts.get("photographer"), 120).strip("() ") or (f"NASA/{center}" if center else "NASA")
        found.append({"title": title, "date": day, "explanation": description, "credit": credit, "url": url,
                      "score": score})
    return found


def pick_for_day(pictures: list[dict[str, Any]], day: date) -> list[dict[str, Any]]:
    """The day's stand-ins in the order to try them: the best-scored pictures, starting from the
    one the calendar day lands on, so the same day always gives the same picture and the next
    day another."""
    if not pictures:
        return []
    best = max(picture["score"] for picture in pictures)
    first = [picture for picture in pictures if picture["score"] == best]
    start = day.toordinal() % len(first)
    ordered = first[start:] + first[:start] + sorted(
        (picture for picture in pictures if picture["score"] != best), key=lambda picture: -picture["score"])
    return ordered[:MAX_CANDIDATES]
