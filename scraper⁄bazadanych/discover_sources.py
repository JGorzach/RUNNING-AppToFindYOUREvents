import asyncio
import os
import random
import re
import socket
import sqlite3
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

# Wczytywanie CONTACT_EMAIL z pliku .env (jeśli zainstalowano python-dotenv)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# --- ŚCIEŻKI I KONFIGURACJA ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "wydarzenia.db")
PREVIEW_TXT = os.path.join(BASE_DIR, "zrodla_podglad.txt")
MANUAL_SEEDS_TXT = os.path.join(BASE_DIR, "moje_zrodla.txt")

# Region: woj. warmińsko-mazurskie (Q54184 / PL-28). Ustaw None w obu polach dla całej Polski.
VOIVODESHIP_QID = "Q54184"
VOIVODESHIP_ISO = "PL-28"

ALLOWED_TLDS = (".pl", ".eu")

# Uczciwy User-Agent z kontaktem z pliku .env (bez słowa "Bot", żeby nie wyzwalać prostych WAF-ów)
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "kontakt-nie-ustawiono@example.com")
USER_AGENT = f"GminySportEventsAggregator/1.3 (+mailto:{CONTACT_EMAIL})"

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://lz4.overpass-api.de/api/interpreter",
    "https://z.overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]

MAX_CONCURRENCY = 6
REQUEST_TIMEOUT = 12.0
POLITE_DELAY_RANGE = (0.8, 1.6)
MAX_CRAWL_DELAY = 15.0

IGNORED_DOMAINS = (
    "facebook.com", "fb.com", "instagram.com", "youtube.com", "youtu.be",
    "tiktok.com", "twitter.com", "x.com", "wikipedia.org", "booking.com",
    "google.com", "goo.gl", "bip.", "bip-", "gov.pl", "zdrofit.pl", "cityfit.pl",
    "aftermarket.pl", "premium.pl", "sedo.com", "nazwa.pl", "home.pl",
)
IGNORED_EXTENSIONS = (
    ".pdf", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg",
    ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".mp4", ".xml",
)
PARKED_PAGE_MARKERS = (
    "domena na sprzedaż", "domain for sale", "buy this domain",
    "domena została zarejestrowana", "strona w budowie", "under construction",
    "aftermarket.pl", "sedoparking", "casino", "gambling",
)
LINKED_UNIT_KEYWORDS = ("osir", "mosir", "csir", "gosir", "gok", "mgok", "mok", "ckis", "gokis")


# --- OBSŁUGA ROBOTS.TXT (Z CACHE NA DOMENĘ I CRAWL-DELAY) ---
class RobotsCache:
    def __init__(self, user_agent: str):
        self.user_agent = user_agent
        # origin -> (RobotFileParser | None, crawl_delay, is_restricted_error)
        self._cache: dict[str, tuple[Optional[RobotFileParser], float, bool]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _origin(self, url: str) -> str:
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}".lower()

    async def _load_origin(
        self, client: httpx.AsyncClient, origin: str
    ) -> tuple[Optional[RobotFileParser], float, bool]:
        if origin in self._cache:
            return self._cache[origin]

        lock = self._locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin in self._cache:
                return self._cache[origin]

            robots_url = f"{origin}/robots.txt"
            try:
                resp = await client.get(robots_url, follow_redirects=True, timeout=8.0)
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
                    # Brak pliku robots.txt (np. 404) = domyślne zezwolenie
                    entry = (None, 0.0, False)
            except httpx.HTTPError:
                entry = (None, 0.0, False)

            self._cache[origin] = entry
            return entry

    async def check(
        self, client: httpx.AsyncClient, url: str
    ) -> tuple[bool, float, Optional[RobotFileParser]]:
        """Zwraca (czy_dozwolone, crawl_delay_s, obiekt_RobotFileParser)."""
        origin = self._origin(url)
        rp, delay, restricted = await self._load_origin(client, origin)
        if restricted:
            return False, 0.0, None
        if rp is None:
            return True, delay, None
        return rp.can_fetch(self.user_agent, url), delay, rp


