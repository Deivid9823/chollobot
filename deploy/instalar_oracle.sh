#!/usr/bin/env bash
# Instala CholloBot como servicio systemd en Oracle Cloud Always Free (Ubuntu).
set -euo pipefail

APP=/opt/chollobot
SRC="$(cd "$(dirname "$0")/.." && pwd)"

if [ ! -f "$SRC/.env" ]; then
  echo "Falta $SRC/.env con TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID."
  exit 1
fi

sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip

sudo mkdir -p "$APP/data"
sudo cp -r "$SRC"/*.py "$SRC/config.json" "$SRC/requirements.txt" "$SRC/.env" "$APP/"
sudo chown -R "$USER":"$USER" "$APP"

cd "$APP"
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

sed "s/^User=.*/User=$USER/" "$SRC/deploy/chollobot.service" | sudo tee /etc/systemd/system/chollobot.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now chollobot.service
sudo systemctl --no-pager status chollobot.service | head -n 15
