"""Ustalanie miasta i współrzędnych (city, lat, lon) wydarzeń.

Kolejność ustalania miasta:
  1. pole ``city`` zwrócone przez LLM,
  2. dopasowanie nazw miast z GAZETTEER w location / title / summary (z odmianą),
  3. domena URL wydarzenia lub strony źródłowej (np. goldap.pl -> Gołdap),
  4. nazwa gminy z tabeli ``sources`` (z Wikidata).

Współrzędne:
  1. wbudowany słownik GAZETTEER (bez sieci),
  2. cache w tabeli ``geocode_cache`` (także zapamiętane "nie znaleziono"),
  3. Wikidata (P625), z preferencją miejscowości w województwie VOIVODESHIP_QID.

Uzupełnienie lokalizacji w istniejącej bazie (bez scrapowania): python clean_data.py
"""

import os
import re
import sqlite3
import time
import unicodedata
from datetime import datetime
from typing import Optional
from urllib.parse import urlparse

import httpx

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("SCRAPER_DB_PATH", os.path.join(BASE_DIR, "wydarzenia.db"))

CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "kontakt-nie-ustawiono@example.com")
GEOCODER_USER_AGENT = f"GminySportEventsAggregator/2.1 geocoder (+mailto:{CONTACT_EMAIL})"

WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"
VOIVODESHIP_QID = "Q54184"            # woj. warmińsko-mazurskie; None = bez preferencji regionu
POLAND_QID = "Q36"
WIKIDATA_MIN_INTERVAL = 1.0            # s między zapytaniami (etykieta sieciowa)
NEGATIVE_CACHE_DAYS = 30               # po ilu dniach ponowić zapytanie, które nic nie znalazło

