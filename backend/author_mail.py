"""Maile do autorów wydarzeń dodanych przez użytkowników (ukrycie, usunięcie, zmiany administratora).

Nie zdradzamy, kto zgłosił wydarzenie, ani treści zgłoszeń (mogą zawierać dane zgłaszającego) –
autor dostaje tylko powód z listy i ewentualną wiadomość od administratora.
"""

import re
import sqlite3
from typing import Iterable, Optional

from auth import ADMIN_EMAILS, APP_BASE_URL
from mailer import send_email

FOOTER = f"\n\nTwoje wydarzenia znajdziesz na {APP_BASE_URL}\n\nTo wiadomość automatyczna z serwisu RUN.ING."


def event_author(conn: sqlite3.Connection, event_id: str) -> Optional[sqlite3.Row]:
    """Autor wydarzenia użytkownika (email, username, id) albo None dla wydarzeń ze scrapera."""
    match = re.fullmatch(r"u-(\d+)", event_id)
    if not match:
        return None
    return conn.execute(
        """SELECT users.id, users.email, users.username, user_events.title FROM user_events
           JOIN users ON users.id = user_events.user_id WHERE user_events.id = ?""",
        (int(match.group(1)),),
    ).fetchone()


def _reasons_text(reasons: Iterable[str]) -> str:
    unique = list(dict.fromkeys(reasons))
    return ", ".join(unique) if unique else "decyzja administratora"


def _note_text(note: Optional[str]) -> str:
    return f"\n\nWiadomość od administratora:\n{note}" if note else ""


def send_hidden(email: str, username: str, title: str, reasons: Iterable[str], automatic: bool,
                note: Optional[str] = None) -> None:
    if automatic:
        body = (
            f"Cześć {username},\n\nTwoje wydarzenie „{title}” zostało zgłoszone przez innych użytkowników "
            f"i jest tymczasowo ukryte do czasu sprawdzenia przez administratora.\n\n"
            f"Powód zgłoszenia: {_reasons_text(reasons)}\n\n"
            "Jeśli coś jest do poprawienia, możesz od razu edytować wydarzenie (ikona ołówka na karcie) – "
            "administrator dostanie informację o zmianie i sprawdzi je ponownie."
        )
    else:
        body = (
            f"Cześć {username},\n\nadministrator ukrył Twoje wydarzenie „{title}”.\n\n"
            f"Powód: {_reasons_text(reasons)}{_note_text(note)}\n\n"
            "Wydarzenie widzisz tylko Ty. Jeśli je poprawisz (ikona ołówka na karcie), "
            "administrator dostanie informację o zmianie."
        )
    send_email(email, f"Twoje wydarzenie zostało ukryte: {title}"[:150], body + FOOTER)


def send_restored(email: str, username: str, title: str, note: Optional[str] = None) -> None:
    body = (
        f"Cześć {username},\n\nadministrator sprawdził zgłoszenia dotyczące wydarzenia „{title}” "
        f"i przywrócił je na stronę.{_note_text(note)}"
    )
    send_email(email, f"Twoje wydarzenie jest znowu widoczne: {title}"[:150], body + FOOTER)


def send_deleted(email: str, username: str, title: str, reasons: Iterable[str], note: Optional[str] = None) -> None:
    body = (
        f"Cześć {username},\n\nadministrator usunął Twoje wydarzenie „{title}”.\n\n"
        f"Powód: {_reasons_text(reasons)}{_note_text(note)}\n\n"
        "Jeśli to pomyłka albo chcesz dodać wydarzenie ponownie z poprawionymi danymi, możesz to zrobić na stronie."
    )
    send_email(email, f"Twoje wydarzenie zostało usunięte: {title}"[:150], body + FOOTER)


def send_edited_by_admin(email: str, username: str, title: str, changes: list[str]) -> None:
    body = (
        f"Cześć {username},\n\nadministrator poprawił Twoje wydarzenie „{title}”.\n\n"
        "Zmienione pola:\n" + "\n".join(f"  - {c}" for c in changes)
    )
    send_email(email, f"Administrator poprawił Twoje wydarzenie: {title}"[:150], body + FOOTER)


def send_admins_hidden_edited(title: str, event_id: str, username: str, changes: list[str]) -> None:
    """Autor poprawił ukryte wydarzenie – administrator powinien je sprawdzić ponownie."""
    body = (
        f"Autor {username} poprawił ukryte wydarzenie „{title}” ({event_id}).\n\n"
        "Zmienione pola:\n" + "\n".join(f"  - {c}" for c in changes) + "\n\n"
        f"Sprawdź je w panelu „Zgłoszenia”: {APP_BASE_URL}\n"
    )
    for admin in ADMIN_EMAILS:
        send_email(admin, f"Poprawione ukryte wydarzenie: {title}"[:150], body)
