import { useCallback, useEffect, useMemo, useState } from "react";
import { EventCard, type SportEvent } from "./components/EventCard";
import { Button } from "@/components/ui/button";
import { Bookmark, Flag, LocateFixed, LogOut, MapPin, Plus, UserRound } from "lucide-react";
import { distanceKm, resolveEventCity, type Coords } from "@/lib/geo";
import { LocationPicker, type Place } from "@/components/LocationPicker";
import { useAuth } from "@/auth/AuthContext";
import { AuthDialog } from "@/auth/AuthDialog";
import { AddEventDialog } from "@/components/AddEventDialog";
import { ThemeToggle } from "@/components/ThemeToggle";
import { ReportDialog } from "@/components/ReportDialog";
import { AdminReportsDialog } from "@/components/AdminReportsDialog";
import { api, type UserEvent } from "@/lib/api";

const ALL = "wszystkie";
const ORIGIN_KEY = "origin"; // wybrana miejscowość zapamiętana w przeglądarce

function loadSavedOrigin(): Place | null {
  try {
    const raw = localStorage.getItem(ORIGIN_KEY);
    const place = raw ? (JSON.parse(raw) as Place) : null;
    return place && typeof place.lat === "number" && typeof place.lon === "number" ? place : null;
  } catch {
    return null;
  }
}
const RADIUS_OPTIONS = [10, 25, 50, 75, 100, 150, 200, 300];

/** Stały identyfikator wydarzenia (id z eksportu scrapera; dla starszych danych – złożony klucz). */
function eventId(event: SportEvent): string {
  return event.id ?? `${event.url ?? "brak-url"}|${event.title}|${event.event_date ?? ""}`;
}

/** Dzisiejsza data w strefie czasowej użytkownika, format YYYY-MM-DD (jak event_date). */
function todayIsoLocal(): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/**
 * Wydarzenie się odbyło, jeśli jego ostatni dzień (end_date, a dla jednodniowych event_date)
 * jest wcześniejszy niż dziś. Brak daty = nie ukrywamy.
 */
function isPastEvent(event: SportEvent, today: string): boolean {
  const lastDay = event.end_date ?? event.event_date;
  return lastDay != null && lastDay.slice(0, 10) < today;
}

