import { useState, type FormEvent, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Modal } from "@/components/Modal";
import { inputClass } from "@/lib/styles";
import { ApiError } from "@/lib/api";
import { useAuth, type AuthDialogMode } from "./AuthContext";

const TITLES: Record<AuthDialogMode, string> = {
  login: "Zaloguj się",
  register: "Załóż konto",
  forgot: "Nie pamiętasz hasła?",
  reset: "Ustaw nowe hasło",
  verified: "Aktywacja konta",
};

export function AuthDialog() {
  const { authDialog } = useAuth();
  // key: przy zmianie trybu formularz startuje od czystego stanu
  return authDialog ? <AuthForm key={authDialog} mode={authDialog} /> : null;
}

function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <div className="space-y-1 text-sm">
      <label className="block space-y-1">
        <span className="font-medium">{label}</span>
        {children}
      </label>
      {hint}
    </div>
  );
}

function LinkButton({ onClick, children }: { onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" className="font-medium text-primary underline-offset-4 hover:underline" onClick={onClick}>
      {children}
    </button>
  );
}

function AuthForm({ mode }: { mode: AuthDialogMode }) {
  const {
    openAuthDialog,
    closeAuthDialog,
    login,
    register,
    resendVerification,
    verifyResult,
    requestPasswordReset,
    confirmPasswordReset,
  } = useAuth();
  const [email, setEmail] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  // login/e-mail konta czekającego na aktywację – pokazuje przycisk "wyślij link ponownie"
  const [pendingActivation, setPendingActivation] = useState<string | null>(null);

  const onResend = async () => {
    if (!pendingActivation) return;
    setError(null);
    setSubmitting(true);
    try {
      await resendVerification(pendingActivation);
      setInfo("Jeśli konto czeka na aktywację, wysłaliśmy nowy link aktywacyjny. Sprawdź skrzynkę (także spam).");
      setPendingActivation(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Nie udało się wysłać linku.");
    } finally {
      setSubmitting(false);
    }
  };

  const needsNewPassword = mode === "register" || mode === "reset";

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    if (needsNewPassword && password.length < 8) return setError("Hasło musi mieć co najmniej 8 znaków.");
    if (needsNewPassword && password !== password2) return setError("Hasła nie są takie same.");
    setSubmitting(true);
    try {
      if (mode === "login") await login(email.trim(), password);
      else if (mode === "register") {
        const sentTo = await register(email.trim(), username.trim(), password);
        setInfo(
          `Wysłaliśmy link aktywacyjny na ${sentTo}. Kliknij go, aby aktywować konto – link jest ważny 48 godzin. ` +
            "Sprawdź też folder spam."
        );
        setPendingActivation(sentTo);
      }
      else if (mode === "reset") await confirmPasswordReset(password);
      else {
        await requestPasswordReset(email.trim());
        setInfo(
          `Jeśli konto z adresem ${email.trim()} istnieje, wysłaliśmy na nie link do zmiany hasła. ` +
            "Link jest ważny 60 minut. Sprawdź też folder spam."
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Coś poszło nie tak.");
      // 403 przy logowaniu = poprawne hasło, ale konto nieaktywne
      if (mode === "login" && err instanceof ApiError && err.status === 403) setPendingActivation(email.trim());
    } finally {
      setSubmitting(false);
    }
  };

  if (mode === "verified") {
    return (
      <Modal title={TITLES.verified} onClose={closeAuthDialog}>
        <p role={verifyResult?.ok ? "status" : "alert"} className={verifyResult?.ok ? "text-sm" : "text-sm text-destructive"}>
          {verifyResult?.message ?? "Sprawdzanie linku…"}
        </p>
        <Button
          className="mt-4 w-full"
          variant={verifyResult?.ok ? "default" : "outline"}
          onClick={() => (verifyResult?.ok ? closeAuthDialog() : openAuthDialog("login"))}
        >
          {verifyResult?.ok ? "Przejdź do wydarzeń" : "Zaloguj się"}
        </Button>
      </Modal>
    );
  }

  const resendButton = pendingActivation && (
    <Button type="button" variant="outline" className="w-full" disabled={submitting} onClick={() => void onResend()}>
      Wyślij link aktywacyjny ponownie
    </Button>
  );

  const submitLabel = { login: "Zaloguj się", register: "Załóż konto", forgot: "Wyślij link", reset: "Zmień hasło" }[mode];

  return (
    <Modal title={TITLES[mode]} onClose={closeAuthDialog}>
      {info ? (
        <div className="space-y-4">
          <p role="status" className="text-sm">
            {info}
          </p>
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          {resendButton}
          <Button className="w-full" variant="outline" onClick={() => openAuthDialog("login")}>
            Wróć do logowania
          </Button>
        </div>
      ) : (
        <form className="space-y-3" onSubmit={onSubmit} noValidate>
          {mode === "forgot" && (
            <p className="text-sm text-muted-foreground">Podaj adres e-mail konta – wyślemy link do ustawienia nowego hasła.</p>
          )}
          {mode !== "reset" && (
            <Field label={mode === "login" ? "E-mail lub nazwa użytkownika" : "E-mail"}>
              <input
                autoFocus
                type={mode === "login" ? "text" : "email"}
                autoComplete={mode === "login" ? "username" : "email"}
                required
                className={inputClass}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </Field>
          )}
          {mode === "register" && (
            <Field
              label="Nazwa użytkownika"
              hint={
                <p id="username-hint" className="text-xs text-muted-foreground">
                  Widoczna dla innych zamiast adresu e-mail. 3–30 znaków: litery, cyfry, _ . -
                </p>
              }
            >
              <input
                type="text"
                autoComplete="nickname"
                required
                minLength={3}
                maxLength={30}
                aria-describedby="username-hint"
                className={inputClass}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </Field>
          )}
          {mode !== "forgot" && (
            <Field
              label={mode === "reset" ? "Nowe hasło" : "Hasło"}
              hint={
                needsNewPassword && (
                  <p id="password-hint" className="text-xs text-muted-foreground">
                    Co najmniej 8 znaków.
                  </p>
                )
              }
            >
              <input
                autoFocus={mode === "reset"}
                type="password"
                autoComplete={needsNewPassword ? "new-password" : "current-password"}
                required
                aria-describedby={needsNewPassword ? "password-hint" : undefined}
                className={inputClass}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </Field>
          )}
          {needsNewPassword && (
            <Field label="Powtórz hasło">
              <input
                type="password"
                autoComplete="new-password"
                required
                className={inputClass}
                value={password2}
                onChange={(e) => setPassword2(e.target.value)}
              />
            </Field>
          )}
          {mode === "login" && (
            <div className="text-right text-sm">
              <LinkButton onClick={() => openAuthDialog("forgot")}>Nie pamiętasz hasła?</LinkButton>
            </div>
          )}

          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}

          <Button type="submit" className="w-full" disabled={submitting}>
            {submitting ? "Proszę czekać…" : submitLabel}
          </Button>
          {resendButton}
        </form>
      )}

      {(mode === "login" || mode === "register") && (
        <p className="mt-4 text-center text-sm text-muted-foreground">
          {mode === "register" ? "Masz już konto? " : "Nie masz konta? "}
          <LinkButton onClick={() => openAuthDialog(mode === "register" ? "login" : "register")}>
            {mode === "register" ? "Zaloguj się" : "Załóż konto"}
          </LinkButton>
        </p>
      )}
      {mode === "forgot" && !info && (
        <p className="mt-4 text-center text-sm">
          <LinkButton onClick={() => openAuthDialog("login")}>Wróć do logowania</LinkButton>
        </p>
      )}
    </Modal>
  );
}
