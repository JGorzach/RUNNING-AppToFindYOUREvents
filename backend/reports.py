"""Zgłaszanie problemów z wydarzeniami i moderacja.

Zgłosić może każdy (także niezalogowany – np. osoba, której dane ktoś opublikował).
Wydarzenie znika ze strony do decyzji administratora, gdy:
  - zalogowany użytkownik zgłosi dane osobowe (RODO: lepiej ukryć za wcześnie niż za późno),
  - albo zgłosi je AUTO_HIDE_REPORTERS różnych zalogowanych użytkowników (dowolny powód).
Zgłoszenia anonimowe nigdy nie ukrywają same – trafiają tylko do administratora,
bo inaczej każdy mógłby jednym kliknięciem schować dowolne wydarzenie.
Administratorzy (ADMIN_EMAILS) dostają maila o każdym zgłoszeniu, autor wydarzenia – gdy zostanie ono
ukryte, przywrócone albo usunięte (bez danych zgłaszających i treści zgłoszeń).
"""

import hashlib
import re
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator

import author_mail
import scraped_events
from user_events import REPORT_REASON_LABELS, delete_event
from auth import ADMIN_EMAILS, APP_BASE_URL, _rate_limited, current_user, current_user_optional, is_admin
from db import db, now
from mailer import send_email

REASONS = REPORT_REASON_LABELS
Reason = Literal["broken_link", "wrong_link", "personal_data", "wrong_info", "fake", "other"]

AUTO_HIDE_REPORTERS = 3
ANON_LIMIT, ANON_WINDOW = 5, 3600          # zgłoszeń z jednego IP na godzinę
USER_LIMIT, USER_WINDOW = 20, 24 * 3600    # zgłoszeń jednego użytkownika na dobę
_report_times: dict[str, deque[float]] = defaultdict(deque)
# sól do hashowania IP – w bazie nie zapisujemy jawnych adresów (po restarcie serwera sól jest nowa)
_IP_SALT = secrets.token_bytes(16)

router = APIRouter(prefix="/api")