export default function App() {
  const { user, loading: authLoading, savedIds, toggleSaved, openAuthDialog, logout } = useAuth();

  // zwiększane, gdy trzeba pobrać listy od nowa (np. wydarzenie ukryte po zgłoszeniu)
  const [reloadKey, setReloadKey] = useState(0);
  const reload = useCallback(() => setReloadKey((k) => k + 1), []);

  // wydarzenia ze scrapera – pobierane przy otwarciu strony, więc zawsze aktualne po ostatnim scrapowaniu
  const [scrapedEvents, setScrapedEvents] = useState<SportEvent[]>([]);
  const [eventsStatus, setEventsStatus] = useState<"loading" | "ok" | "error">("loading");
  useEffect(() => {
    api
      .events()
      .then((list) => {
        setScrapedEvents(list);
        setEventsStatus("ok");
      })
      .catch(() => setEventsStatus("error"));
  }, [reloadKey]);

  const [userEvents, setUserEvents] = useState<UserEvent[]>([]);
  const [addEventOpen, setAddEventOpen] = useState(false);
  // wydarzenia dodane przez użytkowników; can_delete i hidden zależą od zalogowanego, więc odświeżamy po zmianie konta
  useEffect(() => {
    if (authLoading) return;
    let cancelled = false;
    api
      .userEvents()
      .then((list) => !cancelled && setUserEvents(list))
      .catch(() => !cancelled && setUserEvents([]));
    return () => {
      cancelled = true;
    };
  }, [user, authLoading, reloadKey]);

  const [reportTarget, setReportTarget] = useState<SportEvent | null>(null);
  const [adminOpen, setAdminOpen] = useState(false);
  const [adminNotes, setAdminNotes] = useState<Record<string, string>>({});
  const [openReports, setOpenReports] = useState(0);
  const isAdmin = user?.is_admin ?? false;
  useEffect(() => {
    if (!isAdmin) return;
    api
      .adminReports()
      .then((list) => setOpenReports(list.filter((e) => e.reports.length > 0).length))
      .catch(() => undefined);
  }, [isAdmin, reloadKey]);

  const allEvents = useMemo<SportEvent[]>(
    () =>
      [...scrapedEvents, ...userEvents].sort((a, b) =>
        (a.event_date ?? "9999").localeCompare(b.event_date ?? "9999")
      ),
    [scrapedEvents, userEvents]
  );
  const userEventsById = useMemo(() => new Map(userEvents.map((e) => [e.id, e])), [userEvents]);
  const today = todayIsoLocal();
  // zakończone wydarzenia nie trafiają na stronę (dzisiejsze są jeszcze widoczne)
  const events = useMemo(
    () => allEvents.filter((event) => !isPastEvent(event, today)),
    [allEvents, today]
  );
  const [savedOnly, setSavedOnly] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const showSavedOnly = savedOnly && user !== null;
  const [selectedDiscipline, setSelectedDiscipline] = useState<string>(ALL);
  const [origin, setOriginState] = useState<Place | null>(loadSavedOrigin);
  const setOrigin = (place: Place | null) => {
    setOriginState(place);
    try {
      // „Moja lokalizacja” (GPS) nie jest zapamiętywana – tylko miejscowość wybrana z listy
      if (place?.detail) localStorage.setItem(ORIGIN_KEY, JSON.stringify(place));
      else localStorage.removeItem(ORIGIN_KEY);
    } catch {
      /* tryb prywatny – trudno */
    }
  };
  const [geoError, setGeoError] = useState<string | null>(null);
  const [radiusKm, setRadiusKm] = useState<number>(50);

  // lokalizacja z danych scrapera (city/lat/lon); dla starszych danych – dopasowanie po tekście
  const eventsWithCity = useMemo(
    () =>
      events.map((event) => {
        if (event.lat != null && event.lon != null) {
          return {
            event,
            city: { name: event.city ?? "", lat: event.lat, lon: event.lon },
          };
        }
        const city = resolveEventCity(event);
        return { event, city: city && { name: city.name, lat: city.lat, lon: city.lon } };
      }),
    [events]
  );

  const originCoords: Coords | null = origin;

  const handleMyLocation = () => {
    if (!navigator.geolocation) {
      setGeoError("Przeglądarka nie obsługuje geolokalizacji.");
      return;
    }
    setGeoError(null);
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setOrigin({ name: "Moja lokalizacja", detail: null, lat: pos.coords.latitude, lon: pos.coords.longitude });
      },
      () => setGeoError("Nie udało się pobrać lokalizacji (brak zgody lub błąd).")
    );
  };

  // unikalne dyscypliny z danych, posortowane alfabetycznie po polsku
  const disciplines = useMemo(
    () =>
      Array.from(new Set(events.map((e) => e.discipline))).sort((a, b) =>
        a.localeCompare(b, "pl")
      ),
    [events]
  );

  const { filteredEvents, unlocatedCount } = useMemo(() => {
    const byDiscipline = eventsWithCity.filter(
      ({ event }) =>
        (selectedDiscipline === ALL || event.discipline === selectedDiscipline) &&
        (!showSavedOnly || savedIds.has(eventId(event)))
    );
    if (!originCoords) {
      return {
        filteredEvents: byDiscipline.map(({ event, city }) => ({ event, city, distance: null })),
        unlocatedCount: 0,
      };
    }
    const withDistance = byDiscipline.map(({ event, city }) => ({
      event,
      city,
      distance: city ? distanceKm(originCoords, city) : null,
    }));
    return {
      filteredEvents: withDistance
        .filter((e) => e.distance !== null && e.distance <= radiusKm)
        .sort((a, b) => a.distance! - b.distance!),
      unlocatedCount: withDistance.filter((e) => e.distance === null).length,
    };
  }, [eventsWithCity, selectedDiscipline, originCoords, radiusKm, showSavedOnly, savedIds]);

  // zapisane, których nie ma już na liście (odbyły się albo zniknęły ze źródła)
  const savedVisibleCount = events.filter((e) => savedIds.has(eventId(e))).length;
  const savedGoneCount = savedIds.size - savedVisibleCount;

  const handleEventCreated = useCallback((created: UserEvent) => {
    setUserEvents((prev) => [...prev, created]);
    setAddEventOpen(false);
  }, []);

  const [editTarget, setEditTarget] = useState<UserEvent | null>(null);
  const [returnToPanel, setReturnToPanel] = useState(false);
  const handleEventEdited = useCallback(
    (saved: UserEvent) => {
      setUserEvents((prev) => prev.map((e) => (e.id === saved.id ? saved : e)));
      setEditTarget(null);
      if (returnToPanel) setAdminOpen(true); // edycja z panelu zgłoszeń – wracamy do decyzji
      setReturnToPanel(false);
    },
    [returnToPanel]
  );

  const handleDeleteUserEvent = async (event: UserEvent) => {
    if (!window.confirm(`Usunąć wydarzenie „${event.title}”?`)) return;
    setSaveError(null);
    try {
      await api.deleteUserEvent(event.id);
      setUserEvents((prev) => prev.filter((e) => e.id !== event.id));
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Nie udało się usunąć wydarzenia.");
    }
  };

  const handleToggleSave = async (event: SportEvent) => {
    if (!user) {
      openAuthDialog("login");
      return;
    }
    setSaveError(null);
    try {
      await toggleSaved(eventId(event));
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Nie udało się zapisać wydarzenia.");
    }
  };

  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="border-b bg-card">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-4 py-4 sm:px-6 lg:px-8">
          <span className="text-2xl font-extrabold tracking-tight text-primary">
            RUN.ING
          </span>
          <div className="flex items-center gap-3 text-sm">
            <span className="text-muted-foreground">
              Liczba wydarzeń:{" "}
              <strong className="text-foreground">{filteredEvents.length}</strong>
            </span>
            <ThemeToggle />
            {!authLoading &&
              (user ? (
                <>
                  {isAdmin && (
                    <Button size="sm" variant={openReports > 0 ? "destructive" : "outline"} onClick={() => setAdminOpen(true)}>
                      <Flag className="mr-1 h-4 w-4" />
                      Zgłoszenia{openReports > 0 && ` (${openReports})`}
                    </Button>
                  )}
                  <Button size="sm" onClick={() => setAddEventOpen(true)}>
                    <Plus className="mr-1 h-4 w-4" />
                    Dodaj wydarzenie
                  </Button>
                  <span className="hidden items-center gap-1 font-medium sm:inline-flex">
                    <UserRound className="h-4 w-4 text-muted-foreground" />
                    {user.username}
                  </span>
                  <Button size="sm" variant="outline" onClick={() => void logout()}>
                    <LogOut className="mr-1 h-4 w-4" />
                    Wyloguj
                  </Button>
                </>
              ) : (
                <>
                  <Button size="sm" variant="ghost" onClick={() => openAuthDialog("login")}>
                    Zaloguj się
                  </Button>
                  <Button size="sm" onClick={() => openAuthDialog("register")}>
                    Załóż konto
                  </Button>
                </>
              ))}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl space-y-6 px-4 py-8 sm:px-6 lg:px-8">
        <div className="space-y-1">
          <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">
            Lokalne wydarzenia sportowe
          </h1>
          <p className="text-sm text-muted-foreground">
            Znajdź wydarzenia sportowe dopasowane do Twoich dyscyplin i przejdź do zapisów na stronie organizatora.
          </p>
        </div>

        {/* MOJE ZAPISANE WYDARZENIA */}
        {user && (
          <div className="flex flex-wrap items-center gap-3">
            <Button
              size="sm"
              variant={showSavedOnly ? "default" : "outline"}
              aria-pressed={showSavedOnly}
              onClick={() => setSavedOnly((v) => !v)}
            >
              <Bookmark className="mr-1 h-4 w-4" />
              Moje zapisane ({savedVisibleCount})
            </Button>
            {showSavedOnly && savedGoneCount > 0 && (
              <span className="text-xs text-muted-foreground">
                {savedGoneCount} zapisanych wydarzeń już się odbyło lub zniknęło ze źródła.
              </span>
            )}
          </div>
        )}
        {saveError && <p className="text-sm text-destructive">{saveError}</p>}

        {/* FILTR DYSCYPLIN */}
        <nav aria-label="Filtr dyscyplin" className="flex flex-wrap gap-2">
          {[ALL, ...disciplines].map((d) => (
            <Button
              key={d}
              size="sm"
              variant={selectedDiscipline === d ? "default" : "outline"}
              className="capitalize"
              aria-pressed={selectedDiscipline === d}
              onClick={() => setSelectedDiscipline(d)}
            >
              {d}
            </Button>
          ))}
        </nav>

        {/* FILTR LOKALIZACJI */}
        <div className="flex flex-col gap-3 rounded-lg border bg-card p-4 sm:flex-row sm:flex-wrap sm:items-end">
          <div className="flex flex-col gap-1 text-sm">
            <span className="font-medium">Twoja miejscowość</span>
            <LocationPicker value={origin} onChange={setOrigin} />
          </div>

          <Button type="button" size="sm" variant="outline" onClick={handleMyLocation}>
            <LocateFixed className="mr-1 h-4 w-4" />
            Użyj mojej lokalizacji
          </Button>

          <label className="flex flex-col gap-1 text-sm sm:min-w-64">
            <span className="font-medium">
              Odległość: do <strong>{radiusKm} km</strong>
            </span>
            <input
              type="range"
              min={0}
              max={RADIUS_OPTIONS.length - 1}
              step={1}
              value={Math.max(0, RADIUS_OPTIONS.indexOf(radiusKm))}
              onChange={(e) => setRadiusKm(RADIUS_OPTIONS[Number(e.target.value)])}
              disabled={!originCoords}
              className="accent-primary disabled:opacity-50"
            />
          </label>

          <p className="flex items-center gap-1 text-xs text-muted-foreground sm:basis-full">
            <MapPin className="h-3.5 w-3.5" />
            {origin
              ? `Odległość w linii prostej od: ${origin.name}${origin.detail ? ` (${origin.detail})` : ""}.${
                  unlocatedCount > 0
                    ? ` Pominięto ${unlocatedCount} wydarz. bez ustalonej lokalizacji.`
                    : ""
                }`
              : "Wpisz miasto lub wieś, aby filtrować wydarzenia po odległości."}
          </p>
          {geoError && <p className="text-xs text-destructive sm:basis-full">{geoError}</p>}
        </div>

        <section
          aria-label="Lista wydarzeń sportowych"
          className="grid grid-cols-1 gap-6 md:grid-cols-2 lg:grid-cols-3"
        >
          {filteredEvents.map(({ event, city, distance }) => (
            <EventCard
              key={eventId(event)}
              event={event}
              cityName={city?.name || null}
              distanceKm={distance}
              saved={savedIds.has(eventId(event))}
              onToggleSave={() => void handleToggleSave(event)}
              addedBy={userEventsById.get(eventId(event))?.added_by}
              onDelete={
                userEventsById.get(eventId(event))?.can_delete
                  ? () => void handleDeleteUserEvent(userEventsById.get(eventId(event))!)
                  : undefined
              }
              onEdit={
                userEventsById.get(eventId(event))?.can_edit
                  ? () => setEditTarget(userEventsById.get(eventId(event))!)
                  : undefined
              }
              onReport={() => setReportTarget(event)}
              hidden={userEventsById.get(eventId(event))?.hidden}
            />
          ))}
        </section>

        {eventsStatus === "loading" && <p className="text-sm text-muted-foreground">Ładowanie wydarzeń…</p>}
        {eventsStatus === "error" && (
          <p role="alert" className="text-sm text-destructive">
            Nie udało się pobrać wydarzeń. Odśwież stronę za chwilę.
          </p>
        )}

        {eventsStatus === "ok" && filteredEvents.length === 0 && (
          <p className="text-sm text-muted-foreground">
            {showSavedOnly && savedVisibleCount === 0
              ? "Nie masz jeszcze zapisanych nadchodzących wydarzeń. Kliknij „Zapisz” na karcie wydarzenia."
              : "Brak wydarzeń dla wybranych filtrów."}
          </p>
        )}
      </main>
      <AuthDialog />
      {reportTarget && (
        <ReportDialog
          eventId={eventId(reportTarget)}
          eventTitle={reportTarget.title}
          loggedIn={user !== null}
          onClose={() => setReportTarget(null)}
          onReported={(hidden) => (hidden || isAdmin) && reload()}
        />
      )}
      {adminOpen && isAdmin && (
        <AdminReportsDialog
          onClose={() => setAdminOpen(false)}
          onEdit={(id) => {
            const target = userEventsById.get(id);
            if (!target) return;
            setAdminOpen(false);
            setReturnToPanel(true);
            setEditTarget(target);
          }}
          canEdit={(id) => userEventsById.has(id)}
          notes={adminNotes}
          setNotes={setAdminNotes}
          onChanged={(remaining) => {
            setOpenReports(remaining);
            reload();
          }}
        />
      )}
      {addEventOpen && user && (
        <AddEventDialog onClose={() => setAddEventOpen(false)} onSaved={handleEventCreated} />
      )}
      {editTarget && user && (
        <AddEventDialog
          editing={editTarget}
          editingAsAdmin={isAdmin && editTarget.added_by !== user.username}
          onClose={() => {
            setEditTarget(null);
            if (returnToPanel) setAdminOpen(true);
            setReturnToPanel(false);
          }}
          onSaved={handleEventEdited}
        />
      )}
    </div>
  );
}