# --- BAZA DANYCH (SQLite) ---
def init_sources_table(db_path: str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sources (
            url TEXT PRIMARY KEY,
            homepage_url TEXT NOT NULL,
            name TEXT,
            source_type TEXT NOT NULL,
            origin TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            fail_count INTEGER NOT NULL DEFAULT 0,
            last_verified TEXT NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def save_source(
    conn: sqlite3.Connection,
    url: str,
    homepage_url: str,
    name: str,
    source_type: str,
    origin: str,
) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        """
        INSERT INTO sources (url, homepage_url, name, source_type, origin, status, fail_count, last_verified)
        VALUES (?, ?, ?, ?, ?, 'active', 0, ?)
        ON CONFLICT(url) DO UPDATE SET
            homepage_url = excluded.homepage_url,
            name = COALESCE(NULLIF(excluded.name, ''), sources.name),
            status = CASE WHEN sources.status = 'robots_blocked' THEN 'robots_blocked' ELSE 'active' END,
            fail_count = 0,
            last_verified = excluded.last_verified
        """,
        (url, homepage_url, name, source_type, origin, now),
    )
    conn.commit()


def export_sources_preview(conn: sqlite3.Connection, path: str = PREVIEW_TXT) -> int:
    rows = conn.execute(
        "SELECT url, source_type, name FROM sources WHERE status = 'active' ORDER BY source_type, name"
    ).fetchall()
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(f"{r['url']}  # [{r['source_type']}] {r['name']}\n")
    return len(rows)


# --- SANITYZACJA I WALIDACJA DOMEN ---
def sanitize_seed_url(raw: Optional[str], keep_path: bool = False) -> Optional[str]:
    """Czyści URL, wymusza .pl/.eu i (domyślnie) sprowadza seedy do strony głównej."""
    if not raw or not isinstance(raw, str):
        return None

    text = raw.strip()
    if not text or text.startswith("#"):
        return None

    md_match = re.search(r"\[[^\]]*\]\(([^)]+)\)", text)
    if md_match:
        text = md_match.group(1).strip()

    text = text.split()[0].strip("<>\"'(),;[] ")
    if not text:
        return None
    if not text.startswith(("http://", "https://")):
        text = "https://" + text

    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        return None

    host = (parsed.hostname or "").lower()
    if not host.endswith(ALLOWED_TLDS):
        return None
    if any(bad in host for bad in IGNORED_DOMAINS):
        return None

    if keep_path:
        clean_path = parsed.path.rstrip("/")
        return (
            f"{parsed.scheme}://{parsed.netloc}{clean_path}"
            if clean_path
            else f"{parsed.scheme}://{parsed.netloc}"
        )
    return f"{parsed.scheme}://{parsed.netloc}"


def _base_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_dns_resolvable(url: str) -> bool:
    host = urlparse(url).hostname
    if not host:
        return False
    try:
        socket.getaddrinfo(host, None)
        return True
    except socket.gaierror:
        return False


def is_parked_or_spam_page(soup: BeautifulSoup, html_text: str) -> bool:
    if len(html_text.strip()) < 400:
        return True
    title_text = (soup.title.string or "").lower() if soup.title and soup.title.string else ""
    sample = f"{title_text} {soup.get_text(' ', strip=True)[:1500].lower()}"
    return any(marker in sample for marker in PARKED_PAGE_MARKERS)


# --- ŹRÓDŁO 1: WIKIDATA (SPARQL) ---
async def fetch_gminy_from_wikidata(client: httpx.AsyncClient) -> list[dict]:
    if VOIVODESHIP_QID:
        region_block = f"""
        {{
          ?item wdt:P131 wd:{VOIVODESHIP_QID} .
        }} UNION {{
          ?item wdt:P131 ?powiat .
          ?powiat wdt:P131 wd:{VOIVODESHIP_QID} .
        }}
        """
    else:
        region_block = "?item wdt:P17 wd:Q36 ."

    sparql = f"""
    SELECT DISTINCT ?itemLabel ?website WHERE {{
      VALUES ?type {{ wd:Q2616791 wd:Q3491915 wd:Q3504085 wd:Q925381 wd:Q15334 }}
      ?item wdt:P31 ?type .
      {region_block}
      ?item wdt:P856 ?website .
      SERVICE wikibase:label {{ bd:serviceParam wikibase:language "pl". }}
    }}
    """

    print("[1/3] Pobieram strony gmin z Wikidanych (SPARQL)...")
    bindings = []

    for attempt in range(1, 4):
        try:
            resp = await client.post(
                "https://query.wikidata.org/sparql",
                data={"query": sparql},
                headers={
                    "Accept": "application/sparql-results+json",
                    "User-Agent": USER_AGENT,
                },
                timeout=35.0,
            )
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                print(f"  [WIKIDATA] Status {resp.status_code} — ponawiam próbę ({attempt}/3)...")
                await asyncio.sleep(4 * attempt)
                continue

            resp.raise_for_status()
            bindings = resp.json().get("results", {}).get("bindings", [])
            break
        except httpx.HTTPStatusError as exc:
            body = exc.response.text[:160].replace("\n", " ")
            print(f"  [BŁĄD WIKIDATA] HTTP {exc.response.status_code}: {body}")
            return []
        except Exception as exc:
            print(f"  [BŁĄD WIKIDATA] {type(exc).__name__}: {exc}")
            if attempt < 3:
                await asyncio.sleep(3 * attempt)
            else:
                return []

    seeds = []
    for row in bindings:
        url = sanitize_seed_url(row.get("website", {}).get("value"), keep_path=False)
        name = row.get("itemLabel", {}).get("value", "").strip()
        if url:
            seeds.append({"url": url, "name": name, "source_type": "gmina", "origin": "wikidata"})

    print(f"  -> Znaleziono kandydatów (gminy): {len(seeds)}")
    return seeds


# --- ŹRÓDŁO 2: OPENSTREETMAP OVERPASS ---
async def fetch_units_from_osm(client: httpx.AsyncClient) -> list[dict]:
    area_selector = (
        f'area["ISO3166-2"="{VOIVODESHIP_ISO}"]->.a;'
        if VOIVODESHIP_ISO
        else 'area["ISO3166-1"="PL"]->.a;'
    )
    query = f"""
    [out:json][timeout:25];
    {area_selector}
    (
      nwr["leisure"="sports_centre"]["website"](area.a);
      nwr["leisure"="sports_centre"]["contact:website"](area.a);
      nwr["leisure"="stadium"]["website"](area.a);
      nwr["leisure"="stadium"]["contact:website"](area.a);
      nwr["amenity"="community_centre"]["website"](area.a);
      nwr["amenity"="community_centre"]["contact:website"](area.a);
    );
    out tags;
    """

    print("[2/3] Pobieram strony OSiR / stadionów / GOK z OpenStreetMap...")
    elements = []

    for endpoint in OVERPASS_ENDPOINTS:
        try:
            resp = await client.post(
                endpoint,
                data={"data": query},
                headers={"User-Agent": USER_AGENT},
                timeout=35.0,
            )
            if resp.status_code == 200:
                elements = resp.json().get("elements", [])
                print(f"  -> Odpowiedział serwer: {endpoint}")
                break
            print(f"  [OVERPASS] {endpoint} zwrócił HTTP {resp.status_code} — próbuję kolejny serwer...")
        except Exception as exc:
            print(f"  [OVERPASS] {endpoint} nieosiągalny ({type(exc).__name__}) — próbuję kolejny serwer...")
        await asyncio.sleep(1.5)

    if not elements:
        print("  [BŁĄD OVERPASS] Wszystkie publiczne serwery Overpass są chwilowo przeciążone.")
        return []

    seeds = []
    for el in elements:
        tags = el.get("tags", {})
        raw_url = tags.get("website") or tags.get("contact:website")
        url = sanitize_seed_url(raw_url, keep_path=False)
        if not url:
            continue

        name = tags.get("name", "").strip()
        combined = f"{name} {url}".lower()
        if any(k in combined for k in ("osir", "mosir", "csir", "gosir", "sport", "stadion", "basen", "hala")):
            stype = "osir"
        elif any(k in combined for k in ("gok", "mok", "kultur", "dom kultury", "ckis")):
            stype = "gok"
        else:
            stype = "obiekt_sportowy"

        seeds.append({"url": url, "name": name or _base_domain(url), "source_type": stype, "origin": "osm"})

    print(f"  -> Znaleziono kandydatów (OSiR/GOK/obiekty): {len(seeds)}")
    return seeds


# --- ŹRÓDŁO 3 (OPCJONALNE): LOKALNY PLIK moje_zrodla.txt ---
def load_manual_seeds(path: str = MANUAL_SEEDS_TXT) -> list[dict]:
    if not os.path.exists(path):
        return []
    seeds = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            url = sanitize_seed_url(line, keep_path=True)
            if url:
                seeds.append({
                    "url": url,
                    "name": _base_domain(url),
                    "source_type": "gmina",
                    "origin": "manual",
                })
    if seeds:
        print(f"[INFO] Wczytano {len(seeds)} własnych adresów z pliku '{os.path.basename(path)}'.")
    return seeds


# --- ETAP 3: ŁOWCA ZAKŁADEK Z RESPEKTOWANIEM ROBOTS.TXT ---
def find_best_events_subpage(
    soup: BeautifulSoup,
    homepage_url: str,
    rp: Optional[RobotFileParser] = None,
) -> str:
    """Wybiera najlepszą dozwoloną przez robots.txt zakładkę z listą aktualności lub kalendarzem."""
    home_domain = _base_domain(homepage_url)
    best_url = homepage_url
    best_score = 0

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue

        full_url = urljoin(homepage_url, href).split("#")[0].rstrip("/")
        parsed = urlparse(full_url)
        if parsed.scheme not in ("http", "https") or _base_domain(full_url) != home_domain:
            continue

        # Jeśli podstrona jest zakazana przez robots.txt, pomijamy ją
        if rp is not None and not rp.can_fetch(USER_AGENT, full_url):
            continue

        path_lower = parsed.path.lower()
        if path_lower.endswith(IGNORED_EXTENSIONS) or path_lower.endswith((".html", ".htm")):
            continue

        if path_lower.endswith(".php") and not any(
            k in path_lower for k in ("index.php", "aktualn", "wydarz", "kalendarz", "news")
        ):
            continue

        if re.search(r"(/|-)\d{3,}", path_lower):
            continue

        raw_segments = [seg for seg in parsed.path.split("/") if seg]
        segments = [seg for seg in raw_segments if seg.lower() != "index.php"]
        if not segments or len(segments) > 2:
            continue

        if (
            len(segments) == 2
            and segments[0].lower() in ("news", "aktualnosci", "wydarzenia", "artykuly")
            and "-" in segments[1]
        ):
            continue

        if any(seg.count("-") >= 3 for seg in segments):
            continue

        text = a.get_text(" ", strip=True).lower()
        combined = f"{path_lower} {text}"

        score = 0
        if any(k in combined for k in ("kalendarz", "wydarzeni", "zapowiedzi", "imprez")):
            score += 14
        if any(k in combined for k in ("aktualnosci", "aktualności", "wiadomosci", "wiadomości", "news")):
            score += 10
        if any(k in combined for k in ("sport", "rekreacj")) and any(
            k in combined for k in ("aktualn", "wydarz", "kalendarz", "news", "imprez")
        ):
            score += 6

        if any(
            k in combined
            for k in (
                "bip", "przetarg", "rodo", "kontakt", "polityk", "archiwum",
                "sesj", "uchwal", "galeria", "obiekty", "polozenie", "położenie",
                "dla-mediow", "dla mediów", "statut", "rada", "solectw", "sołectw",
                "cennik", "regulamin", "dokumenty", "oferty", "praca",
                "osp", "straz", "straż", "edukacj", "szkol", "szkoł",
                "filmy", "o-nas", "o-gminie", "dla-turysty", "turyst", "biznes",
                "atrakcje", "rozklad", "rozkład", "czyste-powietrze", "xml",
            )
        ):
            score -= 25

        # Bonus za krótką ścieżkę TYLKO wtedy, gdy link pasuje do słów kluczowych
        if score > 0 and len(segments) == 1:
            score += 3
        if parsed.query:
            score -= 3

        if score > best_score:
            best_score = score
            best_url = full_url

    return best_url


def discover_linked_units(soup: BeautifulSoup, homepage_url: str) -> list[dict]:
    home_domain = _base_domain(homepage_url)
    found = []

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href.startswith(("http://", "https://")):
            continue
        clean = sanitize_seed_url(href, keep_path=False)
        if not clean or _base_domain(clean) == home_domain:
            continue

        text = a.get_text(" ", strip=True)
        combined = f"{clean} {text}".lower()
        if any(kw in combined for kw in LINKED_UNIT_KEYWORDS):
            stype = "osir" if any(k in combined for k in ("osir", "mosir", "csir", "gosir")) else "gok"
            found.append({
                "url": clean,
                "name": text[:80] or _base_domain(clean),
                "source_type": stype,
                "origin": "gmina_link",
            })
    return found


async def inspect_seed(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    robots: RobotsCache,
    seed: dict,
) -> tuple[Optional[dict], list[dict], bool]:
    """
    Sprawdza DNS, robots.txt (w tym Crawl-delay), przekierowania i wyszukuje zakładkę listy.
    Zwraca: (zweryfikowane_źródło, znalezione_jednostki, czy_zablokowane_przez_robots).
    """
    url = seed["url"]
    async with sem:
        if not await asyncio.to_thread(is_dns_resolvable, url):
            return None, [], False

        allowed, crawl_delay, rp = await robots.check(client, url)
        if not allowed:
            return None, [], True

        # Pauza grzecznościowa po pobraniu robots.txt (z poszanowaniem Crawl-delay)
        wait_before_get = max(crawl_delay, random.uniform(*POLITE_DELAY_RANGE))
        await asyncio.sleep(wait_before_get)

        try:
            resp = await client.get(url, follow_redirects=True, timeout=REQUEST_TIMEOUT)
            if resp.status_code >= 400:
                return None, [], False
            ctype = resp.headers.get("content-type", "").lower()
            if "text/html" not in ctype:
                return None, [], False
        except httpx.HTTPError:
            return None, [], False

        final_home = sanitize_seed_url(str(resp.url), keep_path=True)
        if not final_home:
            return None, [], False

        final_host = (urlparse(final_home).hostname or "").lower()
        if not final_host.endswith(ALLOWED_TLDS):
            return None, [], False

        # Jeśli nastąpiło przekierowanie na inną domenę, sprawdzamy również jej robots.txt
        if _base_domain(final_home) != _base_domain(url):
            allowed_final, _, rp = await robots.check(client, final_home)
            if not allowed_final:
                return None, [], True

        soup = BeautifulSoup(resp.text, "html.parser")
        if is_parked_or_spam_page(soup, resp.text):
            return None, [], False

        # Dla ręcznych wpisów z podaną ścieżką zachowujemy dokładny adres użytkownika
        if seed["origin"] == "manual" and urlparse(url).path.strip("/"):
            target_url = final_home
        else:
            target_url = find_best_events_subpage(soup, final_home, rp=rp)

        extra_units = (
            discover_linked_units(soup, final_home)
            if seed["source_type"] == "gmina"
            else []
        )

        verified = {
            "url": target_url,
            "homepage_url": final_home,
            "name": seed["name"],
            "source_type": seed["source_type"],
            "origin": seed["origin"],
        }
        return verified, extra_units, False


async def run_discovery():
    conn = init_sources_table(DB_PATH)
    sem = asyncio.Semaphore(MAX_CONCURRENCY)
    robots = RobotsCache(USER_AGENT)

    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}) as api_client:
        wikidata_seeds = await fetch_gminy_from_wikidata(api_client)
        osm_seeds = await fetch_units_from_osm(api_client)

    manual_seeds = load_manual_seeds(MANUAL_SEEDS_TXT)

    unique_by_domain: dict[str, dict] = {}
    for seed in manual_seeds + wikidata_seeds + osm_seeds:
        dom = _base_domain(seed["url"])
        if dom not in unique_by_domain:
            unique_by_domain[dom] = seed

    if not unique_by_domain:
        print("\n[UWAGA] Nie zebrano żadnych kandydatów do sprawdzenia.")
        conn.close()
        return

    print(
        f"[3/3] Weryfikuję {len(unique_by_domain)} domen (User-Agent: {USER_AGENT}, "
        f"z pełnym sprawdzaniem robots.txt)..."
    )
    saved_count = 0
    robots_blocked_count = 0
    extra_candidates: dict[str, dict] = {}

    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT},
        verify=False,
    ) as site_client:
        results = await asyncio.gather(
            *[inspect_seed(site_client, sem, robots, seed) for seed in unique_by_domain.values()]
        )

        for verified, linked_units, was_blocked in results:
            if was_blocked:
                robots_blocked_count += 1
            elif verified:
                save_source(conn, **verified)
                saved_count += 1
            for unit in linked_units:
                dom = _base_domain(unit["url"])
                if dom not in unique_by_domain and dom not in extra_candidates:
                    extra_candidates[dom] = unit

        if extra_candidates:
            print(f"  -> Sprawdzam {len(extra_candidates)} dodatkowych stron OSiR/GOK ze stron gmin...")
            extra_results = await asyncio.gather(
                *[inspect_seed(site_client, sem, robots, seed) for seed in extra_candidates.values()]
            )
            for verified, _, was_blocked in extra_results:
                if was_blocked:
                    robots_blocked_count += 1
                elif verified:
                    save_source(conn, **verified)
                    saved_count += 1

    total_active = export_sources_preview(conn, PREVIEW_TXT)
    conn.close()
    print(f"\nGotowe! Zweryfikowano i zapisano: {saved_count} źródeł (pominięte przez robots.txt: {robots_blocked_count}).")
    print(f"Łącznie aktywnych źródeł w bazie '{DB_PATH}': {total_active} (podgląd w '{PREVIEW_TXT}').")


if __name__ == "__main__":
    asyncio.run(run_discovery())