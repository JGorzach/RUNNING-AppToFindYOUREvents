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
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator, model_validator

import author_mail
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

# etykiety powodów zgłoszeń (kopia z reports.REASONS – reports importuje ten moduł, więc nie odwrotnie)
REPORT_REASON_LABELS = {
    "broken_link": "Link nie działa",
    "wrong_link": "Link prowadzi do niewłaściwej strony",
    "personal_data": "Zawiera czyjeś dane osobowe",
    "wrong_info": "Błędne informacje (data, miejsce, opis)",
    "fake": "Spam lub nieprawdziwe wydarzenie",
    "other": "Inny problem",
}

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
        # data w przeszłości sprawdzana w endpointach: przy edycji trwającego wydarzenia start może już minąć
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
    can_edit: bool = False
    # ukryte po zgłoszeniach – widzi je tylko autor i administrator
    hidden: bool = False


def _can_manage(row: sqlite3.Row, viewer: Optional[sqlite3.Row]) -> bool:
    return viewer is not None and (viewer["id"] == row["user_id"] or is_admin(viewer))


def _event_out(row: sqlite3.Row, viewer: Optional[sqlite3.Row], hidden: bool = False) -> UserEventOut:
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
        can_delete=_can_manage(row, viewer),
        can_edit=_can_manage(row, viewer),
        hidden=hidden,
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
    """Nadchodzące i trwające wydarzenia dodane przez użytkowników (publiczne).

    Ukryte po zgłoszeniach widzi tylko ich autor i administrator (z oznaczeniem hidden)."""
    today = date.today().isoformat()
    with db() as conn:
        rows = conn.execute(
            _SELECT + " WHERE COALESCE(user_events.end_date, user_events.event_date) >= ? ORDER BY event_date",
            (today,),
        ).fetchall()
        hidden = {r["event_id"] for r in conn.execute("SELECT event_id FROM hidden_events")}
    admin = viewer is not None and is_admin(viewer)
    result = []
    for row in rows:
        is_hidden = f"u-{row['id']}" in hidden
        if is_hidden and not (admin or (viewer is not None and viewer["id"] == row["user_id"])):
            continue
        result.append(_event_out(row, viewer, is_hidden))
    return result


PAST_DATE_MESSAGE = "Data wydarzenia nie może być w przeszłości."

FIELD_LABELS = {
    "title": "nazwa", "event_date": "data", "end_date": "data zakończenia", "time": "godzina",
    "location": "miejsce", "city": "miejscowość", "discipline": "dyscyplina", "url": "link", "summary": "opis",
}


def _locate(conn: sqlite3.Connection, raw_city: str) -> tuple[str, tuple[float, float]]:
    city = clean_city_name(raw_city)
    if not city:
        raise HTTPException(422, "Podaj nazwę miejscowości.")
    init_geocode_cache(conn)
    with httpx.Client() as client:
        coords = get_coordinates(conn, city, client)
    if coords is None:
        raise HTTPException(
            422,
            f"Nie znaleziono miejscowości „{city}”. Sprawdź pisownię (np. „Olsztyn”, „Ruciane-Nida”).",
        )
    return city, coords


def _event_row(conn: sqlite3.Connection, event_id: str) -> sqlite3.Row:
    match = re.fullmatch(r"u-(\d+)", event_id)
    row = conn.execute(_SELECT + " WHERE user_events.id = ?", (int(match.group(1)),)).fetchone() if match else None
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nie ma takiego wydarzenia.")
    return row


@router.post("/user-events", response_model=UserEventOut, status_code=status.HTTP_201_CREATED)
def create_user_event(body: UserEventIn, user: sqlite3.Row = Depends(current_user)) -> UserEventOut:
    recent = _created[user["id"]]
    while recent and recent[0] < time.monotonic() - 24 * 3600:
        recent.popleft()
    if len(recent) >= MAX_EVENTS_PER_DAY and not is_admin(user):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Osiągnięto dzienny limit dodanych wydarzeń.")

    if body.event_date < date.today():
        raise HTTPException(422, PAST_DATE_MESSAGE)

    with db() as conn:
        city, coords = _locate(conn, body.city)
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


