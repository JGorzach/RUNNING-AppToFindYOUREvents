#!/usr/bin/env bash
# Instalacja RUN.ING na Ubuntu (22.04 / 24.04) jako usługi systemowe.
#
#   ./deploy/install.sh                     – aplikacja + scraper + kopie zapasowe
#   ./deploy/install.sh --with-cloudflared  – dodatkowo instaluje cloudflared (dostęp z internetu)
#
# Uruchamiaj jako zwykły użytkownik (NIE przez sudo) – skrypt sam poprosi o hasło tam, gdzie trzeba.
# Można uruchamiać wielokrotnie: niczego nie nadpisuje (pliki .env i dane zostają).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRAPER_DIR="$REPO_DIR/scraper⁄bazadanych"
APP_USER="$(id -un)"
DATA_DIR="${DATA_DIR:-$HOME/runing-data}"
WITH_CLOUDFLARED=0
[[ "${1:-}" == "--with-cloudflared" ]] && WITH_CLOUDFLARED=1

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[!] %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m[BŁĄD] %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -ne 0 ]] || die "Nie uruchamiaj przez sudo – uruchom jako zwykły użytkownik: ./deploy/install.sh"
[[ -f "$REPO_DIR/backend/app.py" && -d "$SCRAPER_DIR" ]] || die "Nie znaleziono projektu w $REPO_DIR"

# ---------------------------------------------------------------------------
step "1/8 Pakiety systemowe (python, sqlite3, git, curl)"
sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-venv python3-pip sqlite3 git curl

# ---------------------------------------------------------------------------
step "2/8 Node.js (Vite 8 wymaga Node 20.19+ – wersja z apt Ubuntu jest za stara)"
node_ok() {
  command -v node >/dev/null || return 1
  local v; v="$(node -p 'process.versions.node')"
  local major="${v%%.*}" minor; minor="$(echo "$v" | cut -d. -f2)"
  (( major > 22 || (major == 22 && minor >= 12) || (major == 20 && minor >= 19) ))
}
if node_ok; then
  echo "Node $(node -v) – OK"
else
  sudo snap install node --classic --channel=22
  hash -r
  node_ok || die "Node nadal za stary. Sprawdź: which node (może stara wersja z apt przesłania snap: sudo apt remove nodejs)"
fi

# ---------------------------------------------------------------------------
step "3/8 Backend (FastAPI) – środowisko Pythona"
python3 -m venv "$REPO_DIR/backend/.venv"
"$REPO_DIR/backend/.venv/bin/pip" install -q --upgrade pip
"$REPO_DIR/backend/.venv/bin/pip" install -q -r "$REPO_DIR/backend/requirements.txt"

# ---------------------------------------------------------------------------
step "4/8 Scraper – środowisko Pythona + przeglądarka Chromium (kilka minut)"
python3 -m venv "$SCRAPER_DIR/.venv"
"$SCRAPER_DIR/.venv/bin/pip" install -q --upgrade pip
"$SCRAPER_DIR/.venv/bin/pip" install -q -r "$SCRAPER_DIR/requirements.txt"
sudo "$SCRAPER_DIR/.venv/bin/python" -m playwright install-deps chromium
"$SCRAPER_DIR/.venv/bin/python" -m playwright install chromium

# ---------------------------------------------------------------------------
step "5/8 Katalog danych ($DATA_DIR) i pliki konfiguracyjne"
mkdir -p "$DATA_DIR"
chmod 700 "$DATA_DIR"   # maile i hashe haseł użytkowników
for f in wydarzenia.db wydarzenia_sportowe.json; do
  if [[ ! -f "$DATA_DIR/$f" && -f "$SCRAPER_DIR/$f" ]]; then
    cp "$SCRAPER_DIR/$f" "$DATA_DIR/$f"
    echo "Skopiowano startowe dane: $f"
  fi
done

if [[ ! -f "$REPO_DIR/backend/.env" ]]; then
  cp "$REPO_DIR/backend/.env.example" "$REPO_DIR/backend/.env"
  chmod 600 "$REPO_DIR/backend/.env"
  warn "Utworzono backend/.env – uzupełnij SMTP_* i APP_BASE_URL (patrz deploy/README.md)"
fi
if [[ ! -f "$SCRAPER_DIR/.env" ]]; then
  cp "$SCRAPER_DIR/envkalka.txt" "$SCRAPER_DIR/.env"
  chmod 600 "$SCRAPER_DIR/.env"
  warn "Utworzono scraper⁄bazadanych/.env – wpisz GEMINI_API_KEY i CONTACT_EMAIL"
fi

# ---------------------------------------------------------------------------
step "6/8 Budowanie strony (npm ci + npm run build)"
(cd "$REPO_DIR/frontend" && npm ci --no-audit --no-fund && npm run build)

# ---------------------------------------------------------------------------
step "7/8 Usługi systemd (strona/API, scraper 2× dziennie, kopia zapasowa codziennie)"
for unit in "$REPO_DIR"/deploy/systemd/*.{service,timer}; do
  sed -e "s|@USER@|$APP_USER|g" \
      -e "s|@REPO_DIR@|$REPO_DIR|g" \
      -e "s|@SCRAPER_DIR@|$SCRAPER_DIR|g" \
      -e "s|@DATA_DIR@|$DATA_DIR|g" \
      "$unit" | sudo tee "/etc/systemd/system/$(basename "$unit")" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable --now runing-api.service runing-scraper.timer runing-backup.timer
sudo systemctl restart runing-api.service   # po ponownej instalacji – nowa wersja kodu

# ---------------------------------------------------------------------------
if (( WITH_CLOUDFLARED )); then
  step "8/8 cloudflared (tunel Cloudflare – dostęp z internetu bez otwierania portów)"
  if command -v cloudflared >/dev/null; then
    echo "cloudflared już zainstalowany: $(cloudflared --version)"
  else
    arch="$(dpkg --print-architecture)"
    tmp="$(mktemp -d)"
    curl -fsSL -o "$tmp/cloudflared.deb" \
      "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${arch}.deb"
    sudo dpkg -i "$tmp/cloudflared.deb"
    rm -rf "$tmp"
  fi
else
  step "8/8 cloudflared pominięty (dodaj --with-cloudflared, żeby udostępnić stronę w internecie)"
fi

# ---------------------------------------------------------------------------
step "Sprawdzenie"
for i in {1..10}; do
  curl -fsS -o /dev/null http://127.0.0.1:8000/api/events && break
  sleep 1
done
if curl -fsS -o /dev/null http://127.0.0.1:8000/; then
  echo "Strona działa: http://localhost:8000"
else
  warn "Strona nie odpowiada. Logi: journalctl -u runing-api -n 50"
fi
systemctl list-timers 'runing-*' --no-pager || true

cat <<EOF

Gotowe. Dalsze kroki (szczegóły w deploy/README.md):
  1. Uzupełnij:  $REPO_DIR/backend/.env  oraz  $SCRAPER_DIR/.env
     potem:      sudo systemctl restart runing-api
  2. Pierwsze scrapowanie (opcjonalnie od razu):  sudo systemctl start runing-scraper
  3. Dostęp z internetu:  ./deploy/tunnel-quick.sh
EOF