# nazwa -> (lat, lon, odmiany/przymiotniki bez polskich znaków, fragmenty domen)
GAZETTEER: dict[str, tuple[float, float, tuple[str, ...], tuple[str, ...]]] = {
    "Bartoszyce": (54.2539, 20.8092, ("bartoszyce", "bartoszycach", "bartoszyc"), ("bartoszyce",)),
    "Biała Piska": (53.6125, 22.0633, ("biala piska", "bialej piskiej"), ("bialapiska",)),
    "Biskupiec": (53.8650, 20.9567, ("biskupiec", "biskupcu", "biskupca"), ("biskupiec",)),
    "Bisztynek": (54.0864, 20.9017, ("bisztynek", "bisztynku"), ("bisztynek",)),
    "Braniewo": (54.3797, 19.8228, ("braniewo", "braniewie", "braniewa"), ("braniewo",)),
    "Dobre Miasto": (53.9878, 20.3972, ("dobre miasto", "dobrym miescie", "dobrego miasta"), ("dobremiasto",)),
    "Działdowo": (53.2369, 20.1700, ("dzialdowo", "dzialdowie", "dzialdowa"), ("dzialdowo",)),
    "Elbląg": (54.1561, 19.4045, ("elblag", "elblagu", "elblaga", "elblaski", "elblaska", "elblaskiej"), ("elblag",)),
    "Ełk": (53.8281, 22.3647, ("elk", "elku", "elcki", "elcka", "elckiej"), ("elk",)),
    "Frombork": (54.3578, 19.6806, ("frombork", "fromborku"), ("frombork",)),
    "Giżycko": (54.0381, 21.7661, ("gizycko", "gizycku", "gizycka", "gizycki", "gizyckim"), ("gizycko",)),
    "Gołdap": (54.3133, 22.3036, ("goldap", "goldapi", "goldapska", "goldapski"), ("goldap",)),
    "Górowo Iławeckie": (54.2847, 20.4931, ("gorowo ilaweckie", "gorowie ilaweckim"), ("gorowoilaweckie",)),
    "Iława": (53.5961, 19.5683, ("ilawa", "ilawie", "ilawy"), ("ilawa",)),
    "Jeziorany": (53.9667, 20.7500, ("jeziorany", "jezioranach"), ("jeziorany",)),
    "Kętrzyn": (54.0767, 21.3753, ("ketrzyn", "ketrzynie", "ketrzyna"), ("ketrzyn",)),
    "Kisielice": (53.6064, 19.2647, ("kisielice", "kisielicach"), ("kisielice",)),
    "Korsze": (54.1667, 21.1333, ("korsze", "korszach"), ("korsze",)),
    "Lidzbark": (53.2633, 19.8256, ("lidzbark welski", "lidzbarku welskim"), ("lidzbarkwelski",)),
    "Lidzbark Warmiński": (54.1258, 20.5808, ("lidzbark warminski", "lidzbarku warminskim"), ("lidzbarkwarminski",)),
    "Lubawa": (53.5050, 19.7480, ("lubawa", "lubawie", "lubawy"), ("lubawa",)),
    "Mikołajki": (53.8031, 21.5714, ("w mikolajkach",), ("mikolajki",)),
    "Miłomłyn": (53.7631, 19.8364, ("milomlyn", "milomlynie"), ("milomlyn",)),
    "Młynary": (54.1883, 19.7272, ("mlynary", "mlynarach"), ("mlynary",)),
    "Morąg": (53.9161, 19.9289, ("morag", "moragu"), ("morag",)),
    "Mrągowo": (53.8642, 21.3053, ("mragowo", "mragowie", "mragowa"), ("mragowo",)),
    "Nidzica": (53.3592, 20.4281, ("nidzica", "nidzicy"), ("nidzica",)),
    "Nowe Miasto Lubawskie": (53.4211, 19.5958, ("nowe miasto lubawskie", "nowym miescie lubawskim"), ("umnowemiasto",)),
    "Olecko": (54.0336, 22.5050, ("olecko", "olecku", "olecka"), ("olecko",)),
    "Olsztyn": (53.7784, 20.4801, ("olsztyn", "olsztynie", "olsztyna", "olsztynski"), ("olsztyn",)),
    "Olsztynek": (53.5853, 20.2847, ("olsztynek", "olsztynku"), ("olsztynek",)),
    "Orneta": (54.1147, 20.1311, ("orneta", "ornecie"), ("orneta",)),
    "Orzysz": (53.8086, 21.9442, ("orzysz", "orzyszu"), ("orzysz",)),
    "Ostróda": (53.6969, 19.9647, ("ostroda", "ostrodzie", "ostrody"), ("ostroda",)),
    "Pasłęk": (54.0617, 19.6597, ("paslek", "pasleku", "pasleka"), ("paslek",)),
    "Pasym": (53.6500, 20.8000, ("pasym", "pasymiu"), ("pasym",)),
    "Pieniężno": (54.2369, 20.1275, ("pieniezno", "pienieznie"), ("pieniezno",)),
    "Pisz": (53.6275, 21.8125, ("pisz", "piszu"), ("pisz",)),
    "Reszel": (54.0506, 21.1467, ("reszel", "reszlu"), ("reszel",)),
    "Ruciane-Nida": (53.6400, 21.5350, ("ruciane-nida", "ruciane nida", "rucianem-nidzie"), ("ruciane-nida",)),
    "Ryn": (53.9378, 21.5436, ("ryn", "rynie"), ("ryn",)),
    "Susz": (53.7186, 19.3378, ("susz", "suszu"), ("susz",)),
    "Szczytno": (53.5628, 20.9853, ("szczytno", "szczytnie", "szczytna"), ("szczytno",)),
    "Tolkmicko": (54.3203, 19.5308, ("tolkmicko", "tolkmicku"), ("tolkmicko",)),
    "Węgorzewo": (54.2156, 21.7389, ("wegorzewo", "wegorzewie", "wegorzewa", "wegorzewska", "wegorzewski"), ("wegorzewo",)),
    "Wielbark": (53.3989, 20.9481, ("wielbark", "wielbarku"), ("wielbark",)),
    "Zalewo": (53.8456, 19.6036, ("zalewo", "zalewie"), ("zalewo",)),
}

_CITY_PREFIX_RE = re.compile(r"^(gmina|gminy|miasto|miasta|m\.|wies|wieś|osiedle|powiat)\s+", re.IGNORECASE)
_wikidata_last_call = 0.0


