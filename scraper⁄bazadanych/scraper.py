import asyncio
import base64
import hashlib
import html as html_lib
import json
import os
import random
import re
import socket
import sqlite3
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal, Optional, get_args
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
import litellm
from bs4 import BeautifulSoup
from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig
from litellm import acompletion
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from event_dates import backfill_end_dates, infer_end_date, validate_end_date
from geocoding import backfill_event_locations, get_coordinates, init_geocode_cache, resolve_city

litellm.suppress_debug_info = True
litellm.drop_params = True

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# --- ŚCIEŻKI I KONFIGURACJA ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# na serwerze dane trzymamy poza repozytorium (deploy/ ustawia te zmienne)
DB_PATH = os.getenv("SCRAPER_DB_PATH", os.path.join(BASE_DIR, "wydarzenia.db"))
OUTPUT_JSON = os.getenv("EVENTS_JSON", os.path.join(BASE_DIR, "wydarzenia_sportowe.json"))

CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "kontakt-nie-ustawiono@example.com")
BOT_USER_AGENT = f"GminySportEventsAggregator/2.1 (+mailto:{CONTACT_EMAIL})"

# Modele z automatycznym fallbackiem (tekst i plakaty)
TEXT_MODELS = [
    "gemini/gemini-3.5-flash-lite",
    "gemini/gemini-3.8-flash",
]
POSTER_MODELS = [
    "gemini/gemini-3.5-flash-lite",
    "gemini/gemini-3.8-flash",
]

# Parametry oszczędzania tokenów i etykiety sieciowej
BATCH_LIMIT = 30                         # Ile źródeł z tabeli 'sources' sprawdzić w jednym uruchomieniu
BATCH_SITES_PER_LLM_CALL = 6             # Ile gmin z kandydatami pakować w 1 zapytanie Gemini
MAX_CANDIDATES_PER_SITE = 25             # Limit linii kandydatów z jednej strony
MAX_DETAIL_TEXT_CHARS = 5_000            # Limit czystego tekstu (bez tagów HTML) dla podstrony
SHORT_ARTICLE_POSTER_THRESHOLD = 280     # Poniżej 280 zn. + plakat => pomijamy tekstowy Krok 2A

DELAY_AFTER_LLM_CALL = (5.0, 7.5)
DELAY_BETWEEN_FAST_PAGES = (1.0, 2.0)
MIN_DOMAIN_POLITE_DELAY = 2.0
MAX_CRAWL_DELAY = 30.0
HTTPX_TIMEOUT = 12.0
SPA_JS_DELAY_SECONDS = 2.0

RETRIES_PER_MODEL = 2
BASE_BACKOFF_SECONDS = 15.0
MAX_DETAIL_PAGES_PER_SITE = 10
MAX_POSTERS_PER_EVENT = 3

FALLBACK_URLS = [
    "https://gminadywity.pl/aktualnosci",
    "https://osir.olsztyn.pl/aktualnosci",
]

MIN_POSTER_BYTES = 15_000
MAX_POSTER_BYTES = 8_000_000
ALLOWED_IMAGE_MIMES = {"image/jpeg", "image/jpg", "image/png", "image/webp"}

IGNORED_IMAGE_KEYWORDS = (
    "logo", "herb", "godlo", "bip", "icon", "ikona", "favicon", "avatar",
    "facebook", "instagram", "youtube", "twitter", "tiktok", "linkedin",
    "cookie", "rodo", "wcag", "flag", "flaga", "ue-", "unijne", "fundusze",
    "dotacj", "mapa-strony", "spinner", "loader", "placeholder", "baner-glowny",
)
BOOST_IMAGE_KEYWORDS = (
    "plakat", "afisz", "zaproszen", "bieg", "turniej", "mecz", "rajd",
    "zawod", "sport", "wydarzen", "uploads", "wp-content", "galeria",
)

# Lokalny pre-filtr sportowy (0 tokenów dla stron bez żadnego słowa sportowego)
SPORT_STEMS_RE = re.compile(
    r"(bieg|marszobieg|turniej|mecz|rajd|zawod|puchar|maraton|półmaraton|polmaraton|"
    r"siatk|piłk|pilk|koszyk|tenis|badminton|rower|mtb|kolar|pływ|plyw|basen|lodowisk|"
    r"łyżw|lyzw|nordic|marsz|szach|boks|judo|karate|zapas|taekwondo|mma|fitness|zumba|"
    r"joga|pilates|hokej|triathlon|triatlon|duathlon|duatlon|aquathlon|akwatlon|spływ|splyw|kajak|żegl|zegl|regat|wędkar|"
    r"wedkar|strzel|łucznic|lucznic|sport|rekreac|olimpiad|spartakiad|liga|ligow|"
    r"mistrzostw|grand prix|cross|orlik|osir|mosir|csir|gosir|stadion|halow|morsow|"
    r"morsy|narciar|biegówk|biegowk|wspinaczk|lekkoatlet|sztafet|ergometr|trening|sparing)",
    flags=re.IGNORECASE,
)

NOISE_TITLE_RE = re.compile(
    r"(sesj[ai] rady|przetarg|odbiór odpad|harmonogram wywozu|uchwał|zapytanie ofertowe|"
    r"modernizacj|przebudow|budowa boisk|dofinansowani|konkurs ofert|rozstrzygnięcie konkursu|"
    r"fotorelacja|za nami|podsumowani|gratulacj|sukces nasz|medale zawodnik|wykaz nieruchomości)",
    flags=re.IGNORECASE,
)

JS_SHELL_MARKERS = (
    "enable javascript", "włącz javascript", "checking your browser",
    "just a moment", "cf-browser-verification", "please wait while we redirect",
)

DEDICATED_CALENDAR_PATH_HINTS = ("kalendarz", "calendar", "events", "imprez", "wydarzeni", "zapowiedzi")


# --- SŁOWNIK I NORMALIZACJA DYSCYPLIN ---
DisciplineType = Literal[
    "bieganie",
    "triathlon",
    "nordic walking",
    "piłka nożna",
    "siatkówka",
    "koszykówka",
    "piłka ręczna",
    "kolarstwo",
    "pływanie",
    "sporty wodne",
    "tenis stołowy",
    "tenis i badminton",
    "sporty walki",
    "sporty zimowe",
    "fitness i taniec",
    "szachy",
    "strzelectwo",
    "wędkarstwo",
    "inne",
]

ALLOWED_DISCIPLINES = get_args(DisciplineType)
_PL_TRANS = str.maketrans("ąćęłńóśźż", "acelnoszz")

# Kolejność od najbardziej szczegółowych do ogólnych
# Dyscypliny wielosportowe: rdzenie pasują też do "pływanie", "bieganie" czy "sporty wodne",
# dlatego sprawdzane są jako pierwsze, a tytuł z tymi rdzeniami ma pierwszeństwo nad wyborem LLM.
TRIATHLON_STEMS = ("triathlon", "triatlon", "duathlon", "duatlon", "aquathlon", "akwatlon")

DISCIPLINE_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("triathlon", TRIATHLON_STEMS),
    ("sporty zimowe", ("narciar", "biegowk", "lyzw", "hokej", "morsow", "morsy", "snowboard", "lodow")),
    ("nordic walking", ("nordic", "z kijkami")),
    ("bieganie", ("marszobieg", "maraton", "polmaraton", "bieg", "cross", "sztafet", "trail", "parkrun")),
    ("piłka ręczna", ("reczn", "szczypiorn")),
    ("siatkówka", ("siatk", "volleyball")),
    ("koszykówka", ("koszyk", "basket", "3x3")),
    ("piłka nożna", ("pilk", "nozn", "futsal", "halowk", "football", "orlik")),
    ("kolarstwo", ("kolar", "rower", "mtb", "gravel", "szosow")),
    ("pływanie", ("plywa", "basen")),
    ("sporty wodne", ("kajak", "splyw", "zeglar", "regat", "wioslar", "sup", "motorowod")),
    ("tenis stołowy", ("tenis stolow", "stolow", "ping-pong", "ping pong", "pingpong")),
    ("tenis i badminton", ("tenis", "badminton", "squash", "padel")),
    ("sporty walki", ("boks", "judo", "karate", "zapas", "taekwondo", "mma", "kickbox", "aikido", "szermierk", "walki")),
    ("fitness i taniec", ("taniec", "taneczn", "zumba", "joga", "yoga", "pilates", "fitness", "aerobik")),
    ("szachy", ("szach", "warcab", "brydz")),
    ("strzelectwo", ("strzel", "lucznic")),
    ("wędkarstwo", ("wedkar", "spinning", "splawik")),
]


