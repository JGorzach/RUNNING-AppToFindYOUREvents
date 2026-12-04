"""Konta: rejestracja, logowanie (e-mail lub nazwa użytkownika), sesje, reset hasła."""

import hashlib
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from datetime import timedelta
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field, field_validator

from db import db, now
from mailer import send_email

SESSION_COOKIE = "session"
SESSION_DAYS = 30
# Na produkcji (HTTPS) ustaw COOKIE_SECURE=1, żeby ciasteczko szło tylko szyfrowanym połączeniem.
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "0") == "1"
# Adres strony, na który prowadzi link z maila resetującego hasło.
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:5173").rstrip("/")
# Konta z tych adresów mogą usuwać dowolne wydarzenia dodane przez użytkowników (moderacja).
ADMIN_EMAILS = {e.strip().lower() for e in os.getenv("ADMIN_EMAILS", "").split(",") if e.strip()}

PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128
USERNAME_RE = re.compile(r"^[\w.-]{3,30}$")  # litery (także polskie), cyfry, _ . -
LOGIN_MAX_FAILURES = 10           # nieudanych prób ...
LOGIN_FAILURE_WINDOW = 15 * 60    # ... w ciągu 15 minut na jeden login
RESET_TOKEN_MINUTES = 60
RESET_MAX_REQUESTS = 3            # maili resetujących ...
RESET_REQUEST_WINDOW = 60 * 60    # ... na godzinę na jeden adres

password_hasher = PasswordHasher()
# hash do porównania, gdy konto nie istnieje – czas odpowiedzi nie zdradza, czy konto jest w bazie
_DUMMY_HASH = password_hasher.hash("dummy-password-for-timing")
_login_failures: dict[str, deque[float]] = defaultdict(deque)
_reset_requests: dict[str, deque[float]] = defaultdict(deque)

router = APIRouter(prefix="/api/auth")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _rate_limited(store: dict[str, deque[float]], key: str, limit: int, window: int) -> bool:
    attempts = store[key]
    cutoff = time.monotonic() - window
    while attempts and attempts[0] < cutoff:
        attempts.popleft()
    return len(attempts) >= limit


# --- MODELE ---
class PasswordField(BaseModel):
    password: str = Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)


class RegisterRequest(PasswordField):
    email: EmailStr
    username: str

    @field_validator("username")
    @classmethod
    def _check_username(cls, value: str) -> str:
        value = value.strip()
        if not USERNAME_RE.fullmatch(value):
            raise ValueError("username_invalid")
        return value


class LoginRequest(BaseModel):
    login: str = Field(min_length=1, max_length=254)  # e-mail albo nazwa użytkownika
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)


class ResetRequest(BaseModel):
    email: EmailStr


class ResetConfirm(PasswordField):
    token: str = Field(min_length=10, max_length=200)


class UserOut(BaseModel):
    username: str
    is_admin: bool = False


def _user_out(row: sqlite3.Row) -> UserOut:
    return UserOut(username=row["username"], is_admin=row["email"].lower() in ADMIN_EMAILS)


# --- SESJE ---
def start_session(response: Response, user_id: int) -> None:
    token = secrets.token_urlsafe(32)
    expires = now() + timedelta(days=SESSION_DAYS)
    with db() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now().isoformat(),))
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (hash_token(token), user_id, expires.isoformat()),
        )
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=COOKIE_SECURE,
        path="/",
    )


def current_user_optional(request: Request) -> Optional[sqlite3.Row]:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    with db() as conn:
        return conn.execute(
            """
            SELECT users.id, users.email, users.username FROM sessions
            JOIN users ON users.id = sessions.user_id
            WHERE sessions.token_hash = ? AND sessions.expires_at > ?
            """,
            (hash_token(token), now().isoformat()),
        ).fetchone()


def current_user(user: Optional[sqlite3.Row] = Depends(current_user_optional)) -> sqlite3.Row:
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Musisz być zalogowany.")
    return user


def is_admin(user: sqlite3.Row) -> bool:
    return user["email"].lower() in ADMIN_EMAILS


