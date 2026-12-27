#!/usr/bin/env bash
# Sets the bot up as a service on an Ubuntu or Debian server.
# Run it from the repo folder as your normal user: bash deploy/install.sh
# Safe to run again, for example after an update.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=$PWD
ME=$(id -un)
TZ_NAME=${BOT_TZ:-Asia/Colombo}      # the daily loss limit resets at midnight here

if [ "$ME" = root ]; then
  echo "Run this as a normal user (for example ubuntu), not as root."; exit 1
fi

echo "1/4 Checking that Bybit accepts this server..."
code=$(curl -s -o /dev/null -m 15 -w '%{http_code}' https://api-demo.bybit.com/v5/market/time || true)
if [ "$code" != 200 ]; then
  echo "Bybit answered '$code' instead of 200, so the bot can't trade from this server."
  echo "403 means Bybit blocks this location or provider. Use a server in another supported country."
  exit 1
fi

echo "2/4 Installing Python packages..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3-venv >/dev/null
[ -d venv ] || python3 -m venv venv
venv/bin/pip install -q -r requirements.txt

echo "3/4 Preparing settings..."
[ -f .env ] || cp .env.example .env
chmod 600 .env
if [ -f telegram.session ]; then chmod 600 telegram.session; fi

echo "4/4 Creating the service..."
sudo tee /etc/systemd/system/signalbot.service >/dev/null <<UNIT
[Unit]
Description=Telegram to Bybit demo bot
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User=$ME
WorkingDirectory=$DIR
ExecStart=$DIR/venv/bin/python -m signalbot run
Environment=TZ=$TZ_NAME PYTHONUNBUFFERED=1
Restart=always
RestartSec=30
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
echo "Done. The bot is installed but not started. Next steps are in README.md, 'Run it in the cloud'."
