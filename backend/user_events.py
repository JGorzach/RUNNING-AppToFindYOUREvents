"""Wydarzenia dodawane przez zalogowanych użytkowników (np. organizatorów).

Publikowane od razu, z podpisem autora. Usunąć może je autor albo administrator (ADMIN_EMAILS).
"""

import os
import re
import sqlite3
import sys
import time
from collections import defaultdict, deque
from datetime import date
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator, model_validator

from auth import current_user, current_user_optional, is_admin
from db import db, now

# geocoding.py ze scrapera: słownik miast regionu + cache + Wikidata
SCRAPER_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scraper⁄bazadanych")
sys.path.insert(0, SCRAPER_DIR)
from geocoding import clean_city_name, get_coordinates, init_geocode_cache  # noqa: E402

# Ta sama lista co DisciplineType w scraper.py – przy zmianie zaktualizuj obie.
DISCIPLINES = (
    "bieganie", "triathlon", "nordic walking", "piłka nożna", "siatkówka", "koszykówka",
    "piłka ręczna", "kolarstwo", "pływanie", "sporty wodne", "tenis stołowy", "tenis i badminton",
    "sporty walki", "sporty zimowe", "fitness i taniec", "szachy", "strzelectwo", "wędkarstwo", "inne",
)

MAX_EVENTS_PER_DAY = 10  # na użytkownika – ochrona przed spamem
_created: dict[int, deque[float]] = defaultdict(deque)

router = APIRouter(prefix="/api")


class UserEventIn(BaseModel):
    title: str = Field(min_length=3, max_length=150)
    event_date: date
    end_date: Optional[date] = None
    time: Optional[str] = None
    location: str = Field(min_length=2, max_length=200)
    city: str = Field(min_length=2, max_length=60)
    discipline: str
    url: Optional[str] = Field(default=None, max_length=500)
    summary: str = Field(min_length=10, max_length=600)

    @field_validator("title", "location", "city", "summary")
    @classmethod
    def _strip(cls, value: str) -> str:
        return re.sub(r"\s+", " ", value).strip()

    @field_validator("time")
    @classmethod
    def _check_time(cls, value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("time_invalid")
        return value

    @field_validator("discipline")
    @classmethod
    def _check_discipline(cls, value: str) -> str:
        if value not in DISCIPLINES:
            raise ValueError("discipline_invalid")
        return value

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: Optional[str]) -> Optional[str]:
        if not value or not value.strip():
            return None
        value = value.strip()
        # tylko http(s) – blokuje np. javascript: w linku na karcie
        if not re.match(r"^https?://[^\s/$.?#][^\s]*$", value, re.IGNORECASE):
            raise ValueError("url_invalid")
        return value

    @model_validator(mode="after")
    def _check_dates(self):
        if self.event_date < date.today():
            raise ValueError("event_date_past")
        if self.end_date is not None:
            if self.end_date < self.event_date:
                raise ValueError("end_date_before_start")
            if (self.end_date - self.event_date).days > 400:
                raise ValueError("end_date_too_far")
            if self.end_date == self.event_date:
                self.end_date = None  # wydarzenie jednodniowe
        return self


class UserEventOut(BaseModel):
    id: str
    title: str
    event_date: str
    end_date: Optional[str]
    time: Optional[str]
    location: str
    city: str
    lat: Optional[float]
    lon: Optional[float]
    discipline: str
    url: Optional[str]
    summary: str
    source_page: str = "user"
    first_seen: str
    added_by: str
    can_delete: bool = False


def _event_out(row: sqlite3.Row, viewer: Optional[sqlite3.Row]) -> UserEventOut:
    return UserEventOut(
        id=f"u-{row['id']}",
        title=row["title"],
        event_date=row["event_date"],
        end_date=row["end_date"],
        time=row["time"],
        location=row["location"],
        city=row["city"],
        lat=row["lat"],
        lon=row["lon"],
        discipline=row["discipline"],
        url=row["url"],
        summary=row["summary"],
        first_seen=row["created_at"],
        added_by=row["username"],
        can_delete=viewer is not None and (viewer["id"] == row["user_id"] or is_admin(viewer)),
    )


_SELECT = """
    SELECT user_events.*, users.username FROM user_events
    JOIN users ON users.id = user_events.user_id
"""


@router.get("/disciplines", response_model=list[str])
def list_disciplines() -> list[str]:
    return list(DISCIPLINES)


@router.get("/user-events", response_model=list[UserEventOut])
def list_user_events(viewer: Optional[sqlite3.Row] = Depends(current_user_optional)) -> list[UserEventOut]:
    """Nadchodzące i trwające wydarzenia dodane przez użytkowników (publiczne)."""
    today = date.today().isoformat()
    with db() as conn:
        rows = conn.execute(
            _SELECT + " WHERE COALESCE(user_events.end_date, user_events.event_date) >= ? ORDER BY event_date",
            (today,),
        ).fetchall()
    return [_event_out(row, viewer) for row in rows]


@router.post("/user-events", response_model=UserEventOut, status_code=status.HTTP_201_CREATED)
def create_user_event(body: UserEventIn, user: sqlite3.Row = Depends(current_user)) -> UserEventOut:
    recent = _created[user["id"]]
    while recent and recent[0] < time.monotonic() - 24 * 3600:
        recent.popleft()
    if len(recent) >= MAX_EVENTS_PER_DAY and not is_admin(user):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Osiągnięto dzienny limit dodanych wydarzeń.")

    city = clean_city_name(body.city)
    if not city:
        raise HTTPException(422, "Podaj nazwę miejscowości.")

    with db() as conn:
        init_geocode_cache(conn)
        with httpx.Client() as client:
            coords = get_coordinates(conn, city, client)
        if coords is None:
            raise HTTPException(
                422,
                f"Nie znaleziono miejscowości „{city}”. Sprawdź pisownię (np. „Olsztyn”, „Ruciane-Nida”).",
            )
        cursor = conn.execute(
            """
            INSERT INTO user_events (user_id, title, event_date, end_date, time, location, city,
                                     lat, lon, discipline, url, summary, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user["id"], body.title, body.event_date.isoformat(),
                body.end_date.isoformat() if body.end_date else None, body.time, body.location, city,
                coords[0], coords[1], body.discipline, body.url, body.summary, now().isoformat(timespec="seconds"),
            ),
        )
        row = conn.execute(_SELECT + " WHERE user_events.id = ?", (cursor.lastrowid,)).fetchone()
    recent.append(time.monotonic())
    return _event_out(row, user)


@router.delete("/user-events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_event(event_id: str, user: sqlite3.Row = Depends(current_user)) -> None:
    match = re.fullmatch(r"u-(\d+)", event_id)
    if not match:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nie ma takiego wydarzenia.")
    with db() as conn:
        row = conn.execute("SELECT user_id FROM user_events WHERE id = ?", (int(match.group(1)),)).fetchone()
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Nie ma takiego wydarzenia.")
        if row["user_id"] != user["id"] and not is_admin(user):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Możesz usuwać tylko własne wydarzenia.")
        conn.execute("DELETE FROM user_events WHERE id = ?", (int(match.group(1)),))
        conn.execute("DELETE FROM saved_events WHERE event_id = ?", (event_id,))