# --- REJESTRACJA / LOGOWANIE ---
@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, response: Response) -> UserOut:
    email = body.email.lower()
    password_hash = password_hasher.hash(body.password)
    with db() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username = ? COLLATE NOCASE", (body.username,)).fetchone():
            raise HTTPException(status.HTTP_409_CONFLICT, "Ta nazwa użytkownika jest już zajęta.")
        try:
            cursor = conn.execute(
                "INSERT INTO users (email, username, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (email, body.username, password_hash, now().isoformat()),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status.HTTP_409_CONFLICT, "Konto z tym adresem e-mail już istnieje.")
        user_id = cursor.lastrowid
    start_session(response, user_id)
    return UserOut(username=body.username, is_admin=email in ADMIN_EMAILS)


@router.post("/login", response_model=UserOut)
def login(body: LoginRequest, response: Response) -> UserOut:
    identifier = body.login.strip().lower()
    if _rate_limited(_login_failures, identifier, LOGIN_MAX_FAILURES, LOGIN_FAILURE_WINDOW):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Zbyt wiele nieudanych prób. Spróbuj za kilkanaście minut."
        )
    column = "email" if "@" in identifier else "username"
    with db() as conn:
        user = conn.execute(
            f"SELECT id, email, username, password_hash FROM users WHERE {column} = ? COLLATE NOCASE",
            (identifier,),
        ).fetchone()

    try:
        password_hasher.verify(user["password_hash"] if user else _DUMMY_HASH, body.password)
        ok = user is not None
    except (VerifyMismatchError, InvalidHashError):
        ok = False

    if not ok:
        _login_failures[identifier].append(time.monotonic())
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Nieprawidłowy login lub hasło.")

    _login_failures.pop(identifier, None)
    if password_hasher.check_needs_rehash(user["password_hash"]):
        with db() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (password_hasher.hash(body.password), user["id"]),
            )
    start_session(response, user["id"])
    return _user_out(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, response: Response) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with db() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/me", response_model=Optional[UserOut])
def me(user: Optional[sqlite3.Row] = Depends(current_user_optional)) -> Optional[UserOut]:
    return _user_out(user) if user else None


# --- RESET HASŁA ---
@router.post("/password-reset/request", status_code=status.HTTP_204_NO_CONTENT)
def request_password_reset(body: ResetRequest, background: BackgroundTasks) -> None:
    """Zawsze odpowiada 204 – nie zdradza, czy konto z tym adresem istnieje."""
    email = body.email.lower()
    if _rate_limited(_reset_requests, email, RESET_MAX_REQUESTS, RESET_REQUEST_WINDOW):
        return
    _reset_requests[email].append(time.monotonic())

    with db() as conn:
        user = conn.execute("SELECT id, username FROM users WHERE email = ?", (email,)).fetchone()
        if user is None:
            return
        token = secrets.token_urlsafe(32)
        conn.execute("DELETE FROM password_resets WHERE user_id = ? OR expires_at < ?", (user["id"], now().isoformat()))
        conn.execute(
            "INSERT INTO password_resets (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (hash_token(token), user["id"], (now() + timedelta(minutes=RESET_TOKEN_MINUTES)).isoformat()),
        )

    link = f"{APP_BASE_URL}/?reset={token}"
    body_text = (
        f"Cześć {user['username']},\n\n"
        f"ktoś (prawdopodobnie Ty) poprosił o zmianę hasła w RUN.ING.\n"
        f"Aby ustawić nowe hasło, otwórz link (ważny {RESET_TOKEN_MINUTES} minut):\n\n{link}\n\n"
        f"Jeśli to nie Ty, zignoruj tę wiadomość – Twoje hasło się nie zmieni.\n"
    )
    # wysyłka po odpowiedzi – czas odpowiedzi nie zdradza, czy konto istnieje
    background.add_task(send_email, email, "RUN.ING – zmiana hasła", body_text)


@router.post("/password-reset/confirm", response_model=UserOut)
def confirm_password_reset(body: ResetConfirm, response: Response) -> UserOut:
    with db() as conn:
        row = conn.execute(
            """
            SELECT users.id, users.email, users.username FROM password_resets
            JOIN users ON users.id = password_resets.user_id
            WHERE password_resets.token_hash = ? AND password_resets.expires_at > ?
            """,
            (hash_token(body.token), now().isoformat()),
        ).fetchone()
        if row is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "Link do zmiany hasła jest nieprawidłowy albo wygasł. Poproś o nowy."
            )
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hasher.hash(body.password), row["id"]))
        # link jednorazowy; wylogowanie ze wszystkich urządzeń
        conn.execute("DELETE FROM password_resets WHERE user_id = ?", (row["id"],))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
    _login_failures.pop(row["email"], None)
    _login_failures.pop(row["username"].lower(), None)
    start_session(response, row["id"])
    return _user_out(row)
