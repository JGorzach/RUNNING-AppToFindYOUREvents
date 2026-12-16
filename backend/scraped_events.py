"""Wydarzenia ze scrapera (plik JSON eksportowany przez scraper.py)."""

import json
import os
import threading

from user_events import SCRAPER_DIR

EVENTS_JSON = os.getenv("EVENTS_JSON", os.path.join(SCRAPER_DIR, "wydarzenia_sportowe.json"))

_lock = threading.Lock()
_cache: tuple[float, list[dict]] = (-1.0, [])


def load() -> list[dict]:
    """Zawartość JSON-a; wczytywana ponownie tylko, gdy scraper zapisał nowy plik."""
    global _cache
    mtime = os.path.getmtime(EVENTS_JSON)  # FileNotFoundError, gdy scraper jeszcze nie działał
    with _lock:
        if _cache[0] != mtime:
            with open(EVENTS_JSON, encoding="utf-8") as f:
                _cache = (mtime, json.load(f))
        return _cache[1]


def find(event_id: str) -> dict | None:
    try:
        return next((e for e in load() if e.get("id") == event_id), None)
    except FileNotFoundError:
        return None
