"""Konta: rejestracja z potwierdzeniem e-maila, logowanie (e-mail lub nazwa), sesje, reset hasła.

Ochrona przed kontami na cudze / nieistniejące adresy:
  1. domena adresu musi przyjmować pocztę (rekord MX/A w DNS) – odsiewa literówki i zmyślone domeny,
  2. konto działa dopiero po kliknięciu linku aktywacyjnego wysłanego na ten adres
     (dowód, że rejestrujący ma dostęp do skrzynki).
Niepotwierdzone konto nie blokuje adresu: ponowna rejestracja na ten sam e-mail nadpisuje je,
a po UNVERIFIED_ACCOUNT_HOURS jest usuwane (zwalnia też nazwę użytkownika).
"""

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
from email_validator import EmailNotValidError, EmailUndeliverableError, validate_email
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
RESET_REQUEST_WINDOW = 60 * 60    # ... na godzinę na jeden adres (dotyczy też linków aktywacyjnych)
VERIFY_TOKEN_HOURS = 48
UNVERIFIED_ACCOUNT_HOURS = 48
# Sprawdzanie w DNS, czy domena przyjmuje pocztę. Wyłącz (0), jeśli serwer nie ma działającego DNS.
EMAIL_CHECK_DNS = os.getenv("EMAIL_CHECK_DNS", "1") == "1"

password_hasher = PasswordHasher()
# hash do porównania, gdy konto nie istnieje – czas odpowiedzi nie zdradza, czy konto jest w bazie
_DUMMY_HASH = password_hasher.hash("dummy-password-for-timing")
_login_failures: dict[str, deque[float]] = defaultdict(deque)
_reset_requests: dict[str, deque[float]] = defaultdict(deque)
_verify_requests: dict[str, deque[float]] = defaultdict(deque)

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


class TokenRequest(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class RegisterOut(BaseModel):
    email: str
    verification_sent: bool = True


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


# --- POTWIERDZANIE ADRESU E-MAIL ---
def check_email_domain(email: str) -> None:
    """Odrzuca adresy w domenach, które nie istnieją albo nie przyjmują poczty."""
    if not EMAIL_CHECK_DNS:
        return
    try:
        validate_email(email, check_deliverability=True)
    except EmailUndeliverableError:
        domain = email.rsplit("@", 1)[-1]
        raise HTTPException(
            422,
            f"Domena „{domain}” nie istnieje albo nie przyjmuje poczty. Sprawdź adres e-mail.",
        )
    except EmailNotValidError:
        raise HTTPException(422, "Podaj poprawny adres e-mail.")


def _send_verification(conn: sqlite3.Connection, user_id: int, email: str, username: str,
                       background: BackgroundTasks) -> None:
    token = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM email_verifications WHERE user_id = ? OR expires_at < ?", (user_id, now().isoformat()))
    conn.execute(
        "INSERT INTO email_verifications (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
        (hash_token(token), user_id, (now() + timedelta(hours=VERIFY_TOKEN_HOURS)).isoformat()),
    )
    _verify_requests[email].append(time.monotonic())
    link = f"{APP_BASE_URL}/?verify={token}"
    body_text = (
        f"Cześć {username},\n\n"
        f"dziękujemy za założenie konta w RUN.ING. Aby je aktywować, otwórz link "
        f"(ważny {VERIFY_TOKEN_HOURS} godzin):\n\n{link}\n\n"
        f"Jeśli to nie Ty zakładałeś konto, zignoruj tę wiadomość – bez kliknięcia linku konto "
        f"nie zostanie aktywowane i po {UNVERIFIED_ACCOUNT_HOURS} godzinach zostanie usunięte.\n"
    )
    background.add_task(send_email, email, "RUN.ING – potwierdź adres e-mail", body_text)


def _delete_stale_unverified(conn: sqlite3.Connection) -> None:
    cutoff = (now() - timedelta(hours=UNVERIFIED_ACCOUNT_HOURS)).isoformat()
    conn.execute("DELETE FROM users WHERE email_verified = 0 AND created_at < ?", (cutoff,))


# --- REJESTRACJA / LOGOWANIE ---
@router.post("/register", response_model=RegisterOut, status_code=status.HTTP_202_ACCEPTED)
def register(body: RegisterRequest, background: BackgroundTasks) -> RegisterOut:
    """Tworzy NIEAKTYWNE konto i wysyła link aktywacyjny. Sesja startuje dopiero po potwierdzeniu."""
    email = body.email.lower()
    check_email_domain(email)
    password_hash = password_hasher.hash(body.password)
    with db() as conn:
        _delete_stale_unverified(conn)
        existing = conn.execute("SELECT id, email_verified FROM users WHERE email = ?", (email,)).fetchone()
        if existing and existing["email_verified"]:
            raise HTTPException(status.HTTP_409_CONFLICT, "Konto z tym adresem e-mail już istnieje.")
        taken = conn.execute(
            "SELECT 1 FROM users WHERE username = ? COLLATE NOCASE AND id != ?",
            (body.username, existing["id"] if existing else -1),
        ).fetchone()
        if taken:
            raise HTTPException(status.HTTP_409_CONFLICT, "Ta nazwa użytkownika jest już zajęta.")
        if existing and _rate_limited(_verify_requests, email, RESET_MAX_REQUESTS, RESET_REQUEST_WINDOW):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS, "Wysłaliśmy już kilka linków na ten adres. Spróbuj za godzinę."
            )

        if existing:
            # niepotwierdzone konto na ten adres (np. założone przez kogoś innego) – nadpisujemy
            user_id = existing["id"]
            conn.execute(
                "UPDATE users SET username = ?, password_hash = ?, created_at = ? WHERE id = ?",
                (body.username, password_hash, now().isoformat(), user_id),
            )
        else:
            user_id = conn.execute(
                "INSERT INTO users (email, username, password_hash, created_at, email_verified) VALUES (?, ?, ?, ?, 0)",
                (email, body.username, password_hash, now().isoformat()),
            ).lastrowid
        _send_verification(conn, user_id, email, body.username, background)
    return RegisterOut(email=email)


