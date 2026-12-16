import { Bookmark, BookmarkCheck, Calendar, Clock, EyeOff, Flag, MapPin, ExternalLink, Pencil, Trash2, UserRound } from "lucide-react";
import {
  Card,
  CardContent,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export interface SportEvent {
  /** Stały identyfikator z bazy scrapera (event_key). */
  id?: string;
  title: string;
  event_date: string | null;
  /** Ostatni dzień wydarzenia wielodniowego; null dla jednodniowych. */
  end_date?: string | null;
  time: string | null;
  location: string | null;
  /** Uzupełniane przez scraper (geocoding.py); starsze dane mogą ich nie mieć. */
  city?: string | null;
  lat?: number | null;
  lon?: number | null;
  discipline: string;
  url: string | null;
  summary: string;
  source_page: string;
  first_seen: string;
}

const dateFmt = (iso: string, opts: Intl.DateTimeFormatOptions) =>
  new Date(`${iso.slice(0, 10)}T12:00:00`).toLocaleDateString("pl-PL", opts);

/** "5 grudnia 2026", "12–13 grudnia 2026", "30 listopada – 2 grudnia 2026", "31 grudnia 2026 – 2 stycznia 2027" */
function formatDateRange(start: string | null, end: string | null): string {
  if (!start) return "Data nieokreślona";
  const full: Intl.DateTimeFormatOptions = { day: "numeric", month: "long", year: "numeric" };
  if (!end || end.slice(0, 10) <= start.slice(0, 10)) return dateFmt(start, full);

  const [sy, sm] = start.split("-");
  const [ey, em] = end.split("-");
  if (sy !== ey) return `${dateFmt(start, full)} – ${dateFmt(end, full)}`;
  if (sm !== em) return `${dateFmt(start, { day: "numeric", month: "long" })} – ${dateFmt(end, full)}`;
  return `${dateFmt(start, { day: "numeric" })}–${dateFmt(end, full)}`;
}

interface EventCardProps {
  event: SportEvent;
  cityName?: string | null;
  distanceKm?: number | null;
  saved?: boolean;
  onToggleSave?: () => void;
  /** nazwa użytkownika, jeśli wydarzenie dodał użytkownik (a nie scraper) */
  addedBy?: string;
  onDelete?: () => void;
  onEdit?: () => void;
  onReport?: () => void;
  /** ukryte po zgłoszeniach (widzi to tylko autor i administrator) */
  hidden?: boolean;
}

export function EventCard({
  event,
  cityName,
  distanceKm,
  saved = false,
  onToggleSave,
  addedBy,
  onDelete,
  onEdit,
  onReport,
  hidden = false,
}: EventCardProps) {
  const formattedDate = formatDateRange(event.event_date, event.end_date ?? null);

  return (
    <Card className={cn("flex flex-col justify-between transition-shadow hover:shadow-md", hidden && "border-dashed opacity-75")}>
      <div>
        <CardHeader className="space-y-2 pb-3">
          <div className="flex items-center justify-between gap-2">
            <Badge variant="secondary" className="capitalize">
              {event.discipline}
            </Badge>
            <div className="flex items-center gap-2">
              {distanceKm != null && (
                <Badge variant="outline">~{Math.round(distanceKm)} km</Badge>
              )}
              {onReport && (
                <button
                  type="button"
                  onClick={onReport}
                  aria-label="Zgłoś problem z wydarzeniem"
                  title="Zgłoś problem (zły link, dane osobowe…)"
                  className="rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-destructive"
                >
                  <Flag className="h-4 w-4" />
                </button>
              )}
              {onToggleSave && (
                <button
                  type="button"
                  onClick={onToggleSave}
                  aria-pressed={saved}
                  aria-label={saved ? "Usuń z zapisanych" : "Zapisz wydarzenie"}
                  title={saved ? "Usuń z zapisanych" : "Zapisz wydarzenie"}
                  className="rounded-md p-1.5 text-primary transition-colors hover:bg-muted"
                >
                  {saved ? <BookmarkCheck className="h-5 w-5 fill-current" /> : <Bookmark className="h-5 w-5" />}
                </button>
              )}
            </div>
          </div>
          <CardTitle className="text-lg leading-snug">
            {event.title}
          </CardTitle>
          {hidden && (
            <p className="flex items-center gap-1 text-xs font-medium text-destructive">
              <EyeOff className="h-3.5 w-3.5" />
              Ukryte po zgłoszeniu – czeka na sprawdzenie przez administratora
            </p>
          )}
          {addedBy && (
            <p className="flex items-center gap-1 text-xs text-muted-foreground">
              <UserRound className="h-3.5 w-3.5" />
              Dodane przez <span className="font-medium text-foreground">{addedBy}</span>
            </p>
          )}
        </CardHeader>

        <CardContent className="space-y-4">
          <div className="space-y-1.5 text-sm text-muted-foreground">
            <div className="flex items-center gap-2">
              <Calendar className="h-4 w-4 shrink-0 text-primary" />
              <span>{formattedDate}</span>
            </div>

            {event.time && (
              <div className="flex items-center gap-2">
                <Clock className="h-4 w-4 shrink-0 text-primary" />
                <span>Godz. {event.time}</span>
              </div>
            )}

            <div className="flex items-center gap-2">
              <MapPin className="h-4 w-4 shrink-0 text-primary" />
              <span>
                {event.location ?? "Lokalizacja nieokreślona"}
                {cityName &&
                  !(event.location ?? "").toLowerCase().includes(cityName.toLowerCase()) &&
                  ` (${cityName})`}
              </span>
            </div>
          </div>

          <p className="text-sm leading-relaxed text-foreground/90">
            {event.summary}
          </p>
        </CardContent>
      </div>

      {(event.url || onDelete || onEdit) && (
      <CardFooter className="flex gap-2 pt-2">
        {event.url && (
          <a
            href={event.url}
            target="_blank"
            rel="noopener noreferrer"
            className={cn(buttonVariants({ variant: "default" }), "flex-1")}
          >
            Przejdź do strony wydarzenia
            <ExternalLink className="ml-2 h-4 w-4" />
          </a>
        )}
        {onEdit && (
          <button
            type="button"
            onClick={onEdit}
            aria-label="Edytuj wydarzenie"
            title="Edytuj wydarzenie"
            className={cn(buttonVariants({ variant: "outline" }))}
          >
            <Pencil className="h-4 w-4" />
          </button>
        )}
        {onDelete && (
          <button
            type="button"
            onClick={onDelete}
            aria-label="Usuń wydarzenie"
            title="Usuń wydarzenie"
            className={cn(buttonVariants({ variant: "outline" }), "text-destructive")}
          >
            <Trash2 className="h-4 w-4" />
          </button>
        )}
      </CardFooter>
      )}
    </Card>
  );
}