@router.put("/user-events/{event_id}", response_model=UserEventOut)
def update_user_event(event_id: str, body: UserEventIn, background: BackgroundTasks,
                      user: sqlite3.Row = Depends(current_user)) -> UserEventOut:
    """Edycja przez autora albo administratora.

    Ukryte wydarzenie zostaje ukryte – administrator dostaje informację, że autor je poprawił.
    Gdy poprawia administrator, autor dostaje maila z listą zmienionych pól."""
    with db() as conn:
        old = _event_row(conn, event_id)
        if not _can_manage(old, user):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Możesz edytować tylko własne wydarzenia.")
        new_date = body.event_date.isoformat()
        if new_date != old["event_date"] and body.event_date < date.today():
            raise HTTPException(422, PAST_DATE_MESSAGE)
        if (body.end_date or body.event_date) < date.today():
            raise HTTPException(422, "Wydarzenie z tą datą już się zakończyło – zmień datę.")

        if clean_city_name(body.city) == old["city"]:
            city, coords = old["city"], (old["lat"], old["lon"])
        else:
            city, coords = _locate(conn, body.city)
        new = {
            "title": body.title, "event_date": new_date,
            "end_date": body.end_date.isoformat() if body.end_date else None, "time": body.time,
            "location": body.location, "city": city, "discipline": body.discipline, "url": body.url,
            "summary": body.summary,
        }
        changes = [FIELD_LABELS[k] for k, v in new.items() if old[k] != v]
        if not changes:
            hidden = conn.execute("SELECT 1 FROM hidden_events WHERE event_id = ?", (event_id,)).fetchone()
            return _event_out(old, user, hidden is not None)

        conn.execute(
            """UPDATE user_events SET title = ?, event_date = ?, end_date = ?, time = ?, location = ?, city = ?,
                   discipline = ?, url = ?, summary = ?, lat = ?, lon = ?, updated_at = ?
               WHERE id = ?""",
            (*new.values(), coords[0], coords[1], now().isoformat(timespec="seconds"), old["id"]),
        )
        row = _event_row(conn, event_id)
        hidden = conn.execute("SELECT 1 FROM hidden_events WHERE event_id = ?", (event_id,)).fetchone() is not None
        author = conn.execute("SELECT email, username FROM users WHERE id = ?", (old["user_id"],)).fetchone()

    if user["id"] != old["user_id"]:
        background.add_task(author_mail.send_edited_by_admin, author["email"], author["username"], row["title"], changes)
    elif hidden:
        background.add_task(author_mail.send_admins_hidden_edited, row["title"], event_id, author["username"], changes)
    return _event_out(row, user, hidden)


@router.delete("/user-events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user_event(event_id: str, background: BackgroundTasks, user: sqlite3.Row = Depends(current_user)) -> None:
    with db() as conn:
        row = _event_row(conn, event_id)
        if not _can_manage(row, user):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Możesz usuwać tylko własne wydarzenia.")
        reasons = [r["reason"] for r in conn.execute(
            "SELECT reason FROM event_reports WHERE event_id = ? AND status = 'open'", (event_id,))]
        author = author_mail.event_author(conn, event_id)
        delete_event(conn, event_id)
    if user["id"] != row["user_id"]:  # usunął administrator – autor dostaje informację
        background.add_task(author_mail.send_deleted, author["email"], author["username"], row["title"],
                            [REPORT_REASON_LABELS.get(r, r) for r in reasons])


def delete_event(conn: sqlite3.Connection, event_id: str) -> None:
    """Usuwa wydarzenie użytkownika razem z zapisami, ukryciem i otwartymi zgłoszeniami (zamknięte jako przyjęte)."""
    conn.execute("DELETE FROM user_events WHERE id = ?", (int(event_id[2:]),))
    conn.execute("DELETE FROM saved_events WHERE event_id = ?", (event_id,))
    conn.execute("DELETE FROM hidden_events WHERE event_id = ?", (event_id,))
    conn.execute(
        "UPDATE event_reports SET status = 'accepted', resolved_at = ? WHERE event_id = ? AND status = 'open'",
        (now().isoformat(timespec="seconds"), event_id),
    )
