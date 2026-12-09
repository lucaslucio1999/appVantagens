#!/usr/bin/env bash
set -Eeuo pipefail

APP_DIR="${APP_DIR:-/opt/vantagem}"
APP_USER="${APP_USER:-vantagem}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Execute como root: sudo bash deploy/atualizar_servidor.sh" >&2
  exit 1
fi
if [[ ! -d "$APP_DIR/.git" ]]; then
  echo "A instalação em $APP_DIR não é um checkout Git. Clone o repositório nessa pasta e preserve data/." >&2
  exit 1
fi
if ! id "$APP_USER" >/dev/null 2>&1; then
  echo "O usuário de serviço '$APP_USER' não existe. Rode primeiro instalar_servidor.sh." >&2
  exit 1
fi

PYTHON="$APP_DIR/.venv/bin/python"
DB_PATH="${VANTAGEM_DB:-}"
if [[ -z "$DB_PATH" && -f /etc/vantagem/vantagem.env ]]; then
  DB_PATH="$("$PYTHON" -c 'from pathlib import Path; p=Path("/etc/vantagem/vantagem.env"); rows=[x.partition("=")[2].strip().strip("\"\x27") for x in p.read_text().splitlines() if x.startswith("VANTAGEM_DB=")]; print(rows[0] if rows else "")')"
fi
DB_PATH="${DB_PATH:-$APP_DIR/data/vantagem.sqlite3}"
if [[ -f "$DB_PATH" ]]; then
  BACKUP_DIR="$(dirname -- "$DB_PATH")/backups"
  install -d -o "$APP_USER" -g "$APP_USER" "$BACKUP_DIR"
  BACKUP_PATH="$BACKUP_DIR/vantagem-$(date -u +%Y%m%dT%H%M%SZ).sqlite3"
  sudo -u "$APP_USER" "$PYTHON" - "$DB_PATH" "$BACKUP_PATH" <<'PY'
import sqlite3, sys
source, target = sys.argv[1:]
with sqlite3.connect(source) as src, sqlite3.connect(target) as dst:
    src.backup(dst)
PY
  echo "Backup do SQLite salvo em $BACKUP_PATH"
fi

echo "Buscando a versão mais recente do repositório..."
sudo -u "$APP_USER" git -C "$APP_DIR" pull --ff-only

echo "Atualizando dependências e migrando o SQLite sem apagar os dados..."
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"
sudo -u "$APP_USER" "$PYTHON" "$APP_DIR/database.py"

install -m 644 "$APP_DIR/deploy/vantagem.service" /etc/systemd/system/vantagem.service
install -m 644 "$APP_DIR/deploy/atualizar-ofertas.service" /etc/systemd/system/atualizar-ofertas.service
install -m 644 "$APP_DIR/deploy/atualizar-ofertas.timer" /etc/systemd/system/atualizar-ofertas.timer
systemctl daemon-reload
systemctl enable --now atualizar-ofertas.timer
systemctl restart atualizar-ofertas.timer
systemctl restart vantagem.service
systemctl start atualizar-ofertas.service

echo "Atualização concluída."
systemctl --no-pager --full status vantagem.service atualizar-ofertas.timer
