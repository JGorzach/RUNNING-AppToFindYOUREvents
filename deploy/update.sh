#!/usr/bin/env bash
# Aktualizacja po zmianach w repozytorium: pobiera kod i ponownie uruchamia instalację
# (zależności, build strony, pliki usług, restart API). Dane w ~/runing-data i pliki .env zostają.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
git -C "$REPO_DIR" pull --ff-only
exec "$REPO_DIR/deploy/install.sh" "$@"
