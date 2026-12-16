"""API RUN.ING: konta, reset hasła, zapisane wydarzenia i wydarzenia dodawane przez użytkowników.

Uruchomienie (z katalogu backend/):
    pip install -r requirements.txt
    uvicorn app:app --reload --port 8000

Konfiguracja: zmienne środowiskowe albo plik backend/.env (wzór: .env.example).

Bezpieczeństwo:
  - hasła hashowane Argon2id (argon2-cffi), nigdy nie są zapisywane jawnie,
  - sesja w ciasteczku HttpOnly + SameSite=Lax; w bazie trzymany jest tylko hash tokenu,
  - linki resetu hasła jednorazowe, ważne 60 min, w bazie tylko hash tokenu,
  - zapytania zmieniające dane przyjmują wyłącznie JSON (formularz z obcej strony go nie wyśle bez CORS),
  - limity: nieudane logowania, maile resetujące, liczba dodanych wydarzeń dziennie.
"""

from contextlib import asynccontextmanager

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

import os  # noqa: E402
import sqlite3  # noqa: E402

from fastapi import Depends, FastAPI, HTTPException, status  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

import auth  # noqa: E402
import reports  # noqa: E402
import scraped_events  # noqa: E402
import user_events  # noqa: E402
from auth import current_user  # noqa: E402
from db import db, init_db, now  # noqa: E402

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Zbudowany frontend (npm run build). Jeśli istnieje, backend serwuje też stronę – wystarczy jeden proces.
FRONTEND_DIST = os.getenv("FRONTEND_DIST", os.path.join(PROJECT_DIR, "frontend", "dist"))


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="RUN.ING API", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(user_events.router)
app.include_router(reports.router)


@app.get("/api/events")
def events() -> JSONResponse:
    """Wydarzenia ze scrapera, bez ukrytych po zgłoszeniach.

    Plik czytany ponownie po każdym scrapowaniu – nie trzeba przebudowywać strony."""
    try:
        data = scraped_events.load()
    except FileNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Brak pliku z wydarzeniami – uruchom scraper.")
    with db() as conn:
        hidden = reports.hidden_ids(conn)
    return JSONResponse(
        [e for e in data if e.get("id") not in hidden], headers={"Cache-Control": "no-store"}
    )


class SaveRequest(BaseModel):
    event_id: str = Field(min_length=1, max_length=128)


@app.get("/api/saved-events", response_model=list[str])
def list_saved(user: sqlite3.Row = Depends(current_user)) -> list[str]:
    with db() as conn:
        rows = conn.execute(
            "SELECT event_id FROM saved_events WHERE user_id = ? ORDER BY saved_at DESC", (user["id"],)
        ).fetchall()
    return [row["event_id"] for row in rows]


@app.post("/api/saved-events", status_code=status.HTTP_204_NO_CONTENT)
def save_event(body: SaveRequest, user: sqlite3.Row = Depends(current_user)) -> None:
    with db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO saved_events (user_id, event_id, saved_at) VALUES (?, ?, ?)",
            (user["id"], body.event_id, now().isoformat()),
        )


@app.delete("/api/saved-events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
def unsave_event(event_id: str, user: sqlite3.Row = Depends(current_user)) -> None:
    with db() as conn:
        conn.execute("DELETE FROM saved_events WHERE user_id = ? AND event_id = ?", (user["id"], event_id))


# Musi być na końcu: "/" łapie wszystko, czego nie obsłużyły endpointy /api.
if os.path.isdir(FRONTEND_DIST):
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
