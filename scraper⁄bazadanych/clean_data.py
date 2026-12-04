"""Jednorazowe (lub okresowe) czyszczenie zapisanych wydarzeń, bez scrapowania i bez LLM.

Kroki:
  1. kopia zapasowa bazy (wydarzenia.db.bak),
  2. migracja schematu (city, lat, lon, end_date),
  3. normalizacja dyscyplin ("Biegi", "biegi" -> "bieganie", "piłka siatkowa" -> "siatkówka"),
  4. scalenie duplikatów (ten sam URL + data + dyscyplina albo ten sam tytuł + data),
  5. uzupełnienie end_date z opisów i lokalizacji (city/lat/lon),
  6. eksport do wydarzenia_sportowe.json (bez zakończonych wydarzeń).

Użycie:
    python clean_data.py            # wykonaj
    python clean_data.py --dry-run  # tylko pokaż, co by się zmieniło
"""

import re
import shutil
import sqlite3
import sys

from event_dates import backfill_end_dates
from geocoding import backfill_event_locations, normalize
from scraper import DB_PATH, OUTPUT_JSON, export_db_to_json, init_db, normalize_db_disciplines

# kolumny, które przy scalaniu duplikatów uzupełniamy z innych kopii, jeśli zwycięzca ich nie ma
MERGEABLE_COLUMNS = ("event_date", "end_date", "time", "location", "city", "lat", "lon", "url")


def _title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", normalize(title or "")).strip()


def _completeness(row: sqlite3.Row) -> tuple[int, int]:
    filled = sum(row[col] is not None for col in MERGEABLE_COLUMNS)
    return filled, len(row["summary"] or "")


def find_duplicate_groups(conn: sqlite3.Connection) -> list[list[sqlite3.Row]]:
    rows = conn.execute("SELECT * FROM events WHERE event_date IS NOT NULL").fetchall()

    # union-find po dwóch kluczach
    parent = {row["event_key"]: row["event_key"] for row in rows}

    def find(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    first_by_key: dict[tuple, str] = {}
    for row in rows:
        keys = [("title", _title_key(row["title"]), row["event_date"])]
        if row["url"]:
            keys.append(("url", row["url"].rstrip("/"), row["event_date"], row["discipline"]))
        for key in keys:
            if key in first_by_key:
                parent[find(row["event_key"])] = find(first_by_key[key])
            else:
                first_by_key[key] = row["event_key"]

    groups: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        groups.setdefault(find(row["event_key"]), []).append(row)
    return [group for group in groups.values() if len(group) > 1]


def merge_duplicates(conn: sqlite3.Connection, dry_run: bool) -> int:
    removed = 0
    for group in find_duplicate_groups(conn):
        group.sort(key=_completeness, reverse=True)
        keep, others = group[0], group[1:]
        print(f"  [DUPLIKAT] zostaje: {keep['title']}  ({keep['event_date']})")
        for other in others:
            print(f"             usuwam: {other['title']}")
        if dry_run:
            removed += len(others)
            continue

        updates = {}
        for col in MERGEABLE_COLUMNS:
            if keep[col] is None:
                value = next((o[col] for o in others if o[col] is not None), None)
                if value is not None:
                    updates[col] = value
        longest_summary = max((o["summary"] or "" for o in group), key=len)
        if len(longest_summary) > len(keep["summary"] or ""):
            updates["summary"] = longest_summary
        first_seen = min(o["first_seen"] for o in group)
        if first_seen != keep["first_seen"]:
            updates["first_seen"] = first_seen

        if updates:
            assignments = ", ".join(f"{col} = ?" for col in updates)
            conn.execute(
                f"UPDATE events SET {assignments} WHERE event_key = ?",
                (*updates.values(), keep["event_key"]),
            )
        conn.executemany("DELETE FROM events WHERE event_key = ?", [(o["event_key"],) for o in others])
        removed += len(others)
    if not dry_run:
        conn.commit()
    return removed


def main(dry_run: bool) -> None:
    if not dry_run:
        backup = DB_PATH + ".bak"
        shutil.copy2(DB_PATH, backup)
        print(f"Kopia zapasowa bazy: {backup}")

    conn = init_db(DB_PATH)  # migracja schematu
    try:
        before = conn.execute("SELECT count(*) FROM events").fetchone()[0]

        if dry_run:
            # normalizacja na kopii w pamięci, żeby niczego nie zapisać
            memory = sqlite3.connect(":memory:")
            memory.row_factory = sqlite3.Row
            conn.backup(memory)
            conn.close()
            conn = memory

        changes = normalize_db_disciplines(conn)
        print("Dyscypliny:", ", ".join(f"{old!r} -> {new!r}" for old, new in changes.items()) or "bez zmian")

        removed = merge_duplicates(conn, dry_run)
        print(f"Duplikaty do usunięcia: {removed}")

        if dry_run:
            print("Tryb --dry-run: nic nie zapisano.")
            return

        print(f"Uzupełniono end_date: {backfill_end_dates(conn)}")
        print(f"Uzupełniono współrzędne: {backfill_event_locations(conn)}")
        missing = conn.execute("SELECT count(*) FROM events WHERE lat IS NULL").fetchone()[0]
        exported = export_db_to_json(conn, OUTPUT_JSON)
        print(
            f"Wydarzeń w bazie: {before} -> {before - removed}, bez współrzędnych: {missing}, "
            f"wyeksportowano (bez zakończonych): {exported} do {OUTPUT_JSON}"
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