class ReportIn(BaseModel):
    event_id: str = Field(min_length=1, max_length=128)
    reason: Reason
    details: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("details")
    @classmethod
    def _strip(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip()
        return value or None


class ReportOut(BaseModel):
    hidden: bool


def hidden_ids(conn: sqlite3.Connection) -> set[str]:
    return {row["event_id"] for row in conn.execute("SELECT event_id FROM hidden_events")}


def _lookup_event(conn: sqlite3.Connection, event_id: str) -> Optional[tuple[str, Optional[str]]]:
    """(tytuł, link) wydarzenia albo None, jeśli nie istnieje."""
    match = re.fullmatch(r"u-(\d+)", event_id)
    if match:
        row = conn.execute("SELECT title, url FROM user_events WHERE id = ?", (int(match.group(1)),)).fetchone()
        return (row["title"], row["url"]) if row else None
    event = scraped_events.find(event_id)
    return (event.get("title") or "(bez tytułu)", event.get("url")) if event else None


def _notify_admins(title: str, event_id: str, url: Optional[str], reason: str, details: Optional[str],
                   reporter: str, hidden: bool) -> None:
    subject = f"{'[PILNE] ' if reason == 'personal_data' else ''}Zgłoszenie wydarzenia: {title}"[:150]
    body = (
        f"Wydarzenie: {title} ({event_id})\n"
        f"Link wydarzenia: {url or 'brak'}\n"
        f"Powód: {REASONS[reason]}\n"
        f"Opis: {details or '—'}\n"
        f"Zgłaszający: {reporter}\n\n"
        + ("Wydarzenie zostało automatycznie UKRYTE do Twojej decyzji.\n" if hidden else "")
        + f"Zgłoszenia przejrzysz na stronie (zaloguj się, przycisk „Zgłoszenia”): {APP_BASE_URL}\n"
    )
    for admin in ADMIN_EMAILS:
        send_email(admin, subject, body)


@router.post("/reports", response_model=ReportOut, status_code=status.HTTP_201_CREATED)
def create_report(body: ReportIn, request: Request, background: BackgroundTasks,
                  user: Optional[sqlite3.Row] = Depends(current_user_optional)) -> ReportOut:
    if body.reason == "other" and not body.details:
        raise HTTPException(422, "Opisz problem w kilku słowach.")

    if user is not None:
        key = f"u:{user['id']}"
        limited = _rate_limited(_report_times, key, USER_LIMIT, USER_WINDOW)
    else:
        ip = request.client.host if request.client else "unknown"
        key = "ip:" + hashlib.sha256(_IP_SALT + ip.encode()).hexdigest()[:32]
        limited = _rate_limited(_report_times, key, ANON_LIMIT, ANON_WINDOW)
    if limited:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Za dużo zgłoszeń. Spróbuj później.")

    with db() as conn:
        found = _lookup_event(conn, body.event_id)
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Nie ma takiego wydarzenia.")
        title, url = found
        duplicate = conn.execute(
            "SELECT 1 FROM event_reports WHERE event_id = ? AND reporter_key = ? AND reason = ? AND status = 'open'",
            (body.event_id, key, body.reason),
        ).fetchone()
        already_hidden = body.event_id in hidden_ids(conn)
        if duplicate:
            return ReportOut(hidden=already_hidden)  # nie dublujemy zgłoszeń ani maili

        conn.execute(
            """
            INSERT INTO event_reports (event_id, event_title, event_url, reason, details,
                                       reporter_user_id, reporter_key, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (body.event_id, title, url, body.reason, body.details, user["id"] if user else None, key,
             now().isoformat(timespec="seconds")),
        )
        _report_times[key].append(time.monotonic())

        hide = False
        if user is not None and not already_hidden:
            reporters = conn.execute(
                """SELECT COUNT(DISTINCT reporter_user_id) FROM event_reports
                   WHERE event_id = ? AND status = 'open' AND reporter_user_id IS NOT NULL""",
                (body.event_id,),
            ).fetchone()[0]
            hide = body.reason == "personal_data" or reporters >= AUTO_HIDE_REPORTERS or is_admin(user)
            if hide:
                conn.execute(
                    "INSERT OR IGNORE INTO hidden_events (event_id, auto, hidden_at) VALUES (?, 1, ?)",
                    (body.event_id, now().isoformat(timespec="seconds")),
                )
                author = author_mail.event_author(conn, body.event_id)
                if author is not None and author["id"] != user["id"]:
                    reasons = [REASONS[r["reason"]] for r in conn.execute(
                        "SELECT reason FROM event_reports WHERE event_id = ? AND status = 'open'", (body.event_id,))]
                    background.add_task(author_mail.send_hidden, author["email"], author["username"], title,
                                        reasons, True)

    reporter = user["username"] if user else "niezalogowany"
    background.add_task(_notify_admins, title, body.event_id, url, body.reason, body.details, reporter, hide)
    return ReportOut(hidden=already_hidden or hide)


# --- MODERACJA (tylko administratorzy) ---
def admin_user(user: sqlite3.Row = Depends(current_user)) -> sqlite3.Row:
    if not is_admin(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Tylko dla administratora.")
    return user


class ReportItem(BaseModel):
    reason: str
    reason_label: str
    details: Optional[str]
    reporter: str
    created_at: str


class ReportedEvent(BaseModel):
    event_id: str
    title: str
    url: Optional[str]
    added_by: Optional[str]   # autor, jeśli wydarzenie dodał użytkownik
    hidden: bool
    exists: bool
    reports: list[ReportItem]


@router.get("/admin/reports", response_model=list[ReportedEvent])
def list_reports(_: sqlite3.Row = Depends(admin_user)) -> list[ReportedEvent]:
    """Wydarzenia z otwartymi zgłoszeniami oraz wszystkie ukryte (do przywrócenia)."""
    with db() as conn:
        rows = conn.execute(
            """
            SELECT r.*, u.username FROM event_reports r
            LEFT JOIN users u ON u.id = r.reporter_user_id
            WHERE r.status = 'open' ORDER BY r.created_at DESC
            """
        ).fetchall()
        hidden = hidden_ids(conn)
        events: dict[str, ReportedEvent] = {}
        for row in rows:
            item = events.get(row["event_id"])
            if item is None:
                item = events[row["event_id"]] = ReportedEvent(
                    event_id=row["event_id"], title=row["event_title"], url=row["event_url"], added_by=None,
                    hidden=row["event_id"] in hidden, exists=True, reports=[],
                )
            item.reports.append(ReportItem(
                reason=row["reason"], reason_label=REASONS.get(row["reason"], row["reason"]),
                details=row["details"], reporter=row["username"] or "niezalogowany", created_at=row["created_at"],
            ))
        for event_id in hidden - events.keys():
            last = conn.execute(
                "SELECT event_title, event_url FROM event_reports WHERE event_id = ? ORDER BY id DESC LIMIT 1",
                (event_id,),
            ).fetchone()
            events[event_id] = ReportedEvent(
                event_id=event_id, title=last["event_title"] if last else event_id,
                url=last["event_url"] if last else None, added_by=None, hidden=True, exists=True, reports=[],
            )
        for item in events.values():
            match = re.fullmatch(r"u-(\d+)", item.event_id)
            if match:
                row = conn.execute(
                    """SELECT e.title, e.url, u.username FROM user_events e JOIN users u ON u.id = e.user_id
                       WHERE e.id = ?""",
                    (int(match.group(1)),),
                ).fetchone()
                item.exists = row is not None
                if row:
                    item.title, item.url, item.added_by = row["title"], row["url"], row["username"]
            else:
                item.exists = scraped_events.find(item.event_id) is not None
    # najpierw dane osobowe i ukryte automatycznie – to wymaga najszybszej reakcji
    return sorted(
        events.values(),
        key=lambda e: (not any(r.reason == "personal_data" for r in e.reports), not e.reports, e.title.lower()),
    )


class ResolveIn(BaseModel):
    action: Literal["dismiss", "hide", "delete"]
    # wiadomość do autora (tylko wydarzenia użytkowników), dołączana do maila
    note: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("note")
    @classmethod
    def _strip(cls, value: Optional[str]) -> Optional[str]:
        value = (value or "").strip()
        return value or None


@router.post("/admin/reports/{event_id}/resolve", status_code=status.HTTP_204_NO_CONTENT)
def resolve(event_id: str, body: ResolveIn, background: BackgroundTasks,
            admin: sqlite3.Row = Depends(admin_user)) -> None:
    """dismiss – zgłoszenia bezzasadne, wydarzenie wraca na stronę;
    hide – wydarzenie zostaje ukryte na stałe; delete – usuwa wydarzenie dodane przez użytkownika.
    Autor wydarzenia użytkownika dostaje maila, jeśli decyzja zmienia to, co widzą inni."""
    stamp = now().isoformat(timespec="seconds")
    with db() as conn:
        author = author_mail.event_author(conn, event_id)
        was_hidden = event_id in hidden_ids(conn)
        reasons = [REASONS[r["reason"]] for r in conn.execute(
            "SELECT reason FROM event_reports WHERE event_id = ? AND status = 'open'", (event_id,))]
        if body.action == "dismiss":
            conn.execute("DELETE FROM hidden_events WHERE event_id = ?", (event_id,))
            new_status = "dismissed"
        elif body.action == "hide":
            conn.execute(
                """INSERT INTO hidden_events (event_id, auto, hidden_at) VALUES (?, 0, ?)
                   ON CONFLICT(event_id) DO UPDATE SET auto = 0""",
                (event_id, stamp),
            )
            new_status = "accepted"
        else:
            if author is None:
                raise HTTPException(422, "Usunąć można tylko istniejące wydarzenie dodane przez użytkownika. Ukryj je.")
            delete_event(conn, event_id)
            new_status = "accepted"
        conn.execute(
            "UPDATE event_reports SET status = ?, resolved_at = ? WHERE event_id = ? AND status = 'open'",
            (new_status, stamp, event_id),
        )

    if author is None or author["id"] == admin["id"]:
        return
    args = (author["email"], author["username"], author["title"])
    if body.action == "dismiss" and was_hidden:
        background.add_task(author_mail.send_restored, *args, body.note)
    elif body.action == "hide":
        background.add_task(author_mail.send_hidden, *args, reasons, False, body.note)
    elif body.action == "delete":
        background.add_task(author_mail.send_deleted, *args, reasons, body.note)