def normalize_discipline(raw: Optional[str]) -> str:
    """Mapuje dowolny wariant nazwy dyscypliny na kanoniczną wartość z ALLOWED_DISCIPLINES."""
    if not raw or not isinstance(raw, str):
        return "inne"
    norm = re.sub(r"\s+", " ", raw.strip().lower()).translate(_PL_TRANS)
    if not norm:
        return "inne"

    for canonical in ALLOWED_DISCIPLINES:
        if norm == canonical.translate(_PL_TRANS):
            return canonical

    for canonical, stems in DISCIPLINE_RULES:
        if any(stem in norm for stem in stems):
            return canonical

    return "inne"


def normalize_db_disciplines(conn: sqlite3.Connection) -> dict[str, str]:
    """Sprowadza dyscypliny zapisanych wydarzeń do kanonicznych nazw (np. "Biegi" -> "bieganie").

    Stare wpisy mogły trafić do bazy przed normalizacją, a upsert nie nadpisuje ich nazwy,
    gdy nowa wartość to "inne". Zwraca mapę zmian {stara nazwa: nowa nazwa}.
    """
    changes: dict[str, str] = {}
    rows = conn.execute("SELECT event_key, discipline, title FROM events").fetchall()
    for event_key, discipline, title in rows:
        fixed = resolve_discipline(discipline, title)
        if fixed != discipline:
            conn.execute("UPDATE events SET discipline = ? WHERE event_key = ?", (fixed, event_key))
            changes[discipline] = fixed
    conn.commit()
    return changes


TITLE_OVERRIDE_DISCIPLINES = ("triathlon",)


def resolve_discipline(raw: Optional[str], title: Optional[str]) -> str:
    """Dyscyplina wydarzenia: wybór LLM znormalizowany, z dwoma wyjątkami:
    - tytuł z rdzeniem dyscypliny z TITLE_OVERRIDE_DISCIPLINES wygrywa (np. "Garmin Triathlon Tour"
      opisany przez LLM jako "sporty wodne" -> "triathlon"),
    - gdy LLM dał "inne", próbujemy wywnioskować dyscyplinę z tytułu.
    """
    from_title = normalize_discipline(title)
    if from_title in TITLE_OVERRIDE_DISCIPLINES:
        return from_title
    discipline = normalize_discipline(raw)
    return from_title if discipline == "inne" else discipline


class DailyQuotaExhaustedError(Exception):
    """Wyjątek rzucany po wyczerpaniu dziennego limitu (RPD) wszystkich modeli."""


@dataclass
class FetchResult:
    status: Literal["ok_html", "ok_candidates", "not_modified", "robots_blocked", "error"]
    html: str = ""
    candidates: list[str] = None
    content_hash: str = ""
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    via: str = ""
    error: str = ""

    def __post_init__(self):
        if self.candidates is None:
            self.candidates = []


# --- LENIWY CRAWLER (URUCHAMIA CHROMIUM TYLKO GDY STRONA WYMAGA JS) ---
class LazyCrawler:
    def __init__(self, browser_cfg: BrowserConfig):
        self._cfg = browser_cfg
        self._crawler: Optional[AsyncWebCrawler] = None

    async def get(self) -> AsyncWebCrawler:
        if self._crawler is None:
            self._crawler = AsyncWebCrawler(config=self._cfg)
            await self._crawler.__aenter__()
        return self._crawler

    async def close(self) -> None:
        if self._crawler is not None:
            await self._crawler.__aexit__(None, None, None)
            self._crawler = None


# --- OBSŁUGA ROBOTS.TXT I CRAWL-DELAY NA POZIOMIE DOMENY ---
class RobotsGuard:
    def __init__(self, user_agent: str):
        self.user_agent = user_agent
        self._cache: dict[str, tuple[Optional[RobotFileParser], float, bool]] = {}
        self._last_hit_by_origin: dict[str, float] = {}

    def _origin(self, url: str) -> str:
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}".lower()

    async def _load_origin(
        self, client: httpx.AsyncClient, origin: str
    ) -> tuple[Optional[RobotFileParser], float, bool]:
        if origin in self._cache:
            return self._cache[origin]

        robots_url = f"{origin}/robots.txt"
        try:
            resp = await client.get(robots_url, timeout=8.0)
            self._last_hit_by_origin[origin] = time.monotonic()

            if resp.status_code == 200:
                rp = RobotFileParser()
                rp.set_url(robots_url)
                rp.parse(resp.text.splitlines())
                raw_delay = rp.crawl_delay(self.user_agent)
                if raw_delay is None:
                    raw_delay = rp.crawl_delay("*")
                delay = min(float(raw_delay), MAX_CRAWL_DELAY) if raw_delay else 0.0
                entry = (rp, delay, False)
            elif resp.status_code in (401, 403) or resp.status_code >= 500:
                entry = (None, 0.0, True)
            else:
                entry = (None, 0.0, False)
        except httpx.HTTPError:
            entry = (None, 0.0, False)

        self._cache[origin] = entry
        return entry

    async def can_fetch(self, client: httpx.AsyncClient, url: str) -> tuple[bool, float]:
        origin = self._origin(url)
        rp, delay, restricted = await self._load_origin(client, origin)
        if restricted:
            return False, 0.0
        if rp is None:
            return True, delay
        return rp.can_fetch(self.user_agent, url), delay

    async def wait_for_domain(self, url: str, crawl_delay: float = 0.0) -> None:
        origin = self._origin(url)
        required_gap = max(MIN_DOMAIN_POLITE_DELAY, min(crawl_delay, MAX_CRAWL_DELAY))
        last_hit = self._last_hit_by_origin.get(origin)
        if last_hit is not None:
            remaining = required_gap - (time.monotonic() - last_hit)
            if remaining > 0:
                await asyncio.sleep(remaining + random.uniform(0.1, 0.4))
        self._last_hit_by_origin[origin] = time.monotonic()


# --- MODELE DANYCH (PYDANTIC Z NORMALIZACJĄ DYSCYPLIN) ---
class SportEvent(BaseModel):
    site_id: Optional[str] = None
    title: str = Field(...)
    article_type: Literal[
        "zapowiedz_wydarzenia",
        "relacja_wyniki",
        "inwestycja_remont",
        "komunikat_inne",
    ] = "zapowiedz_wydarzenia"
    event_date: Optional[str] = None
    end_date: Optional[str] = None
    time: Optional[str] = None
    location: Optional[str] = None
    city: Optional[str] = None
    discipline: DisciplineType = "inne"
    url: Optional[str] = None
    summary: Optional[str] = ""

    @field_validator("article_type", mode="before")
    @classmethod
    def _normalize_article_type(cls, value):
        if not isinstance(value, str):
            return "zapowiedz_wydarzenia"
        trans = str.maketrans("ąćęłńóśźż ", "acelnoszz_")
        norm = value.strip().lower().translate(trans)
        if "zapowiedz" in norm or "wydarzen" in norm:
            return "zapowiedz_wydarzenia"
        if "relacj" in norm or "wynik" in norm:
            return "relacja_wyniki"
        if "inwestycj" in norm or "remont" in norm or "modernizacj" in norm:
            return "inwestycja_remont"
        return "komunikat_inne"

    @field_validator("discipline", mode="before")
    @classmethod
    def _clean_discipline(cls, value):
        return normalize_discipline(value)

    @model_validator(mode="after")
    def _check_end_date(self):
        # end_date tylko dla wydarzeń wielodniowych; gdy brak – próba odczytu zakresu z tytułu/opisu
        self.end_date = validate_end_date(self.event_date, self.end_date) or infer_end_date(
            self.event_date, self.summary, self.title
        )
        return self

    @model_validator(mode="after")
    def _infer_discipline_from_title(self):
        self.discipline = resolve_discipline(self.discipline, self.title)
        return self


class EventDetails(BaseModel):
    is_upcoming_sport_event: bool = True
    rejection_reason: Optional[str] = None
    poster_raw_text: Optional[str] = None
    event_date: Optional[str] = None
    end_date: Optional[str] = None
    time: Optional[str] = None
    location: Optional[str] = None
    city: Optional[str] = None
    summary: Optional[str] = None


# --- SANITYZACJA URL, DNS I FILTRY DAT ---
def sanitize_url(raw_url: Optional[str], base_url: Optional[str] = None) -> Optional[str]:
    if not raw_url or not isinstance(raw_url, str):
        return None
    text = raw_url.strip()
    if not text or text.startswith("#"):
        return None
    md_match = re.search(r"\[[^\]]*\]\(([^)]+)\)", text)
    if md_match:
        text = md_match.group(1).strip()
    text = text.strip("<>\"'()[] ")
    if not text or text.startswith(("#", "javascript:", "mailto:", "tel:")):
        return None
    if base_url:
        text = urljoin(base_url, text)
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return text


def is_domain_resolvable(url: str) -> bool:
    host = urlparse(url).hostname
    if not host:
        return False
    try:
        socket.getaddrinfo(host, None)
        return True
    except socket.gaierror:
        return False


