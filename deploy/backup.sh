#!/usr/bin/env bash
# Kopia baz: konta (users.db) i wydarzenia (wydarzenia.db) z katalogu danych.
# sqlite3 ".backup" robi spójną kopię także wtedy, gdy aplikacja akurat pisze do bazy.
set -euo pipefail

DATA_DIR="${DATA_DIR:-$HOME/runing-data}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/runing-backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
STAMP="$(date +%Y-%m-%d_%H%M)"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"   # w kopii są maile i hashe haseł użytkowników

for db in "$DATA_DIR/users.db" "$DATA_DIR/wydarzenia.db"; do
  [[ -f "$db" ]] || continue
  name="$(basename "$db" .db)"
  out="$BACKUP_DIR/${name}_${STAMP}.db"
  if command -v sqlite3 >/dev/null; then
    sqlite3 "$db" ".backup '$out'"
  else  # zapasowo: ten sam mechanizm backupu przez moduł sqlite3 Pythona
    python3 -c 'import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()' "$db" "$out"
  fi
  gzip -f "$out"
done

find "$BACKUP_DIR" -name '*.db.gz' -mtime +"$KEEP_DAYS" -delete
echo "Kopia zapisana w $BACKUP_DIR"
