#!/usr/bin/env bash
set -Eeuo pipefail

# Instala a aplicação Vantagem em Ubuntu/Debian e habilita coleta horária.
# Uso: sudo bash instalar_servidor.sh

APP_DIR="${APP_DIR:-/opt/vantagem}"
APP_USER="${APP_USER:-vantagem}"
CONFIG_DIR="/etc/vantagem"
ENV_FILE="$CONFIG_DIR/vantagem.env"
SERVICE_DIR="/etc/systemd/system"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Execute como root: sudo bash instalar_servidor.sh" >&2
  exit 1
fi

if [[ ! -f "$(dirname "$0")/server.py" || ! -f "$(dirname "$0")/requirements.txt" ]]; then
  echo "Rode este script na pasta do projeto (server.py e requirements.txt precisam estar junto)." >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "$0")" && pwd)"

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 python3-venv python3-pip nginx openssl ca-certificates git

if ! id "$APP_USER" >/dev/null 2>&1; then
  useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
fi
install -d -o "$APP_USER" -g "$APP_USER" "$APP_DIR"
if [[ "$SCRIPT_DIR" != "$APP_DIR" ]]; then
  echo "Copiando aplicação para $APP_DIR..."
  tar -C "$SCRIPT_DIR" --exclude='./.git' --exclude='./.venv' --exclude='./python_packages' --exclude='./sources' --exclude='./data' -cf - . \
    | tar -C "$APP_DIR" -xf -
fi
install -d -o "$APP_USER" -g "$APP_USER" "$APP_DIR/data" "$CONFIG_DIR"

if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
  sudo -u "$APP_USER" python3 -m venv "$APP_DIR/.venv"
fi
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install --upgrade pip
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"

if [[ ! -f "$ENV_FILE" ]]; then
  read -r -p "E-mail de login: " LOGIN_EMAIL
  while [[ -z "$LOGIN_EMAIL" ]]; do
    echo "O e-mail não pode ficar vazio."
    read -r -p "E-mail de login: " LOGIN_EMAIL
  done
  read -r -s -p "Senha de login (mínimo 12 caracteres): " LOGIN_PASSWORD
  echo
  while (( ${#LOGIN_PASSWORD} < 12 )); do
    echo "Use uma senha com pelo menos 12 caracteres."
    read -r -s -p "Senha de login: " LOGIN_PASSWORD
    echo
  done
  PASSWORD_HASH="$(sudo -u "$APP_USER" "$APP_DIR/.venv/bin/python" -c 'import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass.getpass()))' <<<"$LOGIN_PASSWORD")"
  unset LOGIN_PASSWORD
  cat > "$ENV_FILE" <<EOF
VANTAGEM_SECRET=$(openssl rand -hex 32)
VANTAGEM_USER=$LOGIN_EMAIL
VANTAGEM_PASSWORD_HASH=$PASSWORD_HASH
VANTAGEM_DB=$APP_DIR/data/vantagem.sqlite3
COOKIE_SECURE=1
GEMINI_API_KEY=
GEMINI_MODEL=gemini-3.1-flash-lite
VAPID_PUBLIC_KEY=
VAPID_PRIVATE_KEY=$CONFIG_DIR/vapid-private.pem
VAPID_SUBJECT=mailto:$LOGIN_EMAIL
EOF
  chmod 600 "$ENV_FILE"
  chown root:root "$ENV_FILE"
else
  echo "Mantendo configuração existente: $ENV_FILE"
fi

chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chmod 750 "$APP_DIR/data"
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/python" "$APP_DIR/database.py"

install -m 644 "$APP_DIR/deploy/vantagem.service" "$SERVICE_DIR/vantagem.service"
install -m 644 "$APP_DIR/deploy/atualizar-ofertas.service" "$SERVICE_DIR/atualizar-ofertas.service"
install -m 644 "$APP_DIR/deploy/atualizar-ofertas.timer" "$SERVICE_DIR/atualizar-ofertas.timer"
systemctl daemon-reload
systemctl enable --now vantagem.service
systemctl enable --now atualizar-ofertas.timer
systemctl start atualizar-ofertas.service

echo
echo "Instalação concluída. Aplicação local: http://127.0.0.1:8000"
echo "Configuração: $ENV_FILE"
echo "Estado: systemctl status vantagem.service atualizar-ofertas.timer"
echo "Logs da coleta: journalctl -u atualizar-ofertas.service -n 100 --no-pager"
echo "Configure HTTPS no Nginx antes de acessar pela internet; depois mantenha COOKIE_SECURE=1."
