import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/Modal";
import { api, REPORT_REASONS, type ReportReason } from "@/lib/api";
import { inputClass } from "@/lib/styles";

interface ReportDialogProps {
  eventId: string;
  eventTitle: string;
  loggedIn: boolean;
  onClose: () => void;
  /** wywoływane po wysłaniu; hidden = wydarzenie zostało ukryte do decyzji administratora */
  onReported: (hidden: boolean) => void;
}

export function ReportDialog({ eventId, eventTitle, loggedIn, onClose, onReported }: ReportDialogProps) {
  const [reason, setReason] = useState<ReportReason | "">("");
  const [details, setDetails] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [done, setDone] = useState<{ hidden: boolean } | null>(null);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!reason) return setError("Wybierz, czego dotyczy zgłoszenie.");
    if (reason === "other" && !details.trim()) return setError("Opisz problem w kilku słowach.");
    setSubmitting(true);
    try {
      const result = await api.report(eventId, reason, details.trim() || null);
      setDone(result);
      onReported(result.hidden);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Nie udało się wysłać zgłoszenia.");
    } finally {
      setSubmitting(false);
    }
  };

  if (done) {
    return (
      <Modal title="Dziękujemy za zgłoszenie" onClose={onClose}>
        <p className="text-sm">
          {done.hidden
            ? "Wydarzenie zostało ukryte do czasu sprawdzenia przez administratora."
            : "Administrator sprawdzi wydarzenie i w razie potrzeby je poprawi lub usunie."}
        </p>
        <div className="mt-4 flex justify-end">
          <Button autoFocus onClick={onClose}>
            Zamknij
          </Button>
        </div>
      </Modal>
    );
  }

  return (
    <Modal title="Zgłoś problem" onClose={onClose} className="max-w-md">
      <p className="mb-4 text-sm text-muted-foreground">
        Wydarzenie: <span className="font-medium text-foreground">{eventTitle}</span>
      </p>
      <form className="space-y-4" onSubmit={onSubmit} noValidate>
        <fieldset className="space-y-2">
          <legend className="mb-1 text-sm font-medium">Czego dotyczy zgłoszenie?</legend>
          {(Object.keys(REPORT_REASONS) as ReportReason[]).map((key) => (
            <label key={key} className="flex cursor-pointer items-center gap-2 text-sm">
              <input
                type="radio"
                name="reason"
                value={key}
                checked={reason === key}
                onChange={() => {
                  setReason(key);
                  setError(null);
                }}
                className="accent-primary"
              />
              {REPORT_REASONS[key]}
            </label>
          ))}
        </fieldset>

        {reason === "personal_data" && (
          <p className="rounded-md bg-muted p-3 text-xs text-muted-foreground">
            Napisz, gdzie są te dane (np. „numer telefonu w opisie”), ale nie przepisuj ich tutaj.
            {loggedIn && " Wydarzenie zostanie od razu ukryte do czasu sprawdzenia."}
          </p>
        )}

        <label className="block space-y-1 text-sm">
          <span className="font-medium">
            Szczegóły
            {reason !== "other" && <span className="font-normal text-muted-foreground"> (opcjonalnie)</span>}
          </span>
          <textarea
            className={`${inputClass} h-24 resize-y py-2`}
            maxLength={1000}
            placeholder={reason === "wrong_link" ? "np. link prowadzi do strony innego biegu" : undefined}
            value={details}
            onChange={(e) => setDetails(e.target.value)}
          />
        </label>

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
            {submitting ? "Wysyłanie…" : "Wyślij zgłoszenie"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