def is_past_event(event_date: Optional[str]) -> bool:
    if not event_date or not isinstance(event_date, str):
        return False
    match = re.search(r"\d{4}-\d{2}-\d{2}", event_date)
    if not match:
        return False
    try:
        parsed = date.fromisoformat(match.group(0))
        return parsed < (date.today() - timedelta(days=1))
    except ValueError:
        return False


def event_last_day(event: "SportEvent") -> Optional[str]:
    """Ostatni dzień wydarzenia: end_date dla wielodniowych, inaczej event_date."""
    return event.end_date or event.event_date


def has_past_year_in_url(url: Optional[str]) -> bool:
    if not url:
        return False
    path = urlparse(url).path
    years = [int(y) for y in re.findall(r"/(20\d{2})/", path)]
    return bool(years) and max(years) < date.today().year


def _base_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


# --- BAZA DANYCH (SQLite + ETag / Last-Modified + indeks dyscyplin) ---
def init_db(db_path: str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS pages (
            url TEXT PRIMARY KEY,
            content_hash TEXT NOT NULL,
            last_checked TEXT NOT NULL,
            last_changed TEXT NOT NULL,
            etag TEXT,
            last_modified TEXT
        );

        CREATE TABLE IF NOT EXISTS events (
            event_key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            event_date TEXT,
            end_date TEXT,
            time TEXT,
            location TEXT,
            city TEXT,
            lat REAL,
            lon REAL,
            discipline TEXT NOT NULL,
            url TEXT,
            summary TEXT NOT NULL,
            source_page TEXT NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_events_discipline ON events(discipline);
        """
    )
    for col in ("etag", "last_modified"):
        try:
            conn.execute(f"ALTER TABLE pages ADD COLUMN {col} TEXT")
        except sqlite3.OperationalError:
            pass
    # migracja starszych baz: lokalizacja wydarzeń
    for col, col_type in (("city", "TEXT"), ("lat", "REAL"), ("lon", "REAL"), ("end_date", "TEXT")):
        try:
            conn.execute(f"ALTER TABLE events ADD COLUMN {col} {col_type}")
        except sqlite3.OperationalError:
            pass
    init_geocode_cache(conn)
    conn.commit()
    return conn


def load_urls_from_db(db_path: str = DB_PATH, batch_limit: int = BATCH_LIMIT) -> list[str]:
    conn = init_db(db_path)
    try:
        has_sources = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sources'"
        ).fetchone()
        if not has_sources:
            return []

        rows = conn.execute(
            """
            SELECT s.url
            FROM sources s
            LEFT JOIN pages p ON p.url = s.url
            WHERE s.status = 'active'
            ORDER BY
                p.last_checked IS NOT NULL,
                CASE
                    WHEN p.last_checked IS NULL THEN
                        CASE s.source_type
                            WHEN 'osir' THEN 0
                            WHEN 'obiekt_sportowy' THEN 1
                            WHEN 'gok' THEN 2
                            ELSE 3
                        END
                    ELSE 0
                END,
                p.last_checked ASC,
                CASE s.source_type
                    WHEN 'osir' THEN 0
                    WHEN 'obiekt_sportowy' THEN 1
                    WHEN 'gok' THEN 2
                    ELSE 3
                END
            LIMIT ?
            """,
            (batch_limit,),
        ).fetchall()
        return [row["url"] for row in rows]
    except sqlite3.Error as exc:
        print(f"[BŁĄD SQLite] Nie udało się wczytać źródeł: {exc}")
        return []
    finally:
        conn.close()


def record_source_failure(conn: sqlite3.Connection, url: str) -> None:
    try:
        conn.execute(
            """
            UPDATE sources
            SET fail_count = fail_count + 1,
                status = CASE WHEN fail_count + 1 >= 2 THEN 'disabled' ELSE status END
            WHERE url = ?
            """,
            (url,),
        )
        conn.commit()
    except sqlite3.OperationalError:
        pass


def mark_source_robots_blocked(conn: sqlite3.Connection, url: str) -> None:
    try:
        conn.execute("UPDATE sources SET status = 'robots_blocked' WHERE url = ?", (url,))
        conn.commit()
    except sqlite3.OperationalError:
        pass


def reset_source_failures(conn: sqlite3.Connection, url: str) -> None:
    try:
        conn.execute("UPDATE sources SET fail_count = 0 WHERE url = ? AND fail_count > 0", (url,))
        conn.commit()
    except sqlite3.OperationalError:
        pass


def compute_content_hash(text: str) -> str:
    normalized = re.sub(r"\s+", " ", text).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def make_event_key(event: SportEvent, source_page: str) -> str:
    clean_url = (event.url or "").split("#")[0].strip().rstrip("/").lower()
    clean_source = source_page.split("#")[0].strip().rstrip("/").lower()
    norm_title = re.sub(r"\s+", " ", event.title).strip().lower()

    if clean_url and clean_url != clean_source:
        raw_key = f"url:{clean_url}|{norm_title}"
    else:
        raw_key = f"meta:{clean_source}|{norm_title}|{event.event_date or ''}"
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def get_page_state(conn: sqlite3.Connection, url: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT content_hash, etag, last_modified FROM pages WHERE url = ?", (url,)
    ).fetchone()


def mark_page_checked(conn: sqlite3.Connection, url: str) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute("UPDATE pages SET last_checked = ? WHERE url = ?", (now, url))
    conn.commit()


def save_page_state(
    conn: sqlite3.Connection,
    url: str,
    content_hash: str,
    etag: Optional[str] = None,
    last_modified: Optional[str] = None,
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO pages (url, content_hash, last_checked, last_changed, etag, last_modified)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(url) DO UPDATE SET
            content_hash = excluded.content_hash,
            last_checked = excluded.last_checked,
            last_changed = excluded.last_changed,
            etag = COALESCE(excluded.etag, pages.etag),
            last_modified = COALESCE(excluded.last_modified, pages.last_modified)
        """,
        (url, content_hash, now, now, etag, last_modified),
    )
    conn.commit()


def upsert_event(conn: sqlite3.Connection, event: SportEvent, source_page: str) -> bool:
    now = datetime.now().isoformat(timespec="seconds")
    event_key = make_event_key(event, source_page)
    exists = conn.execute("SELECT 1 FROM events WHERE event_key = ?", (event_key,)).fetchone()

    discipline = resolve_discipline(event.discipline, event.title)
    summary = (event.summary or "").strip()

    # miasto ustalane lokalnie; współrzędne ze słownika/cache (Wikidata dopiero w backfill przed eksportem)
    city = resolve_city(
        conn, llm_city=event.city, location=event.location, title=event.title,
        summary=summary, url=event.url, source_page=source_page,
    )
    coords = get_coordinates(conn, city)
    lat, lon = coords if coords else (None, None)

    conn.execute(
        """
        INSERT INTO events (
            event_key, title, event_date, end_date, time, location, city, lat, lon, discipline,
            url, summary, source_page, first_seen, last_seen
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(event_key) DO UPDATE SET
            title = excluded.title,
            event_date = COALESCE(excluded.event_date, events.event_date),
            end_date = COALESCE(excluded.end_date, events.end_date),
            time = COALESCE(excluded.time, events.time),
            location = COALESCE(excluded.location, events.location),
            city = COALESCE(excluded.city, events.city),
            lat = CASE WHEN excluded.lat IS NOT NULL THEN excluded.lat
                       WHEN excluded.city IS NULL OR excluded.city = events.city THEN events.lat END,
            lon = CASE WHEN excluded.lat IS NOT NULL THEN excluded.lon
                       WHEN excluded.city IS NULL OR excluded.city = events.city THEN events.lon END,
            discipline = CASE
                WHEN excluded.discipline != 'inne' THEN excluded.discipline
                ELSE events.discipline
            END,
            url = COALESCE(excluded.url, events.url),
            summary = CASE
                WHEN length(excluded.summary) > length(events.summary) THEN excluded.summary
                ELSE events.summary
            END,
            last_seen = excluded.last_seen
        """,
        (
            event_key,
            event.title.strip(),
            event.event_date,
            validate_end_date(event.event_date, event.end_date),
            event.time,
            event.location,
            city,
            lat,
            lon,
            discipline,
            event.url,
            summary,
            source_page,
            now,
            now,
        ),
    )
    conn.commit()
    return exists is None


def delete_event(conn: sqlite3.Connection, event: SportEvent, source_page: str) -> None:
    event_key = make_event_key(event, source_page)
    conn.execute("DELETE FROM events WHERE event_key = ?", (event_key,))
    conn.commit()


def export_db_to_json(conn: sqlite3.Connection, output_file: str = OUTPUT_JSON) -> int:
    """Eksportuje nadchodzące wydarzenia (oraz te bez daty). Zakończone zostają w bazie jako historia."""
    today = date.today().isoformat()
    rows = conn.execute(
        """
        SELECT event_key AS id, title, event_date, end_date, time, location, city, lat, lon, discipline,
               url, summary, source_page, first_seen
        FROM events
        WHERE event_date IS NULL OR substr(COALESCE(end_date, event_date), 1, 10) >= ?
        ORDER BY event_date IS NULL, event_date ASC, title ASC
        """,
        (today,),
    ).fetchall()
    data = [dict(row) for row in rows]
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return len(data)


# --- KOMPAKTOWA EKSTRAKCJA KANDYDATÓW + LOKALNY PRE-FILTR ---
def _strip_html_tags(raw: str) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(raw, "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def extract_clean_article_text(html_content: str, max_chars: int = MAX_DETAIL_TEXT_CHARS) -> str:
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup.select("header, footer, nav, aside, script, style, noscript, .sidebar, .menu, .cookie, #cookie"):
        tag.decompose()

    container = (
        soup.select_one(
            "article, main, .entry-content, .post-content, .article-content, "
            ".news-content, .tresc, #content"
        )
        or soup.body
        or soup
    )
    text = re.sub(r"\s+", " ", container.get_text(" ", strip=True)).strip()
    return text[:max_chars]


def extract_sport_candidates_compact(
    html_content: str,
    base_url: str,
    max_items: int = MAX_CANDIDATES_PER_SITE,
) -> list[str]:
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup.select("header, footer, nav, aside, script, style, noscript, .menu, .sidebar, .cookie, #cookie"):
        tag.decompose()

    container = (
        soup.select_one(
            "main, #content, .content, .news, .posts, .calendar, .kalendarz, "
            ".wydarzenia, .aktualnosci, article"
        )
        or soup.body
        or soup
    )

    lines: list[str] = []
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()

    # 1. Kandydaci z linkami <a href="...">
    for a in container.find_all("a", href=True):
        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if len(title) < 8 or len(title) > 180:
            continue

        href = sanitize_url(a["href"], base_url=base_url)
        if not href or href in seen_urls or has_past_year_in_url(href):
            continue
        if urlparse(href).path.lower().endswith((".pdf", ".jpg", ".jpeg", ".png", ".zip", ".doc", ".docx")):
            continue

        parent = a.find_parent(["article", "li", "tr", "div"]) or a.parent
        parent_text = re.sub(r"\s+", " ", parent.get_text(" ", strip=True))[:220] if parent else title
        sample = f"{title} {parent_text}"

        if NOISE_TITLE_RE.search(title):
            continue
        if not SPORT_STEMS_RE.search(sample):
            continue

        norm_title = title.lower()
        if norm_title in seen_titles:
            continue

        seen_urls.add(href)
        seen_titles.add(norm_title)

        extra = ""
        if parent_text and len(parent_text) > len(title) + 10:
            cleaned_extra = parent_text.replace(title, "").strip(" -|:•")[:110]
            if cleaned_extra:
                extra = f" ({cleaned_extra})"

        lines.append(f"- {title}{extra} | {href}")
        if len(lines) >= max_items:
            return lines

    # 2. Kandydaci z tekstowych kalendarzy (wiersze bez osobnych linków)
    for block in container.find_all(["tr", "li", "article", "p"]):
        if block.find("a", href=True):
            continue
        text = re.sub(r"\s+", " ", block.get_text(" ", strip=True))
        if len(text) < 15 or len(text) > 220:
            continue
        if NOISE_TITLE_RE.search(text) or not SPORT_STEMS_RE.search(text):
            continue
        norm = text.lower()
        if norm in seen_titles:
            continue
        seen_titles.add(norm)
        lines.append(f"- {text} | {base_url}")
        if len(lines) >= max_items:
            break

    return lines


def _filter_structured_feed_items(
    items: list[tuple[str, str, str, str]],
    max_items: int = MAX_CANDIDATES_PER_SITE,
) -> tuple[list[str], str]:
    current_year = date.today().year
    hash_parts: list[str] = []
    candidates: list[str] = []
    seen_urls: set[str] = set()

    for title, link, pub_date, excerpt in items:
        hash_parts.append(f"{link}|{title}|{pub_date}")
        if not link or link in seen_urls or has_past_year_in_url(link):
            continue

        year_match = re.search(r"(20\d{2})", pub_date or "")
        if year_match and int(year_match.group(1)) < current_year:
            continue

        if NOISE_TITLE_RE.search(title):
            continue
        sample = f"{title} {excerpt}"
        if not SPORT_STEMS_RE.search(sample):
            continue

        seen_urls.add(link)
        short_exc = f" ({excerpt[:100]})" if excerpt else ""
        candidates.append(f"- {title}{short_exc} | {link}")
        if len(candidates) >= max_items:
            break

    return candidates, compute_content_hash("\n".join(hash_parts))


# --- HYBRYDOWE POBIERANIE (HTTPX + 304 + WP API/RSS -> LENIWY CHROMIUM) ---
def _looks_like_js_shell(html_content: str) -> bool:
    if len(html_content) < 600:
        return True
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup.select("script, style, noscript"):
        tag.decompose()
    visible = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if len(visible) < 300:
        return True
    lower = visible[:1200].lower()
    return any(marker in lower for marker in JS_SHELL_MARKERS)


async def _try_wp_or_rss_from_html(
    client: httpx.AsyncClient,
    robots_guard: RobotsGuard,
    page_url: str,
    html_content: str,
) -> Optional[FetchResult]:
    path_lower = urlparse(page_url).path.lower()
    if any(hint in path_lower for hint in DEDICATED_CALENDAR_PATH_HINTS):
        return None

    soup = BeautifulSoup(html_content, "html.parser")

    # 1. WordPress REST API
    wp_link = soup.find("link", rel=lambda r: r and "https://api.w.org/" in (r if isinstance(r, list) else [r]))
    if wp_link and wp_link.get("href"):
        api_root = sanitize_url(wp_link["href"], base_url=page_url)
        if api_root:
            posts_url = urljoin(api_root.rstrip("/") + "/", "wp/v2/posts?per_page=20&_fields=title,link,date,excerpt")
            allowed, delay = await robots_guard.can_fetch(client, posts_url)
            if allowed:
                await robots_guard.wait_for_domain(posts_url, delay)
                try:
                    r = await client.get(posts_url, timeout=HTTPX_TIMEOUT)
                    if r.status_code == 200 and "json" in r.headers.get("content-type", "").lower():
                        raw_posts = r.json()
                        if isinstance(raw_posts, list) and raw_posts:
                            parsed_items = []
                            for p in raw_posts:
                                t = _strip_html_tags((p.get("title") or {}).get("rendered", ""))
                                l = sanitize_url(p.get("link"), base_url=page_url) or ""
                                d = str(p.get("date") or "")[:10]
                                ex = _strip_html_tags((p.get("excerpt") or {}).get("rendered", ""))
                                if t and l:
                                    parsed_items.append((t, l, d, ex))
                            if parsed_items:
                                cands, chash = _filter_structured_feed_items(parsed_items)
                                return FetchResult(
                                    status="ok_candidates",
                                    candidates=cands,
                                    content_hash=chash,
                                    via="wp-json",
                                )
                except Exception:
                    pass

    # 2. Kanał RSS / Atom
    rss_link = soup.find("link", attrs={"type": re.compile(r"application/(rss|atom)\+xml", re.I)})
    if rss_link and rss_link.get("href"):
        feed_url = sanitize_url(rss_link["href"], base_url=page_url)
        if feed_url and "comments" not in feed_url.lower():
            allowed, delay = await robots_guard.can_fetch(client, feed_url)
            if allowed:
                await robots_guard.wait_for_domain(feed_url, delay)
                try:
                    r = await client.get(feed_url, timeout=HTTPX_TIMEOUT)
                    if r.status_code == 200 and r.text.strip().startswith("<"):
                        root = ET.fromstring(r.text)
                        parsed_items = []
                        for item in root.findall(".//item")[:25]:
                            t = _strip_html_tags(item.findtext("title") or "")
                            l = sanitize_url(item.findtext("link"), base_url=page_url) or ""
                            d = (item.findtext("pubDate") or "").strip()
                            ex = _strip_html_tags(item.findtext("description") or "")
                            if t and l:
                                parsed_items.append((t, l, d, ex))
                        if parsed_items:
                            cands, chash = _filter_structured_feed_items(parsed_items)
                            return FetchResult(
                                status="ok_candidates",
                                candidates=cands,
                                content_hash=chash,
                                via="rss",
                            )
                except Exception:
                    pass

    return None


async def fetch_page_hybrid(
    url: str,
    http_client: httpx.AsyncClient,
    lazy_crawler: LazyCrawler,
    crawler_cfg: CrawlerRunConfig,
    robots_guard: RobotsGuard,
    saved_state: Optional[sqlite3.Row] = None,
    allow_wp_rss: bool = False,
) -> FetchResult:
    allowed, crawl_delay = await robots_guard.can_fetch(http_client, url)
    if not allowed:
        return FetchResult(status="robots_blocked")

    await robots_guard.wait_for_domain(url, crawl_delay)

    req_headers: dict[str, str] = {}
    if saved_state is not None:
        if saved_state["etag"]:
            req_headers["If-None-Match"] = saved_state["etag"]
        if saved_state["last_modified"]:
            req_headers["If-Modified-Since"] = saved_state["last_modified"]

    needs_browser = False
    try:
        resp = await http_client.get(url, headers=req_headers, timeout=HTTPX_TIMEOUT)
        if resp.status_code == 304:
            return FetchResult(status="not_modified", via="http-304")

        if resp.status_code == 200 and "text/html" in resp.headers.get("content-type", "").lower():
            raw_html = resp.text
            etag = resp.headers.get("etag")
            last_mod = resp.headers.get("last-modified")

            if allow_wp_rss:
                feed_res = await _try_wp_or_rss_from_html(http_client, robots_guard, url, raw_html)
                if feed_res is not None:
                    feed_res.etag = etag
                    feed_res.last_modified = last_mod
                    return feed_res

            if not _looks_like_js_shell(raw_html):
                return FetchResult(
                    status="ok_html",
                    html=raw_html,
                    content_hash=compute_content_hash(extract_clean_article_text(raw_html, 100_000)),
                    etag=etag,
                    last_modified=last_mod,
                    via="httpx",
                )
            needs_browser = True
        else:
            needs_browser = True
    except httpx.HTTPError:
        needs_browser = True

    if not needs_browser:
        return FetchResult(status="error", error="Nieoczekiwana odpowiedź serwera")

    # Fallback: pełna przeglądarka Chromium (Crawl4AI w trybie text_mode=True)
    await robots_guard.wait_for_domain(url, crawl_delay)
    crawler = await lazy_crawler.get()
    page_res = await crawler.arun(url=url, config=crawler_cfg)

    if not page_res.success or not (page_res.html or page_res.cleaned_html):
        err_text = page_res.error_message or "nieznany błąd"
        if "robots.txt" in err_text.lower():
            return FetchResult(status="robots_blocked")
        goto_line = next(
            (line.strip() for line in err_text.splitlines() if "Page.goto:" in line or "Blocked" in line),
            err_text.splitlines()[0],
        )
        return FetchResult(status="error", error=goto_line[:180])

    full_html = page_res.html or page_res.cleaned_html
    return FetchResult(
        status="ok_html",
        html=full_html,
        content_hash=compute_content_hash(str(page_res.markdown or extract_clean_article_text(full_html, 100_000))),
        via="chromium",
    )


# --- HELPERY LLM (BEZPOŚREDNIE ACOMPLETION + ZLICZANIE TOKENÓW) ---
def _get_api_key() -> str:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("Brak zmiennej środowiskowej GEMINI_API_KEY.")
    return api_key


def _is_retryable_api_error(text: str) -> bool:
    lower = text.lower()
    return any(
        t in lower
        for t in (
            "429", "rate_limit", "ratelimit", "resource_exhausted", "too many requests",
            "503", "502", "504", "serviceunavailable", "high demand", "overloaded", "unavailable",
        )
    )


def _is_daily_quota(text: str) -> bool:
    lower = text.lower()
    return any(t in lower for t in ("perday", "per_day", "daily", "requestsperday"))


def _is_model_not_found(text: str) -> bool:
    lower = text.lower()
    return "404" in lower or "notfounderror" in lower or "no longer available" in lower


def _extract_retry_delay_seconds(error_text: str) -> Optional[float]:
    match = re.search(r"retry in (\d+(?:\.\d+)?)s", error_text, flags=re.IGNORECASE)
    if match:
        return float(match.group(1)) + 2.0
    match_json = re.search(r'"retryDelay"\s*:\s*"(\d+)s"', error_text)
    if match_json:
        return float(match_json.group(1)) + 2.0
    return None


def _parse_json_response(raw_text: str) -> Optional[dict]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return None
    if isinstance(data, list):
        return {"events": data}
    return data if isinstance(data, dict) else None


def _record_usage(response, stats: dict) -> None:
    usage = getattr(response, "usage", None)
    if not usage:
        return
    if isinstance(usage, dict):
        stats["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
        stats["completion_tokens"] += int(usage.get("completion_tokens") or 0)
    else:
        stats["prompt_tokens"] += int(getattr(usage, "prompt_tokens", 0) or 0)
        stats["completion_tokens"] += int(getattr(usage, "completion_tokens", 0) or 0)


async def _call_gemini_json_with_fallback(
    messages: list[dict],
    models: list[str],
    stats: dict,
    tag: str,
    raise_on_all_daily_exhausted: bool = False,
) -> tuple[Optional[dict], bool, str]:
    api_key = _get_api_key()
    transient_error = False
    daily_exhausted_count = 0

    for model_idx, model_name in enumerate(models):
        has_fallback = model_idx < len(models) - 1

        for attempt in range(RETRIES_PER_MODEL):
            try:
                response = await acompletion(
                    model=model_name,
                    api_key=api_key,
                    response_format={"type": "json_object"},
                    messages=messages,
                )
                stats["llm_calls"] += 1
                _record_usage(response, stats)

                content = response.choices[0].message.content or ""
                parsed = _parse_json_response(content)
                if parsed is None:
                    print(f"  [BŁĄD {tag} ({model_name})] Niepoprawny JSON: {content[:120]}")
                    return None, False, model_name
                return parsed, False, model_name

            except Exception as exc:
                error_text = str(exc)

                if _is_model_not_found(error_text):
                    print(f"  [{tag}] Model {model_name} niedostępny (404) — przełączam na zapasowy...")
                    break

                if _is_daily_quota(error_text):
                    daily_exhausted_count += 1
                    if has_fallback:
                        print(f"  [{tag}] Limit dzienny na {model_name} — przełączam na {models[model_idx + 1]}...")
                        break
                    if raise_on_all_daily_exhausted and daily_exhausted_count >= len(models):
                        raise DailyQuotaExhaustedError(error_text)
                    return None, True, model_name

                if _is_retryable_api_error(error_text):
                    transient_error = True
                    if attempt < RETRIES_PER_MODEL - 1:
                        suggested = _extract_retry_delay_seconds(error_text)
                        wait_time = (
                            suggested
                            if suggested
                            else (BASE_BACKOFF_SECONDS * (2**attempt) + random.uniform(1.0, 4.0))
                        )
                        print(
                            f"  [429/503 {tag} {model_name}] Czekam {wait_time:.1f} s "
                            f"(próba {attempt + 1}/{RETRIES_PER_MODEL})..."
                        )
                        await asyncio.sleep(wait_time)
                        continue
                    if has_fallback:
                        print(f"  [{tag}] {model_name} przeciążony — przełączam na {models[model_idx + 1]}...")
                        await asyncio.sleep(2.0)
                        break

                print(f"  [BŁĄD {tag} ({model_name})] {error_text[:180]}")
                if has_fallback:
                    break
                return None, transient_error, model_name

    return None, transient_error, models[-1]


# --- BATCHOWA EKSTRAKCJA LISTY WYDARZEŃ (DO 6 GMIN W 1 ZAPYTANIU) ---
async def extract_batch_events(
    batch_items: list[dict],
    stats: dict,
) -> Optional[list[dict]]:
    today = date.today().isoformat()
    allowed_str = ", ".join(ALLOWED_DISCIPLINES)
    blocks: list[str] = []

    for idx, entry in enumerate(batch_items, start=1):
        site_id = f"S{idx}"
        entry["site_id"] = site_id
        joined = "\n".join(entry["candidates"])
        blocks.append(f"[{site_id}] {entry['url']}\n{joined}")

    payload_text = "\n\n".join(blocks)
    prompt = (
        f"Dzisiaj jest {today}. Z poniższych list wpisów gmin/OSiR wybierz WYŁĄCZNIE zapowiedzi "
        f"nadchodzących wydarzeń sportowych/rekreacyjnych (biegi, turnieje, mecze, rajdy, zawody, zajęcia).\n"
        f"POMIŃ inwestycje/remonty, przetargi, konkursy ofert, relacje/wyniki/sukcesy z przeszłości i komunikaty techniczne.\n"
        f"Zwróć JSON: {{\"events\": [{{\"site_id\": \"S1\", \"title\": \"...\", "
        f"\"article_type\": \"zapowiedz_wydarzenia\", \"event_date\": \"YYYY-MM-DD lub null\", "
        f"\"end_date\": \"YYYY-MM-DD ostatniego dnia, tylko dla wydarzeń wielodniowych, inaczej null\", "
        f"\"time\": \"HH:MM lub null\", \"location\": \"... lub null\", "
        f"\"city\": \"miejscowość wydarzenia w mianowniku lub null\", "
        f"\"discipline\": \"WYŁĄCZNIE jedna wartość z: {allowed_str}\", "
        f"\"url\": \"czysty URL z linii\", \"summary\": \"1 zdanie\"}}]}}.\n"
        f"Nie wpisuj daty publikacji jako event_date. Brak wydarzeń => {{\"events\": []}}.\n\n"
        f"{payload_text}"
    )

    parsed, _, _ = await _call_gemini_json_with_fallback(
        messages=[{"role": "user", "content": prompt}],
        models=TEXT_MODELS,
        stats=stats,
        tag="BATCH",
        raise_on_all_daily_exhausted=True,
    )
    if parsed is None:
        return None
    events = parsed.get("events", [])
    return events if isinstance(events, list) else []


# --- EKSTRAKCJA PODSTRONY (TEKST + PLAKATY Z POMIJANIEM KROKU 2A) ---
def _is_candidate_image_url(url: str, alt: str = "") -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.path.lower().endswith((".svg", ".ico", ".gif")):
        return False
    haystack = f"{url} {alt}".lower()
    return not any(bad in haystack for bad in IGNORED_IMAGE_KEYWORDS)


def _pick_largest_from_srcset(srcset: str) -> Optional[str]:
    best_url, best_width = None, -1
    for part in srcset.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        url = tokens[0]
        width = 0
        if len(tokens) > 1 and tokens[1].endswith("w"):
            try:
                width = int(tokens[1][:-1])
            except ValueError:
                width = 0
        if width >= best_width:
            best_width = width
            best_url = url
    return best_url


def select_poster_candidates_from_html(
    html_content: str,
    base_url: str,
    max_candidates: int = MAX_POSTERS_PER_EVENT,
) -> list[str]:
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup.select("header, footer, nav, aside, .sidebar, .menu, .cookie, #cookie"):
        tag.decompose()

    container = (
        soup.select_one(
            "article, main, .entry-content, .post-content, .article-content, "
            ".news-content, .tresc, #content"
        )
        or soup
    )

    scored: dict[str, float] = {}

    for idx, img in enumerate(container.find_all("img")):
        candidate_urls: list[tuple[str, float]] = []

        parent_a = img.find_parent("a", href=True)
        if parent_a:
            href_url = sanitize_url(parent_a["href"], base_url=base_url)
            if href_url and urlparse(href_url).path.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                candidate_urls.append((href_url, 10.0))

        for attr in ("data-large-file", "data-orig-file", "data-src", "data-lazy-src", "data-original"):
            val = img.get(attr)
            if val and not str(val).startswith("data:"):
                u = sanitize_url(str(val), base_url=base_url)
                if u:
                    candidate_urls.append((u, 5.0))

        for srcset_attr in ("data-srcset", "srcset"):
            if img.get(srcset_attr):
                largest = _pick_largest_from_srcset(str(img[srcset_attr]))
                u = sanitize_url(largest, base_url=base_url)
                if u:
                    candidate_urls.append((u, 4.0))

        src = img.get("src")
        if src and not str(src).startswith("data:"):
            u = sanitize_url(str(src), base_url=base_url)
            if u:
                candidate_urls.append((u, 2.0))

        if not candidate_urls:
            continue

        best_url, base_score = max(candidate_urls, key=lambda x: x[1])
        alt = str(img.get("alt") or "")
        if not _is_candidate_image_url(best_url, alt):
            continue

        haystack = f"{best_url} {alt}".lower()
        keyword_bonus = sum(2.5 for kw in BOOST_IMAGE_KEYWORDS if kw in haystack)
        thumb_penalty = -4.0 if re.search(r"-\d{2,3}x\d{2,3}\.", best_url) else 0.0
        position_bonus = max(0.0, 2.0 - idx * 0.3)

        scored[best_url] = max(scored.get(best_url, -999.0), base_score + keyword_bonus + thumb_penalty + position_bonus)

    for a in container.find_all("a", href=True):
        href_url = sanitize_url(a["href"], base_url=base_url)
        if not href_url or not urlparse(href_url).path.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
            continue
        link_text = a.get_text(" ", strip=True)
        if not _is_candidate_image_url(href_url, link_text):
            continue
        bonus = 8.0 + sum(2.5 for kw in BOOST_IMAGE_KEYWORDS if kw in f"{href_url} {link_text}".lower())
        scored[href_url] = max(scored.get(href_url, -999.0), bonus)

    ranked = sorted(scored.items(), key=lambda kv: kv[1], reverse=True)
    return [url for url, _ in ranked[:max_candidates]]


async def download_posters_as_data_urls(
    candidates: list[str],
    referer: str,
    http_client: httpx.AsyncClient,
    robots_guard: RobotsGuard,
    max_images: int = MAX_POSTERS_PER_EVENT,
) -> list[tuple[str, str]]:
    downloaded: list[tuple[str, str]] = []
    for img_url in candidates:
        if len(downloaded) >= max_images:
            break

        allowed, crawl_delay = await robots_guard.can_fetch(http_client, img_url)
        if not allowed:
            print(f"    [PLAKAT ROBOTS.TXT] Pominięto: {img_url}")
            continue

        await robots_guard.wait_for_domain(img_url, crawl_delay)
        try:
            resp = await http_client.get(img_url, headers={"Referer": referer}, timeout=15.0)
            if resp.status_code != 200:
                continue
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype not in ALLOWED_IMAGE_MIMES:
                continue
            size = len(resp.content)
            if size < MIN_POSTER_BYTES or size > MAX_POSTER_BYTES:
                continue
            mime = "image/jpeg" if ctype == "image/jpg" else ctype
            b64 = base64.b64encode(resp.content).decode("ascii")
            downloaded.append((img_url, f"data:{mime};base64,{b64}"))
        except httpx.HTTPError:
            continue

    return downloaded


async def extract_detail_from_text(
    article_text: str,
    event_title: str,
    stats: dict,
) -> tuple[Optional[EventDetails], bool]:
    today = date.today().isoformat()
    prompt = (
        f"Dzisiaj jest {today}. Artykuł: \"{event_title}\".\n"
        f"Zwróć JSON: {{\"is_upcoming_sport_event\": true/false, \"rejection_reason\": \"... lub null\", "
        f"\"event_date\": \"YYYY-MM-DD lub null\", "
        f"\"end_date\": \"YYYY-MM-DD ostatniego dnia, tylko dla wydarzeń wielodniowych, inaczej null\", "
        f"\"time\": \"HH:MM lub null\", \"location\": \"... lub null\", \"city\": \"miejscowość wydarzenia w mianowniku lub null\", "
        f"\"summary\": \"1 zdanie lub null\"}}.\n"
        f"Ustaw is_upcoming_sport_event=false dla relacji/wyników z przeszłości, sukcesów, remontów/inwestycji, "
        f"przetargów, konkursów ofert i wydarzeń czysto kulturalnych. "
        f"Jeśli tekst tylko odsyła do plakatu/grafiki, zostaw true. Nie podawaj daty publikacji jako event_date.\n\n"
        f"TREŚĆ:\n{article_text}"
    )

    parsed, transient_err, _ = await _call_gemini_json_with_fallback(
        messages=[{"role": "user", "content": prompt}],
        models=TEXT_MODELS,
        stats=stats,
        tag="TEKST",
        raise_on_all_daily_exhausted=True,
    )
    if parsed is None:
        return None, transient_err
    try:
        return EventDetails.model_validate(parsed), False
    except ValidationError:
        return None, False


async def extract_details_from_posters(
    posters: list[tuple[str, str]],
    event_title: str,
    article_snippet: str,
    stats: dict,
) -> tuple[Optional[EventDetails], bool]:
    today = date.today().isoformat()
    context_line = f"Krótki tekst wpisu: \"{article_snippet[:350]}\"\n" if article_snippet else ""
    prompt = (
        f"Dzisiaj jest {today}. Grafiki z wpisu: \"{event_title}\".\n{context_line}"
        f"1. Odczytaj z plakatu napisy z datą, godziną startu i miejscem -> wpisz dosłownie do \"poster_raw_text\".\n"
        f"2. Zwróć JSON: {{\"is_upcoming_sport_event\": true/false, \"rejection_reason\": \"... lub null\", "
        f"\"poster_raw_text\": \"... lub null\", \"event_date\": \"YYYY-MM-DD lub null\", "
        f"\"end_date\": \"YYYY-MM-DD ostatniego dnia, tylko dla wydarzeń wielodniowych, inaczej null\", "
        f"\"time\": \"HH:MM lub null\", \"location\": \"... lub null\", "
        f"\"city\": \"miejscowość wydarzenia w mianowniku lub null\", \"summary\": \"1 zdanie lub null\"}}.\n"
        f"Ustaw is_upcoming_sport_event=false dla relacji z przeszłości, remontów lub nie-sportu. Nie zgaduj."
    )

    content_blocks: list[dict] = [{"type": "text", "text": prompt}]
    for _, data_url in posters:
        content_blocks.append({"type": "image_url", "image_url": {"url": data_url}})

    parsed, transient_err, used_model = await _call_gemini_json_with_fallback(
        messages=[{"role": "user", "content": content_blocks}],
        models=POSTER_MODELS,
        stats=stats,
        tag="PLAKAT",
        raise_on_all_daily_exhausted=False,
    )
    if parsed is None:
        return None, transient_err

    try:
        details = EventDetails.model_validate(parsed)
        if details.poster_raw_text:
            print(f"    [PLAKAT OCR ({used_model})] Odczytano: {details.poster_raw_text}")
        return details, False
    except ValidationError:
        return None, False


def _merge_details(event: SportEvent, details: EventDetails) -> None:
    if not event.event_date and details.event_date:
        event.event_date = details.event_date
    if not event.end_date:
        event.end_date = validate_end_date(event.event_date, details.end_date) or infer_end_date(
            event.event_date, details.summary, details.poster_raw_text
        )
    if not event.time and details.time:
        event.time = details.time
    if not event.location and details.location:
        event.location = details.location
    if not event.city and details.city:
        event.city = details.city
    if details.summary and len(details.summary.strip()) > len((event.summary or "").strip()):
        event.summary = details.summary.strip()
    if event.discipline == "inne":
        inferred = normalize_discipline(f"{details.summary or ''} {details.poster_raw_text or ''}")
        if inferred != "inne":
            event.discipline = inferred


async def enrich_event_from_detail_page(
    event: SportEvent,
    http_client: httpx.AsyncClient,
    lazy_crawler: LazyCrawler,
    detail_crawler_cfg: CrawlerRunConfig,
    robots_guard: RobotsGuard,
    stats: dict,
) -> tuple[bool, bool, bool]:
    if not event.url:
        return False, True, False

    if not await asyncio.to_thread(is_domain_resolvable, event.url):
        print(f"    [BŁĄD DNS] Nieosiągalna podstrona: {event.url}")
        return False, True, False

    print(f"    -> Sprawdzam podstronę: {event.url}")
    fetch_res = await fetch_page_hybrid(
        url=event.url,
        http_client=http_client,
        lazy_crawler=lazy_crawler,
        crawler_cfg=detail_crawler_cfg,
        robots_guard=robots_guard,
        saved_state=None,
        allow_wp_rss=False,
    )
    if fetch_res.status == "robots_blocked":
        print(f"    [ROBOTS.TXT] Podstrona zablokowana — pomijam: {event.url}")
        return False, True, False
    if fetch_res.status != "ok_html" or not fetch_res.html:
        print(f"    [BŁĄD] Nie udało się pobrać podstrony ({fetch_res.error}).")
        return False, True, False

    article_text = extract_clean_article_text(fetch_res.html)
    candidates = select_poster_candidates_from_html(fetch_res.html, event.url)
    had_transient_error = False
    did_llm = False

    skip_text_step = len(article_text) < SHORT_ARTICLE_POSTER_THRESHOLD and bool(candidates)
    if skip_text_step:
        stats["skipped_text_step"] += 1
        print(f"    [SKIP 2A] Krótki wpis ({len(article_text)} zn.) z plakatem — przechodzę od razu do OCR.")
    elif article_text:
        details, err = await extract_detail_from_text(article_text, event.title, stats)
        did_llm = True
        if err:
            had_transient_error = True
        elif details:
            if not details.is_upcoming_sport_event:
                print(f"    [ODFILTROWANO] {details.rejection_reason or 'to nie zapowiedź wydarzenia'}")
                return True, False, False
            _merge_details(event, details)

        if is_past_event(event_last_day(event)):
            print(f"    [ODFILTROWANO] Wydarzenie już się odbyło ({event_last_day(event)}).")
            return True, False, False

    still_missing = not (event.event_date and event.time and event.location)
    if still_missing and candidates:
        posters = await download_posters_as_data_urls(
            candidates, referer=event.url, http_client=http_client, robots_guard=robots_guard
        )
        if posters:
            poster_names = ", ".join(os.path.basename(urlparse(u).path) or u for u, _ in posters)
            print(f"    -> Analizuję plakaty ({len(posters)}): {poster_names}")
            if did_llm:
                await asyncio.sleep(random.uniform(*DELAY_AFTER_LLM_CALL))

            poster_details, poster_err = await extract_details_from_posters(
                posters, event.title, article_text, stats
            )
            stats["poster_reads"] += 1
            did_llm = True
            if poster_err:
                had_transient_error = True

            if poster_details:
                if not poster_details.is_upcoming_sport_event:
                    print(
                        f"    [ODFILTROWANO PO PLAKACIE] "
                        f"{poster_details.rejection_reason or 'to nie zapowiedź wydarzenia'}"
                    )
                    return True, False, False

                _merge_details(event, poster_details)
                print(
                    f"    [PLAKAT OK] data={event.event_date}, "
                    f"godz={event.time}, miejsce={event.location}"
                )

                if is_past_event(event_last_day(event)):
                    print(f"    [ODFILTROWANO PO PLAKACIE] Data z przeszłości ({event_last_day(event)}).")
                    return True, False, False

    return did_llm, True, had_transient_error


# --- PRZETWARZANIE PACZKI GMIN (FLUSH BATCH) ---
async def flush_batch(
    batch_items: list[dict],
    conn: sqlite3.Connection,
    http_client: httpx.AsyncClient,
    lazy_crawler: LazyCrawler,
    detail_crawler_cfg: CrawlerRunConfig,
    robots_guard: RobotsGuard,
    stats: dict,
) -> None:
    if not batch_items:
        return

    total_cands = sum(len(x["candidates"]) for x in batch_items)
    print(f"\n=== [BATCH LLM] Analizuję {len(batch_items)} stron ({total_cands} kandydatów) w 1 zapytaniu ===")

    raw_events = await extract_batch_events(batch_items, stats)
    if raw_events is None:
        print("  [BATCH BŁĄD] Nie zapisano hashy stron z tej paczki — zostaną ponowione później.\n")
        return

    by_site_id = {entry["site_id"]: entry for entry in batch_items}
    by_domain = {_base_domain(entry["url"]): entry for entry in batch_items}
    events_per_site: dict[str, list[SportEvent]] = {entry["url"]: [] for entry in batch_items}

    for item in raw_events:
        if not isinstance(item, dict):
            continue
        try:
            event = SportEvent.model_validate(item)
        except ValidationError:
            continue

        target_entry = by_site_id.get((event.site_id or "").strip().upper())
        if target_entry is None and event.url:
            target_entry = by_domain.get(_base_domain(event.url))
        if target_entry is None:
            continue

        source_url = target_entry["url"]
        if event.article_type != "zapowiedz_wydarzenia":
            stats["rejected_events"] += 1
            print(f"  [POMINIĘTO TYP={event.article_type}] {event.title}")
            continue

        event.url = sanitize_url(event.url, base_url=source_url)
        if has_past_year_in_url(event.url):
            stats["rejected_events"] += 1
            print(f"  [POMINIĘTO ARCHIWUM URL] {event.title}")
            continue

        base_clean = source_url.split("#")[0].rstrip("/")
        event_clean = (event.url or "").split("#")[0].rstrip("/")
        has_distinct_url = bool(event_clean) and event_clean != base_clean

        if is_past_event(event_last_day(event)):
            if not has_distinct_url:
                stats["rejected_events"] += 1
                print(f"  [POMINIĘTO PRZESZŁE={event_last_day(event)}] {event.title}")
                continue
            event.event_date = None
            event.end_date = None

        events_per_site[source_url].append(event)

    for entry in batch_items:
        source_url = entry["url"]
        site_events = events_per_site[source_url]
        new_on_page = 0
        updated_on_page = 0
        details_fetched = 0
        page_had_transient_error = False
        base_clean = source_url.split("#")[0].rstrip("/")

        for event in site_events:
            if upsert_event(conn, event, source_url):
                new_on_page += 1
            else:
                updated_on_page += 1

        for event in site_events:
            needs_details = not (event.event_date and event.time and event.location)
            event_clean = (event.url or "").split("#")[0].rstrip("/")
            has_distinct_url = bool(event_clean) and event_clean != base_clean

            if needs_details and has_distinct_url and details_fetched < MAX_DETAIL_PAGES_PER_SITE:
                await asyncio.sleep(random.uniform(*DELAY_AFTER_LLM_CALL))
                did_llm, keep_event, transient_err = await enrich_event_from_detail_page(
                    event, http_client, lazy_crawler, detail_crawler_cfg, robots_guard, stats
                )
                if did_llm:
                    details_fetched += 1
                if transient_err:
                    page_had_transient_error = True

                if not keep_event:
                    delete_event(conn, event, source_url)
                    stats["rejected_events"] += 1
                    if new_on_page > 0:
                        new_on_page -= 1
                elif did_llm:
                    upsert_event(conn, event, source_url)

        if not page_had_transient_error:
            save_page_state(conn, source_url, entry["content_hash"], entry.get("etag"), entry.get("last_modified"))
        else:
            print(f"  [INFO] Nie zapisano hasha dla {source_url} (chwilowy błąd API).")

        stats["new_events"] += new_on_page
        stats["updated_events"] += updated_on_page
        print(f"  [{entry['site_id']} OK] {source_url} -> nowe={new_on_page}, zakt={updated_on_page}, podstron={details_fetched}")

    print("=== [KONIEC BATCHA] ===\n")
    await asyncio.sleep(random.uniform(*DELAY_AFTER_LLM_CALL))


# --- GŁÓWNA PĘTLA SCRAPERA ---
async def scrape_municipalities(urls: list[str]):
    conn = init_db(DB_PATH)
    robots_guard = RobotsGuard(BOT_USER_AGENT)

    browser_cfg = BrowserConfig(
        headless=True,
        verbose=False,
        user_agent=BOT_USER_AGENT,
        text_mode=True,
        extra_args=["--ignore-certificate-errors"],
    )
    lazy_crawler = LazyCrawler(browser_cfg)

    list_crawler_cfg = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        check_robots_txt=True,
        excluded_tags=["nav", "footer", "header", "aside"],
        word_count_threshold=10,
        delay_before_return_html=SPA_JS_DELAY_SECONDS,
        verbose=False,
    )
    detail_crawler_cfg = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        check_robots_txt=True,
        excluded_tags=["nav", "footer"],
        word_count_threshold=5,
        delay_before_return_html=1.0,
        verbose=False,
    )

    stats = {
        "not_modified_304": 0,
        "skipped_hash": 0,
        "prefilter_skipped": 0,
        "robots_blocked": 0,
        "llm_calls": 0,
        "poster_reads": 0,
        "skipped_text_step": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "new_events": 0,
        "updated_events": 0,
        "rejected_events": 0,
    }

    print(f"User-Agent: {BOT_USER_AGENT}")
    print(
        f"Tryb oszczędny aktywny: pre-filtr + batching ({BATCH_SITES_PER_LLM_CALL} stron/call) "
        f"+ httpx/304/WP-RSS + leniwy Chromium (text_mode) + robots.txt + normalizacja dyscyplin"
    )

    pending_batch: list[dict] = []

    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            headers={"User-Agent": BOT_USER_AGENT},
            verify=False,
        ) as http_client:
            for idx, raw_url in enumerate(urls, start=1):
                url = sanitize_url(raw_url)
                if not url:
                    continue

                if not await asyncio.to_thread(is_domain_resolvable, url):
                    print(f"[{idx}/{len(urls)}] [BŁĄD DNS] {url}")
                    record_source_failure(conn, url)
                    continue

                saved_state = get_page_state(conn, url)
                print(f"[{idx}/{len(urls)}] Sprawdzam: {url}")

                fetch_res = await fetch_page_hybrid(
                    url=url,
                    http_client=http_client,
                    lazy_crawler=lazy_crawler,
                    crawler_cfg=list_crawler_cfg,
                    robots_guard=robots_guard,
                    saved_state=saved_state,
                    allow_wp_rss=True,
                )

                if fetch_res.status == "robots_blocked":
                    print("  [ROBOTS.TXT] Dostęp zabroniony — oznaczam i pomijam.")
                    mark_source_robots_blocked(conn, url)
                    stats["robots_blocked"] += 1
                    continue

                if fetch_res.status == "error":
                    print(f"  [BŁĄD POBIERANIA] {fetch_res.error}")
                    record_source_failure(conn, url)
                    continue

                reset_source_failures(conn, url)

                if fetch_res.status == "not_modified":
                    mark_page_checked(conn, url)
                    stats["not_modified_304"] += 1
                    print("  [HTTP 304] Brak zmian od ostatniej wizyty (0 bajtów, 0 tokenów).")
                    if idx < len(urls):
                        await asyncio.sleep(random.uniform(*DELAY_BETWEEN_FAST_PAGES))
                    continue

                if saved_state and saved_state["content_hash"] == fetch_res.content_hash:
                    mark_page_checked(conn, url)
                    stats["skipped_hash"] += 1
                    print(f"  [HASH OK ({fetch_res.via})] Treść bez zmian (0 tokenów).")
                    if idx < len(urls):
                        await asyncio.sleep(random.uniform(*DELAY_BETWEEN_FAST_PAGES))
                    continue

                if fetch_res.status == "ok_candidates":
                    candidates = fetch_res.candidates
                else:
                    candidates = extract_sport_candidates_compact(fetch_res.html, url)

                if not candidates:
                    save_page_state(
                        conn, url, fetch_res.content_hash, fetch_res.etag, fetch_res.last_modified
                    )
                    stats["prefilter_skipped"] += 1
                    print(f"  [PRE-FILTR 0 TOKENÓW ({fetch_res.via})] Brak słów sportowych — pomijam LLM.")
                    if idx < len(urls):
                        await asyncio.sleep(random.uniform(*DELAY_BETWEEN_FAST_PAGES))
                    continue

                print(f"  [KOLEJKA ({fetch_res.via})] Znaleziono {len(candidates)} kandydatów sportowych -> dodano do batcha.")
                pending_batch.append({
                    "url": url,
                    "candidates": candidates,
                    "content_hash": fetch_res.content_hash,
                    "etag": fetch_res.etag,
                    "last_modified": fetch_res.last_modified,
                })

                if len(pending_batch) >= BATCH_SITES_PER_LLM_CALL:
                    await flush_batch(
                        pending_batch, conn, http_client, lazy_crawler,
                        detail_crawler_cfg, robots_guard, stats,
                    )
                    pending_batch = []

            if pending_batch:
                await flush_batch(
                    pending_batch, conn, http_client, lazy_crawler,
                    detail_crawler_cfg, robots_guard, stats,
                )

    except DailyQuotaExhaustedError:
        print("\n[STOP] Wyczerpano dzienny limit (RPD) wszystkich modeli. Zapisano zebrane wydarzenia.")
    except KeyboardInterrupt:
        print("\n[STOP] Przerwano ręcznie.")
    finally:
        await lazy_crawler.close()
        normalize_db_disciplines(conn)
        backfill_end_dates(conn)
        located = backfill_event_locations(conn)
        if located:
            print(f"[GEO] Uzupełniono współrzędne dla {located} wydarzeń.")
        total_exported = export_db_to_json(conn, OUTPUT_JSON)
        conn.close()
        total_tokens = stats["prompt_tokens"] + stats["completion_tokens"]
        print(
            f"\nPodsumowanie:"
            f"\n  Pominięte (0 tokenów): HTTP 304={stats['not_modified_304']}, "
            f"ten sam hash={stats['skipped_hash']}, pre-filtr={stats['prefilter_skipped']}, "
            f"robots.txt={stats['robots_blocked']}"
            f"\n  Wywołania LLM: {stats['llm_calls']} (w tym plakaty={stats['poster_reads']}, "
            f"pominięte Kroki 2A={stats['skipped_text_step']})"
            f"\n  Zużyte tokeny: {total_tokens:,} (wejście={stats['prompt_tokens']:,}, wyjście={stats['completion_tokens']:,})"
            f"\n  Wydarzenia: nowe={stats['new_events']}, zaktualizowane={stats['updated_events']}, "
            f"odfiltrowane={stats['rejected_events']}"
        )
        print(f"Zapisano łącznie {total_exported} wydarzeń do: {OUTPUT_JSON}")


if __name__ == "__main__":
    MUNICIPAL_URLS = load_urls_from_db(DB_PATH, batch_limit=BATCH_LIMIT)

    if MUNICIPAL_URLS:
        print(f"Załadowano {len(MUNICIPAL_URLS)} stron z bazy SQLite.")
    else:
        print("Tabela 'sources' jest pusta — uruchamiam scraper na liście FALLBACK_URLS.")
        MUNICIPAL_URLS = FALLBACK_URLS

    asyncio.run(scrape_municipalities(MUNICIPAL_URLS))