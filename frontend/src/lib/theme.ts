import { useCallback, useEffect, useState } from "react";

export type Theme = "light" | "dark";
const STORAGE_KEY = "theme";
const media = () => window.matchMedia("(prefers-color-scheme: dark)");

function savedTheme(): Theme | null {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch {
    return null; // np. tryb prywatny z zablokowanym localStorage
  }
}

function applyTheme(theme: Theme) {
  // bez tego przyciski z animacją kolorów "przemigają" przez pośrednie odcienie
  const noTransitions = document.createElement("style");
  noTransitions.textContent = "*,*::before,*::after{transition:none!important}";
  document.head.appendChild(noTransitions);

  document.documentElement.classList.toggle("dark", theme === "dark");
  document.documentElement.style.colorScheme = theme; // natywne kontrolki (kalendarz, select) też ciemne

  void getComputedStyle(document.body).backgroundColor; // wymuś przeliczenie stylów przed przywróceniem animacji
  requestAnimationFrame(() => noTransitions.remove());
}

/** Motyw strony: wybór użytkownika zapisany w localStorage, a bez niego – ustawienie systemu. */
export function useTheme() {
  const [theme, setTheme] = useState<Theme>(() =>
    document.documentElement.classList.contains("dark") ? "dark" : "light"
  );

  // dopóki użytkownik sam nie wybierze, podążaj za zmianą motywu systemu
  useEffect(() => {
    const mq = media();
    const onChange = (e: MediaQueryListEvent) => {
      if (savedTheme()) return;
      const next: Theme = e.matches ? "dark" : "light";
      applyTheme(next);
      setTheme(next);
    };
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  const toggleTheme = useCallback(() => {
    setTheme((current) => {
      const next: Theme = current === "dark" ? "light" : "dark";
      applyTheme(next);
      try {
        localStorage.setItem(STORAGE_KEY, next);
      } catch {
        /* wybór działa do odświeżenia strony */
      }
      return next;
    });
  }, []);

  return { theme, toggleTheme };
}
