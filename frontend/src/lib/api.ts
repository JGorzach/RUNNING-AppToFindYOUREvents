import type { SportEvent } from "@/components/EventCard";

export interface User {
  username: string;
  is_admin: boolean;
}

/** Wydarzenie dodane przez użytkownika (z backendu). */
export interface UserEvent extends SportEvent {
  id: string;
  added_by: string;
  can_delete: boolean;
}

export interface NewEvent {
  title: string;
  event_date: string;
  end_date: string | null;
  time: string | null;
  location: string;
  city: string;
  discipline: string;
  url: string | null;
  summary: string;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

// komunikaty dla błędów walidacji z backendu (ValueError("kod") -> "Value error, kod")
const VALIDATION_MESSAGES: Record<string, string> = {
  username_invalid: "Nazwa użytkownika: 3–30 znaków, litery, cyfry oraz _ . -",
  time_invalid: "Godzina musi mieć format GG:MM.",
  discipline_invalid: "Wybierz dyscyplinę z listy.",
  url_invalid: "Link musi zaczynać się od http:// lub https://",
  event_date_past: "Data wydarzenia nie może być w przeszłości.",
  end_date_before_start: "Data zakończenia nie może być wcześniejsza niż data rozpoczęcia.",
  end_date_too_far: "Wydarzenie może trwać najwyżej 400 dni.",
};

const FIELD_NAMES: Record<string, string> = {
  email: "E-mail",
  password: "Hasło",
  username: "Nazwa użytkownika",
  title: "Nazwa wydarzenia",
  location: "Miejsce",
  city: "Miejscowość",
  summary: "Opis",
  event_date: "Data",
  end_date: "Data zakończenia",
  url: "Link",
};

/** Zamienia odpowiedź błędu FastAPI (tekst albo lista błędów walidacji) na czytelny komunikat. */
function errorMessage(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { loc?: string[]; type?: string; msg?: string; ctx?: { min_length?: number } };
    const code = first.msg?.replace(/^Value error, /, "") ?? "";
    if (VALIDATION_MESSAGES[code]) return VALIDATION_MESSAGES[code];
    const field = first.loc?.[first.loc.length - 1] ?? "";
    const name = FIELD_NAMES[field] ?? "Dane";
    if (first.type === "string_too_short") {
      if (field === "password") return "Hasło musi mieć co najmniej 8 znaków.";
      return `${name}: za krótko (min. ${first.ctx?.min_length ?? "?"} znaków).`;
    }
    if (first.type === "string_too_long") return `${name}: za długi tekst.`;
    if (field === "email") return "Podaj poprawny adres e-mail.";
    return `${name}: niepoprawna wartość.`;
  }
  if (status === 429) return "Za dużo prób. Spróbuj później.";
  if (status >= 500) return "Błąd serwera. Spróbuj ponownie później.";
  return "Coś poszło nie tak.";
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      credentials: "same-origin",
      ...init,
      headers: { "Content-Type": "application/json", ...init.headers },
    });
  } catch {
    throw new ApiError(0, "Brak połączenia z serwerem.");
  }
  const body = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(response.status, errorMessage(response.status, body));
  return body as T;
}

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const api = {
  me: () => request<User | null>("/api/auth/me"),
  register: (email: string, username: string, password: string) =>
    request<User>("/api/auth/register", post({ email, username, password })),
  login: (login: string, password: string) => request<User>("/api/auth/login", post({ login, password })),
  logout: () => request<null>("/api/auth/logout", { method: "POST" }),
  requestPasswordReset: (email: string) => request<null>("/api/auth/password-reset/request", post({ email })),
  confirmPasswordReset: (token: string, password: string) =>
    request<User>("/api/auth/password-reset/confirm", post({ token, password })),

  savedEvents: () => request<string[]>("/api/saved-events"),
  saveEvent: (eventId: string) => request<null>("/api/saved-events", post({ event_id: eventId })),
  unsaveEvent: (eventId: string) =>
    request<null>(`/api/saved-events/${encodeURIComponent(eventId)}`, { method: "DELETE" }),

  disciplines: () => request<string[]>("/api/disciplines"),
  userEvents: () => request<UserEvent[]>("/api/user-events"),
  createUserEvent: (event: NewEvent) => request<UserEvent>("/api/user-events", post(event)),
  deleteUserEvent: (eventId: string) =>
    request<null>(`/api/user-events/${encodeURIComponent(eventId)}`, { method: "DELETE" }),
};
