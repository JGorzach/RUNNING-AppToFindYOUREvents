import eventsData from "../../scraper⁄bazadanych/wydarzenia_sportowe.json";
import { EventCard, type SportEvent } from "./components/EventCard";

export default function App() {
  const events: SportEvent[] = eventsData;

  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="border-b bg-card">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-4 py-4 sm:px-6 lg:px-8">
          <span className="text-2xl font-extrabold tracking-tight text-primary">
            RUN.ING
          </span>
          <span className="text-sm text-muted-foreground">
            Liczba wydarzeń:{" "}
            <strong className="text-foreground">{events.length}</strong>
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

        <section
          aria-label="Lista wydarzeń sportowych"
          className="grid grid-cols-1 gap-6 md:grid-cols-2 lg:grid-cols-3"
        >
          {events.map((event) => (
            <EventCard key={event.url} event={event} />
          ))}
        </section>
      </main>
    </div>
  );
}