def normalize(text: str) -> str:
    """Małe litery, bez polskich znaków."""
    text = text.lower().replace("ł", "l")
    text = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


_ALIAS_PATTERNS = [
    (name, re.compile(r"(?<![a-z])(" + "|".join(re.escape(a) for a in aliases) + r")(?![a-z])"))
    for name, (_, _, aliases, _) in GAZETTEER.items()
]


def find_city_in_text(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    norm = normalize(text)
    for name, pattern in _ALIAS_PATTERNS:
        if pattern.search(norm):
            return name
    return None


def find_city_in_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    host = normalize(urlparse(url).hostname or "")
    parts = host.split(".")
    for name, (_, _, _, domains) in GAZETTEER.items():
        for d in domains:
            if any(p == d or (len(d) >= 4 and p.endswith(d)) for p in parts):
                return name
    return None


def clean_city_name(raw: Optional[str]) -> Optional[str]:
    """Porządkuje nazwę miejscowości z LLM / tabeli sources; None, jeśli wygląda na śmieci."""
    if not raw or not isinstance(raw, str):
        return None
    text = re.sub(r"\s+", " ", raw).strip(" ,.;:-")
    text = _CITY_PREFIX_RE.sub("", text).strip()
    if not text or len(text) > 50 or re.fullmatch(r"Q\d+", text) or any(ch.isdigit() for ch in text):
        return None
    if normalize(text) in {"null", "brak", "online", "polska", "nieznane", "nieokreslone"}:
        return None
    # dopasuj do kanonicznej nazwy (np. "Węgorzewie" -> "Węgorzewo")
    return find_city_in_text(text) or text


def _city_from_sources_table(conn: sqlite3.Connection, source_page: Optional[str]) -> Optional[str]:
    if not source_page:
        return None
    try:
        row = conn.execute(
            "SELECT name FROM sources WHERE url = ? AND origin = 'wikidata'", (source_page,)
        ).fetchone()
    except sqlite3.OperationalError:  # brak tabeli sources
        return None
    return clean_city_name(row[0]) if row else None


def resolve_city(
    conn: Optional[sqlite3.Connection],
    *,
    llm_city: Optional[str],
    location: Optional[str],
    title: Optional[str],
    summary: Optional[str],
    url: Optional[str],
    source_page: Optional[str],
) -> Optional[str]:
    return (
        clean_city_name(llm_city)
        or find_city_in_text(location)
        or find_city_in_text(title)
        or find_city_in_text(summary)
        or find_city_in_url(url)
        or find_city_in_url(source_page)
        or (_city_from_sources_table(conn, source_page) if conn is not None else None)
    )


# --- WSPÓŁRZĘDNE ---
def init_geocode_cache(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS geocode_cache (
            query TEXT PRIMARY KEY,
            lat REAL,
            lon REAL,
            wikidata_id TEXT,
            checked_at TEXT NOT NULL
        )
        """
    )


def _parse_wkt_point(wkt: str) -> Optional[tuple[float, float]]:
    # Wikidata zwraca "Point(lon lat)"
    match = re.search(r"Point\(\s*([-\d.]+)\s+([-\d.]+)\s*\)", wkt or "")
    if not match:
        return None
    lon, lat = float(match.group(1)), float(match.group(2))
    return lat, lon


def _build_sparql(city: str) -> str:
    label = city.replace("\\", "\\\\").replace('"', '\\"')
    region = (
        f"OPTIONAL {{ ?item wdt:P131+ wd:{VOIVODESHIP_QID} . BIND(1 AS ?inRegion) }}"
        if VOIVODESHIP_QID
        else ""
    )
    return f"""
    SELECT ?item ?coord ?pop ?inRegion WHERE {{
      ?item rdfs:label "{label}"@pl ;
            wdt:P17 wd:{POLAND_QID} ;
            wdt:P625 ?coord .
      OPTIONAL {{ ?item wdt:P1082 ?pop }}
      {region}
    }}
    ORDER BY DESC(?inRegion) DESC(?pop)
    LIMIT 1
    """


def geocode_wikidata(city: str, client: httpx.Client) -> Optional[tuple[float, float, str]]:
    """Zwraca (lat, lon, QID) albo None. Rzuca httpx.HTTPError przy błędzie sieci."""
    global _wikidata_last_call
    wait = WIKIDATA_MIN_INTERVAL - (time.monotonic() - _wikidata_last_call)
    if wait > 0:
        time.sleep(wait)
    _wikidata_last_call = time.monotonic()

    response = client.post(
        WIKIDATA_SPARQL_URL,
        data={"query": _build_sparql(city)},
        headers={"Accept": "application/sparql-results+json", "User-Agent": GEOCODER_USER_AGENT},
        timeout=30.0,
    )
    response.raise_for_status()
    bindings = response.json().get("results", {}).get("bindings", [])
    if not bindings:
        return None
    point = _parse_wkt_point(bindings[0].get("coord", {}).get("value", ""))
    if not point:
        return None
    qid = bindings[0].get("item", {}).get("value", "").rsplit("/", 1)[-1]
    return point[0], point[1], qid


def get_coordinates(
    conn: sqlite3.Connection,
    city: Optional[str],
    client: Optional[httpx.Client] = None,
) -> Optional[tuple[float, float]]:
    """Słownik -> cache -> Wikidata (tylko gdy podano klienta HTTP)."""
    if not city:
        return None
    if city in GAZETTEER:
        lat, lon, _, _ = GAZETTEER[city]
        return lat, lon

    key = normalize(city)
    row = conn.execute("SELECT lat, lon, checked_at FROM geocode_cache WHERE query = ?", (key,)).fetchone()
    if row is not None:
        if row[0] is not None:
            return row[0], row[1]
        age_days = (datetime.now() - datetime.fromisoformat(row[2])).days
        if age_days < NEGATIVE_CACHE_DAYS:
            return None

    if client is None:
        return None
    try:
        found = geocode_wikidata(city, client)
    except (httpx.HTTPError, ValueError) as exc:
        print(f"  [GEO] Błąd Wikidata dla '{city}': {exc}")
        return None  # nie zapisujemy w cache – spróbujemy przy kolejnym uruchomieniu

    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO geocode_cache (query, lat, lon, wikidata_id, checked_at) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(query) DO UPDATE SET
            lat = excluded.lat, lon = excluded.lon,
            wikidata_id = excluded.wikidata_id, checked_at = excluded.checked_at
        """,
        (key, found[0] if found else None, found[1] if found else None, found[2] if found else None, now),
    )
    conn.commit()
    if found:
        print(f"  [GEO] {city} -> {found[0]:.4f}, {found[1]:.4f} ({found[2]})")
        return found[0], found[1]
    print(f"  [GEO] Nie znaleziono współrzędnych dla '{city}'")
    return None


def backfill_event_locations(conn: sqlite3.Connection, use_network: bool = True) -> int:
    """Uzupełnia city/lat/lon w wydarzeniach, które ich nie mają. Zwraca liczbę uzupełnionych."""
    init_geocode_cache(conn)
    rows = conn.execute(
        """
        SELECT event_key, city, location, title, summary, url, source_page
        FROM events WHERE lat IS NULL OR lon IS NULL OR city IS NULL
        """
    ).fetchall()
    if not rows:
        return 0

    updated = 0
    client = httpx.Client() if use_network else None
    try:
        for event_key, city, location, title, summary, url, source_page in rows:
            resolved = resolve_city(
                conn, llm_city=city, location=location, title=title,
                summary=summary, url=url, source_page=source_page,
            )
            coords = get_coordinates(conn, resolved, client)
            if resolved is None:
                continue
            conn.execute(
                "UPDATE events SET city = ?, lat = ?, lon = ? WHERE event_key = ?",
                (resolved, coords[0] if coords else None, coords[1] if coords else None, event_key),
            )
            if coords:
                updated += 1
        conn.commit()
    finally:
        if client is not None:
            client.close()
    return updated

