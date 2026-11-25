#!/usr/bin/env bash
# Instala CholloBot como servicio en un servidor Ubuntu (Oracle Cloud Always Free, x86 o ARM).
# Uso, desde la carpeta del bot en el servidor:   bash setup.sh
set -euo pipefail

APP=/opt/chollobot
SRC="$(cd "$(dirname "$0")" && pwd)"

if [ ! -f "$SRC/.env" ]; then
  echo "Falta el archivo .env (copia .env.example a .env y pon tu TELEGRAM_TOKEN)."; exit 1
fi

echo "→ Paquetes del sistema"
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip

echo "→ Swap de 2 GB (Chromium agradece memoria extra en máquinas pequeñas)"
if ! swapon --show | grep -q /swapfile; then
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
  sudo mkswap /swapfile && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "→ Copiando el bot a $APP"
sudo mkdir -p "$APP"
sudo cp "$SRC"/bot.py "$SRC"/stores.py "$SRC"/requirements.txt "$SRC"/.env "$APP"/
sudo chown -R "$USER":"$USER" "$APP"

echo "→ Entorno de Python + Chromium"
cd "$APP"
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt
.venv/bin/python -m playwright install --with-deps chromium

echo "→ Servicio systemd (arranca solo y se reinicia si falla)"
sudo tee /etc/systemd/system/chollobot.service >/dev/null <<EOF
[Unit]
Description=CholloBot (Telegram)
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$APP
ExecStart=$APP/.venv/bin/python bot.py
Restart=always
RestartSec=15

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now chollobot
sleep 3
sudo systemctl --no-pager status chollobot | head -n 12
echo
echo "Listo. Escribe /start a tu bot en Telegram."
echo "Logs en directo:  journalctl -u chollobot -f"
