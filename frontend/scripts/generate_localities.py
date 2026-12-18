"""Generuje src/data/miejscowosci.json – listę miejscowości do filtra lokalizacji.

Źródło: Państwowy Rejestr Nazw Geograficznych (PRNG, GUGiK), w opracowaniu paczki npm
„polskie-miejscowosci” (stan na 11.05.2021). Do listy trafiają:
  - wszystkie miasta i wsie województwa warmińsko-mazurskiego,
  - miasta z reszty Polski (dla osób dojeżdżających spoza regionu).

Użycie (z katalogu frontend/):
    mkdir -p /tmp/pm && (cd /tmp/pm && npm pack polskie-miejscowosci && tar xzf polskie-miejscowosci-*.tgz)
    python3 scripts/generate_localities.py /tmp/pm/package/data.json

Format wyniku (zwarty, bo plik pobiera przeglądarka): [nazwa, szer., dł., opis, czy_miasto]
opis: „gm. X, pow. Y” w regionie, „woj. Z” poza nim.
"""

import json
import os
import re
import sys

REGION = "warmińsko-mazurskie"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "data", "miejscowosci.json")


def commune_name(raw: str) -> str:
    # "Stawiguda-gmina wiejska" -> "Stawiguda"
    return re.sub(r"-gmina.*$", "", raw).strip()


def main(source: str) -> None:
    with open(source, encoding="utf-8") as f:
        data = json.load(f)

    rows = []
    for item in data:
        in_region = item["Province"] == REGION
        is_city = item["Type"] == "city"
        if not in_region and not is_city:
            continue
        if item["Latitude"] is None or item["Longitude"] is None:
            continue
        if in_region:
            detail = f"gm. {commune_name(item['Commune'])}, pow. {item['District']}"
        else:
            detail = f"woj. {item['Province']}"
        rows.append([item["Name"], round(item["Latitude"], 4), round(item["Longitude"], 4), detail, int(is_city)])

    rows.sort(key=lambda r: r[0])
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Zapisano {len(rows)} miejscowości do {OUT} ({os.path.getsize(OUT) // 1024} KB)")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