@router.post("/verify-email", response_model=UserOut)
def verify_email(body: TokenRequest, response: Response) -> UserOut:
    with db() as conn:
        row = conn.execute(
            """
            SELECT users.id, users.email, users.username FROM email_verifications
            JOIN users ON users.id = email_verifications.user_id
            WHERE email_verifications.token_hash = ? AND email_verifications.expires_at > ?
            """,
            (hash_token(body.token), now().isoformat()),
        ).fetchone()
        if row is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Link aktywacyjny jest nieprawidłowy albo wygasł. Zaloguj się, aby dostać nowy.",
            )
        conn.execute("UPDATE users SET email_verified = 1 WHERE id = ?", (row["id"],))
        conn.execute("DELETE FROM email_verifications WHERE user_id = ?", (row["id"],))
    start_session(response, row["id"])
    return _user_out(row)


class ResendRequest(BaseModel):
    login: str = Field(min_length=1, max_length=254)  # e-mail albo nazwa użytkownika


@router.post("/verify-email/resend", status_code=status.HTTP_204_NO_CONTENT)
def resend_verification(body: ResendRequest, background: BackgroundTasks) -> None:
    """Zawsze 204 – nie zdradza, czy konto istnieje i czy jest potwierdzone."""
    identifier = body.login.strip().lower()
    column = "email" if "@" in identifier else "username"
    with db() as conn:
        user = conn.execute(
            f"SELECT id, email, username FROM users WHERE {column} = ? COLLATE NOCASE AND email_verified = 0",
            (identifier,),
        ).fetchone()
        if user and not _rate_limited(_verify_requests, user["email"], RESET_MAX_REQUESTS, RESET_REQUEST_WINDOW):
            _send_verification(conn, user["id"], user["email"], user["username"], background)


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
            f"SELECT id, email, username, password_hash, email_verified FROM users WHERE {column} = ? COLLATE NOCASE",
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
    if not user["email_verified"]:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Konto nie jest jeszcze aktywne. Kliknij link aktywacyjny, który wysłaliśmy na Twój adres e-mail.",
        )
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
        # link przyszedł na ten adres, więc zmiana hasła potwierdza też e-mail
        conn.execute(
            "UPDATE users SET password_hash = ?, email_verified = 1 WHERE id = ?",
            (password_hasher.hash(body.password), row["id"]),
        )
        # link jednorazowy; wylogowanie ze wszystkich urządzeń
        conn.execute("DELETE FROM password_resets WHERE user_id = ?", (row["id"],))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
    _login_failures.pop(row["email"], None)
    _login_failures.pop(row["username"].lower(), None)
    start_session(response, row["id"])
    return _user_out(row)
