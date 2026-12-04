import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, type User } from "@/lib/api";

export type AuthDialogMode = "login" | "register" | "forgot" | "reset";

interface AuthState {
  user: User | null;
  /** true, dopóki nie wiadomo, czy użytkownik jest zalogowany */
  loading: boolean;
  savedIds: Set<string>;
  login: (login: string, password: string) => Promise<void>;
  register: (email: string, username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  requestPasswordReset: (email: string) => Promise<void>;
  confirmPasswordReset: (password: string) => Promise<void>;
  toggleSaved: (eventId: string) => Promise<void>;
  authDialog: AuthDialogMode | null;
  openAuthDialog: (mode: AuthDialogMode) => void;
  closeAuthDialog: () => void;
}

const AuthContext = createContext<AuthState | null>(null);

/** Token z linku w mailu (?reset=...) – usuwany z paska adresu od razu po odczycie. */
function takeResetTokenFromUrl(): string | null {
  const url = new URL(window.location.href);
  const token = url.searchParams.get("reset");
  if (token) {
    url.searchParams.delete("reset");
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }
  return token;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const [savedIds, setSavedIds] = useState<Set<string>>(new Set());
  const [resetToken] = useState<string | null>(takeResetTokenFromUrl);
  const [authDialog, setAuthDialog] = useState<AuthDialogMode | null>(resetToken ? "reset" : null);

  const loadSaved = useCallback(async () => {
    setSavedIds(new Set(await api.savedEvents()));
  }, []);

  useEffect(() => {
    api
      .me()
      .then(async (me) => {
        setUser(me);
        if (me) await loadSaved();
      })
      .catch(() => setUser(null)) // backend niedostępny – strona działa bez kont
      .finally(() => setLoading(false));
  }, [loadSaved]);

  const login = useCallback(
    async (loginOrEmail: string, password: string) => {
      setUser(await api.login(loginOrEmail, password));
      await loadSaved();
      setAuthDialog(null);
    },
    [loadSaved]
  );

  const register = useCallback(async (email: string, username: string, password: string) => {
    setUser(await api.register(email, username, password));
    setSavedIds(new Set());
    setAuthDialog(null);
  }, []);

  const logout = useCallback(async () => {
    await api.logout().catch(() => undefined);
    setUser(null);
    setSavedIds(new Set());
  }, []);

  const requestPasswordReset = useCallback(async (email: string) => {
    await api.requestPasswordReset(email);
  }, []);

  const confirmPasswordReset = useCallback(
    async (password: string) => {
      if (!resetToken) throw new Error("Brak tokenu resetu – otwórz link z maila jeszcze raz.");
      setUser(await api.confirmPasswordReset(resetToken, password));
      await loadSaved();
      setAuthDialog(null);
    },
    [resetToken, loadSaved]
  );

  const toggleSaved = useCallback(
    async (eventId: string) => {
      const wasSaved = savedIds.has(eventId);
      const apply = (add: boolean) =>
        setSavedIds((prev) => {
          const next = new Set(prev);
          if (add) next.add(eventId);
          else next.delete(eventId);
          return next;
        });
      apply(!wasSaved); // optymistycznie, z wycofaniem przy błędzie
      try {
        if (wasSaved) await api.unsaveEvent(eventId);
        else await api.saveEvent(eventId);
      } catch (err) {
        apply(wasSaved);
        throw err;
      }
    },
    [savedIds]
  );

  const closeAuthDialog = useCallback(() => setAuthDialog(null), []);

  const value = useMemo<AuthState>(
    () => ({
      user,
      loading,
      savedIds,
      login,
      register,
      logout,
      requestPasswordReset,
      confirmPasswordReset,
      toggleSaved,
      authDialog,
      openAuthDialog: setAuthDialog,
      closeAuthDialog,
    }),
    [user, loading, savedIds, login, register, logout, requestPasswordReset, confirmPasswordReset, toggleSaved, authDialog, closeAuthDialog]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth musi być użyte wewnątrz <AuthProvider>");
  return ctx;
}
