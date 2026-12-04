"""Daty wydarzeń wielodniowych: walidacja end_date i odczyt zakresu dat z tekstu.

Przykłady rozpoznawanych zakresów (rok opcjonalny, wtedy brany z event_date):
  "w dniach 12-13 grudnia 2026", "od 5 do 27 grudnia", "17–20 grudnia 2026 roku",
  "30 listopada - 2 grudnia", "05.12-27.12.2026"
"""

import re
import sqlite3
from datetime import date
from typing import Optional

MAX_EVENT_DAYS = 400  # dłuższe "wydarzenia" to raczej błąd odczytu

_MONTHS = {
    "stycznia": 1, "lutego": 2, "marca": 3, "kwietnia": 4, "maja": 5, "czerwca": 6,
    "lipca": 7, "sierpnia": 8, "wrzesnia": 9, "września": 9, "pazdziernika": 10,
    "października": 10, "listopada": 11, "grudnia": 12,
}
_MONTH_RE = "(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + ")"
_SEP = r"\s*(?:-|–|—|do)\s*"
_YEAR = r"(?:\s+(\d{4}))?"

# 30 listopada - 2 grudnia [2026]
_CROSS_MONTH_RE = re.compile(rf"(\d{{1,2}})\s+{_MONTH_RE}{_SEP}(\d{{1,2}})\s+{_MONTH_RE}{_YEAR}", re.IGNORECASE)
# [od] 5 - 27 grudnia [2026]
_SAME_MONTH_RE = re.compile(rf"(?<!\d)(\d{{1,2}}){_SEP}(\d{{1,2}})\s+{_MONTH_RE}{_YEAR}", re.IGNORECASE)
# 05.12[.2026] - 27.12.2026
_NUMERIC_RE = re.compile(
    r"(?<!\d)(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?\s*[-–—]\s*(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)"
)


def parse_iso_date(value: Optional[str]) -> Optional[date]:
    if not value or not isinstance(value, str):
        return None
    match = re.search(r"\d{4}-\d{2}-\d{2}", value)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(0))
    except ValueError:
        return None


def validate_end_date(event_date: Optional[str], end_date: Optional[str]) -> Optional[str]:
    """Zwraca end_date (YYYY-MM-DD) tylko gdy jest późniejsza niż event_date i w rozsądnym zakresie."""
    start = parse_iso_date(event_date)
    end = parse_iso_date(end_date)
    if not start or not end:
        return None
    if end <= start or (end - start).days > MAX_EVENT_DAYS:
        return None
    return end.isoformat()


def _safe_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _candidate_ranges(text: str, default_year: int) -> list[tuple[date, date]]:
    ranges: list[tuple[date, date]] = []

    for m in _CROSS_MONTH_RE.finditer(text):
        d1, m1, d2, m2, year = m.groups()
        y2 = int(year) if year else default_year
        mon1, mon2 = _MONTHS[m1.lower()], _MONTHS[m2.lower()]
        y1 = y2 - 1 if mon1 > mon2 else y2
        start, end = _safe_date(y1, mon1, int(d1)), _safe_date(y2, mon2, int(d2))
        if start and end:
            ranges.append((start, end))

    for m in _SAME_MONTH_RE.finditer(text):
        d1, d2, mon, year = m.groups()
        y = int(year) if year else default_year
        start, end = _safe_date(y, _MONTHS[mon.lower()], int(d1)), _safe_date(y, _MONTHS[mon.lower()], int(d2))
        if start and end:
            ranges.append((start, end))

    for m in _NUMERIC_RE.finditer(text):
        d1, m1, y1, d2, m2, y2 = m.groups()
        start = _safe_date(int(y1 or y2), int(m1), int(d1))
        end = _safe_date(int(y2), int(m2), int(d2))
        if start and end:
            ranges.append((start, end))

    return ranges


def infer_end_date(event_date: Optional[str], *texts: Optional[str]) -> Optional[str]:
    """Szuka w tekstach zakresu dat OBEJMUJĄCEGO event_date i zwraca jego koniec.

    event_date musi leżeć w zakresie (bywa początkiem albo dniem w trakcie trwającej ligi),
    co chroni przed pomyłkami typu "zapisy 1-15 listopada" przy biegu 20 grudnia.
    """
    start = parse_iso_date(event_date)
    if not start:
        return None
    for text in texts:
        if not text:
            continue
        for range_start, range_end in _candidate_ranges(text, start.year):
            if range_start <= start < range_end and (range_end - range_start).days <= MAX_EVENT_DAYS:
                valid = validate_end_date(start.isoformat(), range_end.isoformat())
                if valid:
                    return valid
    return None


def backfill_end_dates(conn: sqlite3.Connection) -> int:
    """Uzupełnia end_date z tytułu/opisu dla wydarzeń, które jej nie mają. Zwraca liczbę uzupełnionych."""
    rows = conn.execute(
        "SELECT event_key, event_date, title, summary FROM events "
        "WHERE end_date IS NULL AND event_date IS NOT NULL"
    ).fetchall()
    updated = 0
    for event_key, event_date, title, summary in rows:
        end_date = infer_end_date(event_date, summary, title)
        if end_date:
            conn.execute("UPDATE events SET end_date = ? WHERE event_key = ?", (end_date, event_key))
            updated += 1
    conn.commit()
    return updated
