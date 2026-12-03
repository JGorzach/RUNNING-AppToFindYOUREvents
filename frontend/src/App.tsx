import { useMemo, useState } from "react";
import eventsData from "../../scraper⁄bazadanych/wydarzenia_sportowe.json";
import { EventCard, type SportEvent } from "./components/EventCard";
import { Button } from "@/components/ui/button";

const ALL = "wszystkie";

export default function App() {
  const events: SportEvent[] = eventsData;
  const [selectedDiscipline, setSelectedDiscipline] = useState<string>(ALL);

  // unikalne dyscypliny z danych, posortowane alfabetycznie po polsku
  const disciplines = useMemo(
    () =>
      Array.from(new Set(events.map((e) => e.discipline))).sort((a, b) =>
        a.localeCompare(b, "pl")
      ),
    [events]
  );

  const filteredEvents = useMemo(
    () =>
      selectedDiscipline === ALL
        ? events
        : events.filter((e) => e.discipline === selectedDiscipline),
    [events, selectedDiscipline]
  );

  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="border-b bg-card">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-4 py-4 sm:px-6 lg:px-8">
          <span className="text-2xl font-extrabold tracking-tight text-primary">
            RUN.ING
          </span>
          <span className="text-sm text-muted-foreground">
            Liczba wydarzeń:{" "}
            <strong className="text-foreground">{filteredEvents.length}</strong>
          </span>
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

        <section
          aria-label="Lista wydarzeń sportowych"
          className="grid grid-cols-1 gap-6 md:grid-cols-2 lg:grid-cols-3"
        >
          {filteredEvents.map((event) => (
            <EventCard key={event.url} event={event} />
          ))}
        </section>

        {filteredEvents.length === 0 && (
          <p className="text-sm text-muted-foreground">
            Brak wydarzeń dla wybranej dyscypliny.
          </p>
        )}
      </main>
    </div>
  );
}