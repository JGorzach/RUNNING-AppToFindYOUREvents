# RUNNING-AppToFindYOUREvents

aby scraper działał należy stworzyć plik .env na podstawie pliku envkalka.txt i uzupelnic o odpowiednie dane 

## Wdrożenie na serwerze (laptop z Ubuntu)

Instalacja jako usługi systemowe, scraper na timerze, kopie zapasowe i dostęp z internetu przez Cloudflare Tunnel: [deploy/README.md](deploy/README.md).

## Uruchomienie frontendu (wymagany Node.js)

1. Przejdź do katalogu /frontend (w terminalu vsc):
  
- cd frontend
- npm install
- npm run dev

2. bez Node.js zainstaluj go pierw (powershell):

- winget install OpenJS.NodeJS.LTS
- Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
- Uruchom ponownie VS Code i wykonaj kroki z punktu 1

## Uruchomienie backendu kont (wymagany Python 3.10+)

Backend obsługuje rejestrację, logowanie i zapisane wydarzenia. Bez niego strona działa, ale bez kont.

1. W osobnym terminalu:

- cd backend
- python -m venv .venv
- .venv\Scripts\activate   (Windows; na Linux/macOS: source .venv/bin/activate)
- pip install -r requirements.txt
- uvicorn app:app --reload --port 8000

2. Frontend (`npm run dev`) przekazuje zapytania `/api` do `http://localhost:8000`.

Konta zapisują się w `backend/users.db` (nie trafia do repozytorium).

3. Konfiguracja: skopiuj `backend/.env.example` do `backend/.env` i uzupełnij:

- `SMTP_*` – serwer poczty do maili z resetem hasła. Bez `SMTP_HOST` mail z linkiem jest tylko wypisywany w konsoli serwera (wygodne przy testach).
- `APP_BASE_URL` – adres strony, na który prowadzi link z maila (lokalnie `http://localhost:5173`).
- `ADMIN_EMAILS` – adresy kont, które mogą usuwać dowolne wydarzenia dodane przez użytkowników.
- `COOKIE_SECURE=1` – na serwerze z HTTPS.
- `EMAIL_CHECK_DNS` – sprawdzanie, czy domena adresu przyjmuje pocztę (domyślnie włączone; `0` tylko gdy serwer nie ma DNS).

Rejestracja wymaga potwierdzenia adresu: konto działa dopiero po kliknięciu linku aktywacyjnego z maila (ważny 48 h). Niepotwierdzone konta są usuwane po 48 h, a ponowna rejestracja na ten sam adres nadpisuje niepotwierdzone konto – nikt nie zablokuje cudzego maila.

Funkcje kont: rejestracja (e-mail, nazwa użytkownika, hasło), logowanie e-mailem lub nazwą, reset hasła mailem, zapisywanie wydarzeń, dodawanie własnych wydarzeń (widoczne od razu, z nazwą autora; autor i admin mogą je usunąć).

## Źródła danych

Lista miejscowości w filtrze lokalizacji (`frontend/src/data/miejscowosci.json`): Państwowy Rejestr Nazw
Geograficznych (PRNG, GUGiK), w opracowaniu paczki npm [polskie-miejscowosci](https://github.com/jjbartek/polskie-miejscowosci).
Plik generuje `frontend/scripts/generate_localities.py` (instrukcja w samym skrypcie).

