import { useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { MapPin, X } from "lucide-react";
import { normalize, type Coords } from "@/lib/geo";
import { cn } from "@/lib/utils";

export interface Place extends Coords {
  name: string;
  /** „gm. Stawiguda, pow. olsztyński” / „woj. mazowieckie”; null dla „Moja lokalizacja” */
  detail: string | null;
}

/** [nazwa, szer., dł., opis, czy_miasto] – format z scripts/generate_localities.py */
type Row = [string, number, number, string, 0 | 1];

interface Entry {
  place: Place;
  norm: string;
  isCity: boolean;
  inRegion: boolean;
}

let cache: Promise<Entry[]> | null = null;
/** Lista (~3400 miejscowości) to osobny plik – pobierany dopiero, gdy ktoś zacznie wpisywać. */
function loadPlaces(): Promise<Entry[]> {
  cache ??= import("@/data/miejscowosci.json").then((mod) =>
    (mod.default as Row[]).map(([name, lat, lon, detail, city]) => ({
      place: { name, lat, lon, detail },
      norm: normalize(name),
      isCity: city === 1,
      inRegion: detail.startsWith("gm."),
    }))
  );
  return cache;
}

const MAX_RESULTS = 8;

/** Dopasowanie: dokładne → początek nazwy → początek słowa → dowolne miejsce; potem region i miasta. */
function search(entries: Entry[], query: string): Place[] {
  const q = normalize(query.trim());
  if (!q) return [];
  const scored: { entry: Entry; score: number }[] = [];
  for (const entry of entries) {
    let score: number;
    if (entry.norm === q) score = 0;
    else if (entry.norm.startsWith(q)) score = 1;
    else if (entry.norm.includes(` ${q}`) || entry.norm.includes(`-${q}`)) score = 2;
    else if (q.length >= 4 && entry.norm.includes(q)) score = 3;
    else continue;
    // region ważniejszy niż wielkość: wieś pod Olsztynem przed miastem z drugiego końca Polski
    score = score * 4 + (entry.inRegion ? 0 : 2) + (entry.isCity ? 0 : 1);
    scored.push({ entry, score });
  }
  scored.sort(
    (a, b) => a.score - b.score || a.entry.place.name.localeCompare(b.entry.place.name, "pl")
  );
  return scored.slice(0, MAX_RESULTS).map((s) => s.entry.place);
}

interface LocationPickerProps {
  value: Place | null;
  onChange: (place: Place | null) => void;
}

/** Pole z podpowiedziami (combobox): wpisz nazwę miasta albo wsi, wybierz z listy. */
export function LocationPicker({ value, onChange }: LocationPickerProps) {
  const [query, setQuery] = useState(value?.name ?? "");
  const [entries, setEntries] = useState<Entry[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listId = useId();

  // zmiana z zewnątrz (np. „Użyj mojej lokalizacji”) – pokazujemy jej nazwę w polu
  const [shownValue, setShownValue] = useState(value);
  if (value !== shownValue) {
    setShownValue(value);
    setQuery(value?.name ?? "");
  }

  const ensureLoaded = () => {
    if (entries || loadError) return;
    loadPlaces().then(setEntries, () => setLoadError(true));
  };

  const results = useMemo(() => (entries ? search(entries, query) : []), [entries, query]);
  // powtarzające się nazwy (np. 7 × Zalesie) pokazujemy z gminą, żeby dało się je odróżnić
  const showList = open && query.trim() !== "" && (query !== value?.name || !value);

  const choose = (place: Place) => {
    onChange(place);
    setQuery(place.name);
    setOpen(false);
  };

  const clear = () => {
    onChange(null);
    setQuery("");
    inputRef.current?.focus();
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      setOpen(true);
      if (results.length) {
        setActive((i) => (i + (e.key === "ArrowDown" ? 1 : results.length - 1)) % results.length);
      }
    } else if (e.key === "Enter" && showList && results[active]) {
      e.preventDefault();
      choose(results[active]);
    } else if (e.key === "Escape" && open) {
      e.stopPropagation();
      setOpen(false);
    }
  };

  return (
    <div className="relative">
      <MapPin className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
      <input
        ref={inputRef}
        type="text"
        role="combobox"
        aria-label="Twoja miejscowość"
        aria-expanded={showList}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={showList && results[active] ? `${listId}-${active}` : undefined}
        autoComplete="off"
        placeholder="Wpisz miasto lub wieś"
        className="h-9 w-full rounded-md border bg-background pl-8 pr-8 text-sm outline-none focus-visible:ring-2 focus-visible:ring-primary sm:w-72"
        value={query}
        onFocus={() => {
          ensureLoaded();
          setOpen(true);
        }}
        onBlur={() => {
          setOpen(false);
          // wpisany, ale niewybrany tekst wraca do wybranej miejscowości
          if (query !== (value?.name ?? "")) setQuery(value?.name ?? "");
        }}
        onChange={(e) => {
          setQuery(e.target.value);
          setActive(0);
          setOpen(true);
          if (!e.target.value.trim()) onChange(null);
        }}
        onKeyDown={onKeyDown}
      />
      {query && (
        <button
          type="button"
          aria-label="Wyczyść miejscowość"
          title="Dowolna lokalizacja"
          className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-1 text-muted-foreground hover:bg-muted"
          onMouseDown={(e) => e.preventDefault()}
          onClick={clear}
        >
          <X className="h-3.5 w-3.5" />
        </button>
      )}

      {showList && (
        <ul
          id={listId}
          role="listbox"
          aria-label="Podpowiedzi miejscowości"
          className="absolute z-20 mt-1 max-h-80 w-full overflow-y-auto rounded-md border bg-popover p-1 text-popover-foreground shadow-md sm:w-96"
        >
          {!entries && !loadError && <li className="px-2 py-1.5 text-sm text-muted-foreground">Ładowanie listy…</li>}
          {loadError && <li className="px-2 py-1.5 text-sm text-destructive">Nie udało się pobrać listy miejscowości.</li>}
          {entries && results.length === 0 && (
            <li className="px-2 py-1.5 text-sm text-muted-foreground">Nie znaleziono takiej miejscowości.</li>
          )}
          {results.map((place, i) => (
            <li
              key={`${place.name}|${place.lat}|${place.lon}`}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === active}
              className={cn(
                "flex cursor-pointer items-baseline justify-between gap-3 rounded px-2 py-1.5 text-sm",
                i === active && "bg-muted"
              )}
              onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => e.preventDefault()} // bez utraty fokusu przed kliknięciem
              onClick={() => choose(place)}
            >
              <span className="font-medium">{place.name}</span>
              <span className="truncate text-xs text-muted-foreground">{place.detail}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
