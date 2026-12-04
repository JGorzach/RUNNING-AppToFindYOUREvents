import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/Modal";
import { api, type NewEvent, type UserEvent } from "@/lib/api";
import { CITIES } from "@/lib/geo";
import { inputClass } from "@/lib/styles";

interface AddEventDialogProps {
  onClose: () => void;
  onCreated: (event: UserEvent) => void;
}

function todayIso(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function Field({ label, optional, children }: { label: string; optional?: boolean; children: ReactNode }) {
  return (
    <label className="block space-y-1 text-sm">
      <span className="font-medium">
        {label}
        {optional && <span className="font-normal text-muted-foreground"> (opcjonalnie)</span>}
      </span>
      {children}
    </label>
  );
}

const EMPTY: NewEvent = {
  title: "",
  event_date: "",
  end_date: null,
  time: null,
  location: "",
  city: "",
  discipline: "",
  url: null,
  summary: "",
};

export function AddEventDialog({ onClose, onCreated }: AddEventDialogProps) {
  const [form, setForm] = useState<NewEvent>(EMPTY);
  const [disciplines, setDisciplines] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    api.disciplines().then(setDisciplines).catch(() => setError("Nie udało się pobrać listy dyscyplin."));
  }, []);

  const set = <K extends keyof NewEvent>(key: K, value: NewEvent[K]) => setForm((f) => ({ ...f, [key]: value }));

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const required: [keyof NewEvent, string][] = [
      ["title", "nazwę wydarzenia"],
      ["discipline", "dyscyplinę"],
      ["event_date", "datę"],
      ["city", "miejscowość"],
      ["location", "miejsce"],
      ["summary", "opis"],
    ];
    const missing = required.find(([key]) => !String(form[key] ?? "").trim());
    if (missing) return setError(`Uzupełnij ${missing[1]}.`);
    if (form.end_date && form.end_date < form.event_date)
      return setError("Data zakończenia nie może być wcześniejsza niż data rozpoczęcia.");

    setSubmitting(true);
    try {
      const created = await api.createUserEvent({
        ...form,
        end_date: form.end_date || null,
        time: form.time || null,
        url: form.url?.trim() || null,
      });
      onCreated(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Nie udało się dodać wydarzenia.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal title="Dodaj wydarzenie" onClose={onClose} className="max-w-lg">
      <p className="mb-4 text-sm text-muted-foreground">
        Organizujesz wydarzenie, którego nie ma na liście? Dodaj je – pojawi się od razu z Twoją nazwą użytkownika.
      </p>
      <form className="space-y-3" onSubmit={onSubmit} noValidate>
        <Field label="Nazwa wydarzenia">
          <input autoFocus className={inputClass} maxLength={150} value={form.title} onChange={(e) => set("title", e.target.value)} />
        </Field>

        <Field label="Dyscyplina">
          <select className={inputClass} value={form.discipline} onChange={(e) => set("discipline", e.target.value)}>
            <option value="">— wybierz —</option>
            {disciplines.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        </Field>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field label="Data">
            <input type="date" min={todayIso()} className={inputClass} value={form.event_date} onChange={(e) => set("event_date", e.target.value)} />
          </Field>
          <Field label="Do" optional>
            <input
              type="date"
              min={form.event_date || todayIso()}
              className={inputClass}
              value={form.end_date ?? ""}
              onChange={(e) => set("end_date", e.target.value || null)}
            />
          </Field>
          <Field label="Godzina" optional>
            <input type="time" className={inputClass} value={form.time ?? ""} onChange={(e) => set("time", e.target.value || null)} />
          </Field>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Miejscowość">
            <input
              list="city-suggestions"
              className={inputClass}
              maxLength={60}
              placeholder="np. Olsztyn"
              value={form.city}
              onChange={(e) => set("city", e.target.value)}
            />
            <datalist id="city-suggestions">
              {CITIES.map((c) => (
                <option key={c.name} value={c.name} />
              ))}
            </datalist>
          </Field>
          <Field label="Miejsce">
            <input
              className={inputClass}
              maxLength={200}
              placeholder="np. Stadion Miejski, ul. Sportowa 1"
              value={form.location}
              onChange={(e) => set("location", e.target.value)}
            />
          </Field>
        </div>

        <Field label="Link do strony / zapisów" optional>
          <input
            type="url"
            className={inputClass}
            maxLength={500}
            placeholder="https://"
            value={form.url ?? ""}
            onChange={(e) => set("url", e.target.value || null)}
          />
        </Field>

        <Field label="Krótki opis">
          <textarea
            className={`${inputClass} h-24 resize-y py-2`}
            maxLength={600}
            value={form.summary}
            onChange={(e) => set("summary", e.target.value)}
          />
          <span className="block text-right text-xs text-muted-foreground">{form.summary.length}/600</span>
        </Field>

        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose}>
            Anuluj
          </Button>
          <Button type="submit" disabled={submitting}>
            {submitting ? "Dodawanie…" : "Dodaj wydarzenie"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
