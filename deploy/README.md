# Wdrożenie na laptopie z Ubuntu

Jeden proces (uvicorn na `127.0.0.1:8000`) serwuje stronę i API. Scraper i kopie zapasowe
uruchamiają timery systemd. Z internetu strona jest dostępna przez Cloudflare Tunnel, więc nie
trzeba otwierać portów w routerze ani mieć stałego IP.

| Usługa | Co robi | Kiedy |
|---|---|---|
| `runing-api` | strona + API | cały czas, wstaje sama po restarcie |
| `runing-scraper.timer` | scrapuje i odświeża listę wydarzeń | 6:30 i 18:30 |
| `runing-backup.timer` | kopia `users.db` i `wydarzenia.db` do `~/runing-backups` (14 dni) | 3:15 |

Dane działającej aplikacji leżą w `~/runing-data`, poza repozytorium, więc `git pull` ich nie rusza.

## 1. Instalacja

Wymagania: Ubuntu 22.04 lub 24.04, konto z `sudo`.

```bash
sudo apt install -y git
```

```bash
git clone https://github.com/JGorzach/runningtestowe.git ~/runingapp
```

```bash
cd ~/runingapp && ./deploy/install.sh --with-cloudflared
```

Uruchamiaj jako zwykły użytkownik, **bez** `sudo` przed skryptem: sam zapyta o hasło. Trwa kilka
minut (Chromium dla scrapera, `npm ci`). Można go odpalać ponownie: nie nadpisuje `.env` ani danych.

Na końcu powinno być `Strona działa: http://localhost:8000`.

## 2. Konfiguracja

### `backend/.env`

| Zmienna | Wartość |
|---|---|
| `APP_BASE_URL` | publiczny adres strony (z tunelu, patrz niżej), bez `/` na końcu. Linki w mailach prowadzą tutaj |
| `COOKIE_SECURE` | `1`, gdy strona chodzi przez tunel (HTTPS); `0` tylko do testów na `http://localhost` |
| `ADMIN_EMAILS` | Twój mail: dostajesz maile o zgłoszeniach problemów, moderujesz je (przycisk „Zgłoszenia”) i możesz usuwać wydarzenia użytkowników |
| `SMTP_*` | np. Gmail: `smtp.gmail.com`, port `587`, login, **hasło aplikacji** (Konto Google → Bezpieczeństwo → Hasła do aplikacji, wymaga weryfikacji dwuetapowej) |

Bez SMTP nikt nie dostanie maila aktywacyjnego, a bez aktywacji nie da się zalogować. Mail jest
wtedy tylko wypisywany w logu, więc do testów możesz wyciągnąć link stamtąd:

```bash
journalctl -u runing-api -n 100 --no-pager | grep -E "verify=|reset="
```

### `scraper⁄bazadanych/.env`

`GEMINI_API_KEY` (klucz z Google AI Studio) i `CONTACT_EMAIL` (podawany stronom i Wikidata w
nagłówku User-Agent scrapera).

Po zmianach:

```bash
sudo systemctl restart runing-api
```

## 3. Dostęp z internetu

### Szybki tunel (na start, bez domeny)

```bash
./deploy/tunnel-quick.sh
```

Wypisze adres `https://<losowe-słowa>.trycloudflare.com`. Wpisz go do `APP_BASE_URL`, ustaw
`COOKIE_SECURE=1` i zrestartuj `runing-api`. Ograniczenia:

- adres zmienia się przy każdym uruchomieniu (stare linki z maili przestają działać),
- tunel działa tylko, dopóki skrypt jest uruchomiony (np. w `tmux`).

Na prezentację projektu wystarczy.

### Stały tunel (gdy masz domenę podpiętą pod Cloudflare)

```bash
cloudflared tunnel login
```

```bash
cloudflared tunnel create runing
```

```bash
cloudflared tunnel route dns runing runing.twojadomena.pl
```

Utwórz `~/.cloudflared/config.yml` (w miejsce `<ID>` wpisz identyfikator z `tunnel create`):

```yaml
tunnel: <ID>
credentials-file: /home/<użytkownik>/.cloudflared/<ID>.json
ingress:
  - hostname: runing.twojadomena.pl
    service: http://127.0.0.1:8000
  - service: http_status:404
```

Zainstaluj jako usługę, która startuje z systemem:

```bash
sudo cloudflared --config ~/.cloudflared/config.yml service install
```

Potem `APP_BASE_URL=https://runing.twojadomena.pl`, `COOKIE_SECURE=1`, restart `runing-api`.

## 4. Laptop jako serwer

Żeby nie usypiał po zamknięciu klapy, w `/etc/systemd/logind.conf` ustaw:

```ini
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
```

```bash
sudo systemctl restart systemd-logind
```

Całkowite wyłączenie usypiania:

```bash
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
```

Pozostałe zalecenia:

- **Bateria:** jeśli BIOS albo Ustawienia → Zasilanie pozwalają, ogranicz ładowanie do ~80%, bo stałe 100% szybko ją zużywa.
- **Zapora:** tunel nie wymaga otwartych portów, a API słucha tylko na `127.0.0.1`.

```bash
sudo ufw default deny incoming && sudo ufw allow OpenSSH && sudo ufw enable
```

## 5. Codzienna obsługa

| Co | Polecenie |
|---|---|
| Stan usług | `systemctl status runing-api` |
| Logi strony | `journalctl -u runing-api -f` |
| Logi scrapera | `journalctl -u runing-scraper -n 200` |
| Kiedy następne uruchomienia | `systemctl list-timers 'runing-*'` |
| Scrapowanie teraz | `sudo systemctl start --no-block runing-scraper` |
| Kopia teraz | `sudo systemctl start runing-backup` |
| Aktualizacja z GitHuba | `./deploy/update.sh` |

`update.sh` robi `git pull` i ponownie uruchamia `install.sh` (przebudowa frontendu, zależności,
restart).

**Kopie zapasowe** leżą na tym samym dysku co dane, więc co jakiś czas skopiuj
`~/runing-backups` gdzie indziej (pendrive, dysk w chmurze). Przywrócenie:

```bash
sudo systemctl stop runing-api
```

```bash
gunzip -c ~/runing-backups/users_<data>.db.gz > ~/runing-data/users.db
```

```bash
sudo systemctl start runing-api
```

`discover_sources.py` (ręczne szukanie nowych źródeł) zapisuje podgląd `zrodla_podglad.txt` w
katalogu scrapera w repozytorium. To plik roboczy, nie dane aplikacji.
