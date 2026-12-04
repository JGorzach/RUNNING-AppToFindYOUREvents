export interface City {
  name: string;
  lat: number;
  lon: number;
  /** Odmiany nazwy (bez polskich znaków, małe litery) szukane w tekście. */
  aliases: string[];
  /** Fragmenty domen stron źródłowych wskazujące na to miasto. */
  domains?: string[];
}

export interface Coords {
  lat: number;
  lon: number;
}

// Współrzędne centrów miast (przybliżone, WGS84).
export const CITIES: City[] = [
  { name: "Bartoszyce", lat: 54.2539, lon: 20.8092, aliases: ["bartoszyce", "bartoszycach", "bartoszyc"] },
  { name: "Biskupiec", lat: 53.865, lon: 20.9567, aliases: ["biskupiec", "biskupcu", "biskupca"], domains: ["biskupiec"] },
  { name: "Braniewo", lat: 54.3797, lon: 19.8228, aliases: ["braniewo", "braniewie", "braniewa"] },
  { name: "Dobre Miasto", lat: 53.9878, lon: 20.3972, aliases: ["dobre miasto", "dobrym miescie", "dobrego miasta"] },
  { name: "Działdowo", lat: 53.2369, lon: 20.17, aliases: ["dzialdowo", "dzialdowie", "dzialdowa"] },
  { name: "Elbląg", lat: 54.1561, lon: 19.4045, aliases: ["elblag", "elblagu", "elblaga", "elblaski", "elblaska", "elblaskiej"], domains: ["elblag"] },
  { name: "Ełk", lat: 53.8281, lon: 22.3647, aliases: ["elk", "elku", "elcki", "elcka", "elckiej"], domains: ["elk"] },
  { name: "Giżycko", lat: 54.0381, lon: 21.7661, aliases: ["gizycko", "gizycku", "gizycka", "gizycki", "gizyckim"], domains: ["gizycko"] },
  { name: "Gołdap", lat: 54.3133, lon: 22.3036, aliases: ["goldap", "goldapi", "goldapska", "goldapski"], domains: ["goldap"] },
  { name: "Iława", lat: 53.5961, lon: 19.5683, aliases: ["ilawa", "ilawie", "ilawy"] },
  { name: "Kętrzyn", lat: 54.0767, lon: 21.3753, aliases: ["ketrzyn", "ketrzynie", "ketrzyna"] },
  { name: "Lidzbark Warmiński", lat: 54.1258, lon: 20.5808, aliases: ["lidzbark warminski", "lidzbarku warminskim"] },
  { name: "Mikołajki", lat: 53.8031, lon: 21.5714, aliases: ["w mikolajkach"] },
  { name: "Morąg", lat: 53.9161, lon: 19.9289, aliases: ["morag", "moragu"] },
  { name: "Mrągowo", lat: 53.8642, lon: 21.3053, aliases: ["mragowo", "mragowie", "mragowa"] },
  { name: "Nidzica", lat: 53.3592, lon: 20.4281, aliases: ["nidzica", "nidzicy"] },
  { name: "Olecko", lat: 54.0336, lon: 22.505, aliases: ["olecko", "olecku", "olecka"] },
  { name: "Olsztyn", lat: 53.7784, lon: 20.4801, aliases: ["olsztyn", "olsztynie", "olsztyna", "olsztynski"], domains: ["olsztyn"] },
  { name: "Orzysz", lat: 53.8086, lon: 21.9442, aliases: ["orzysz", "orzyszu"], domains: ["orzysz"] },
  { name: "Ostróda", lat: 53.6969, lon: 19.9647, aliases: ["ostroda", "ostrodzie", "ostrody"] },
  { name: "Pasłęk", lat: 54.0617, lon: 19.6597, aliases: ["paslek", "pasleku", "pasleka"], domains: ["paslek"] },
  { name: "Pisz", lat: 53.6275, lon: 21.8125, aliases: ["pisz", "piszu"], domains: ["pisz"] },
  { name: "Ruciane-Nida", lat: 53.64, lon: 21.535, aliases: ["ruciane-nida", "ruciane nida", "rucianem-nidzie"] },
  { name: "Szczytno", lat: 53.5628, lon: 20.9853, aliases: ["szczytno", "szczytnie", "szczytna"], domains: ["szczytno"] },
  { name: "Węgorzewo", lat: 54.2156, lon: 21.7389, aliases: ["wegorzewo", "wegorzewie", "wegorzewa", "wegorzewska", "wegorzewski"], domains: ["wegorzewo"] },
  // większe miasta spoza regionu – dla użytkowników dojeżdżających
  { name: "Gdańsk", lat: 54.352, lon: 18.6466, aliases: ["gdansk", "gdansku"] },
  { name: "Warszawa", lat: 52.2297, lon: 21.0122, aliases: ["warszawa", "warszawie"] },
].sort((a, b) => a.name.localeCompare(b.name, "pl"));

/** Małe litery, bez polskich znaków (ł nie rozkłada się w NFD, więc osobno). */
export function normalize(text: string): string {
  return text
    .toLowerCase()
    .replace(/ł/g, "l")
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "");
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

const ALIAS_PATTERNS = CITIES.map((city) => ({
  city,
  re: new RegExp(`(^|[^a-z])(${city.aliases.map(escapeRegExp).join("|")})($|[^a-z])`),
}));

function findCityInText(text: string | null | undefined): City | null {
  if (!text) return null;
  const norm = normalize(text);
  for (const { city, re } of ALIAS_PATTERNS) {
    if (re.test(norm)) return city;
  }
  return null;
}

function findCityInUrl(url: string | null | undefined): City | null {
  if (!url) return null;
  let host: string;
  try {
    host = new URL(url).hostname;
  } catch {
    return null;
  }
  const parts = normalize(host).split(".");
  for (const city of CITIES) {
    for (const d of city.domains ?? []) {
      // dokładny człon domeny lub końcówka (np. "miastoszczytno", "gminabiskupiec")
      if (parts.some((p) => p === d || (d.length >= 4 && p.endsWith(d)))) return city;
    }
  }
  return null;
}

interface LocatableEvent {
  location: string | null;
  title: string;
  summary: string;
  url: string | null;
  source_page: string;
}

/**
 * Ustala miasto wydarzenia. Kolejność od najbardziej wiarygodnego źródła:
 * pole location → tytuł → opis → domena URL wydarzenia → domena strony źródłowej.
 */
export function resolveEventCity(event: LocatableEvent): City | null {
  return (
    findCityInText(event.location) ??
    findCityInText(event.title) ??
    findCityInText(event.summary) ??
    findCityInUrl(event.url) ??
    findCityInUrl(event.source_page)
  );
}

/** Odległość w linii prostej (wzór haversine), w kilometrach. */
export function distanceKm(a: Coords, b: Coords): number {
  const R = 6371;
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const dLat = toRad(b.lat - a.lat);
  const dLon = toRad(b.lon - a.lon);
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}
