"""Baza kont (SQLite): schemat, migracje i połączenia."""

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("USERS_DB_PATH", os.path.join(BASE_DIR, "users.db"))


def now() -> datetime:
    return datetime.now(timezone.utc)


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS saved_events (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                event_id TEXT NOT NULL,
                saved_at TEXT NOT NULL,
                PRIMARY KEY (user_id, event_id)
            );
            CREATE TABLE IF NOT EXISTS email_verifications (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS password_resets (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                event_date TEXT NOT NULL,
                end_date TEXT,
                time TEXT,
                location TEXT NOT NULL,
                city TEXT NOT NULL,
                lat REAL,
                lon REAL,
                discipline TEXT NOT NULL,
                url TEXT,
                summary TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            -- zgłoszenia problemów z wydarzeniami (zły link, dane osobowe, ...)
            CREATE TABLE IF NOT EXISTS event_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL,
                event_title TEXT NOT NULL,
                event_url TEXT,
                reason TEXT NOT NULL,
                details TEXT,
                reporter_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                reporter_key TEXT NOT NULL,   -- "u:<id>" albo "ip:<hash>" (bez jawnego IP)
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',   -- open / accepted / dismissed
                resolved_at TEXT
            );
            -- wydarzenia ukryte (automatycznie po zgłoszeniach albo przez administratora);
            -- dotyczy też wydarzeń ze scrapera – ich id (event_key) jest stałe między scrapowaniami
            CREATE TABLE IF NOT EXISTS hidden_events (
                event_id TEXT PRIMARY KEY,
                auto INTEGER NOT NULL,        -- 1 = ukryte automatycznie, czeka na decyzję administratora
                hidden_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_reports_event ON event_reports(event_id, status);
            CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
            CREATE INDEX IF NOT EXISTS idx_user_events_date ON user_events(event_date);
            """
        )
        # migracja: nazwy użytkowników (starsze konta dostają tymczasową nazwę "uzytkownikN")
        if "username" not in _columns(conn, "users"):
            conn.execute("ALTER TABLE users ADD COLUMN username TEXT")
            conn.execute("UPDATE users SET username = 'uzytkownik' || id WHERE username IS NULL")
        # migracja: potwierdzanie adresu e-mail; konta sprzed tej zmiany uznajemy za potwierdzone
        if "email_verified" not in _columns(conn, "users"):
            conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE users SET email_verified = 1")
        # migracja: data ostatniej edycji wydarzenia użytkownika
        if "updated_at" not in _columns(conn, "user_events"):
            conn.execute("ALTER TABLE user_events ADD COLUMN updated_at TEXT")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users(username COLLATE NOCASE)"
        )


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
