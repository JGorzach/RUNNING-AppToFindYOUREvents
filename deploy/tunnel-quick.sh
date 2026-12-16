#!/usr/bin/env bash
# Szybki tunel Cloudflare: publiczny adres https://….trycloudflare.com bez domeny i bez konta.
# Adres jest losowy i zmienia się po każdym uruchomieniu – dobre na prezentację, nie na stałe.
set -euo pipefail

if ! command -v cloudflared >/dev/null; then
  echo "Brak cloudflared – uruchom: ./deploy/install.sh --with-cloudflared" >&2
  exit 1
fi
if ! curl -fsS -o /dev/null http://127.0.0.1:8000/api/auth/me; then
  echo "Aplikacja nie odpowiada na porcie 8000 – sprawdź: systemctl status runing-api" >&2
  exit 1
fi

cat <<'INFO'
Za chwilę pojawi się adres https://….trycloudflare.com – to adres Twojej strony.
Żeby linki w mailach (aktywacja konta, reset hasła) prowadziły pod ten adres:
  1. wpisz go w backend/.env jako APP_BASE_URL=https://….trycloudflare.com
  2. sudo systemctl restart runing-api
Zatrzymanie tunelu: Ctrl+C
INFO
exec cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000
