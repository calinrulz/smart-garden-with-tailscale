#!/bin/bash
# install_services.sh – Writes systemd unit files and enables timers.
# Run as root: sudo bash install_services.sh
#
# Detects the invoking user and project directory automatically.
# Override by setting PROJECT before calling:
#   PROJECT=/custom/path sudo bash install_services.sh
set -e

UNIT_DIR="/etc/systemd/system"

# Detect the real user even when called with sudo
REAL_USER="${SUDO_USER:-$(whoami)}"
# Default project dir: ~/SmartGarden of the real user, overridable
PROJECT="${PROJECT:-/home/${REAL_USER}/SmartGarden}"

if [ ! -f "$PROJECT/.env" ]; then
    echo "ERROR: $PROJECT/.env not found."
    echo "       Set PROJECT=/your/path before running, or create the .env file first."
    exit 1
fi

echo ">>> Installing services for user '$REAL_USER', project '$PROJECT'"
echo ">>> Writing systemd unit files to $UNIT_DIR"

# ---- garden-weather.service ----
cat > "$UNIT_DIR/garden-weather.service" << EOF
[Unit]
Description=Garden – Weather Fetcher
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${REAL_USER}
WorkingDirectory=${PROJECT}
ExecStart=${PROJECT}/venv/bin/python3 ${PROJECT}/weather_fetcher.py
Restart=on-failure
RestartSec=60s
StandardOutput=journal
StandardError=journal
EnvironmentFile=${PROJECT}/.env
EOF

# ---- garden-weather.timer ----
cat > "$UNIT_DIR/garden-weather.timer" << EOF
[Unit]
Description=Garden – Weather Fetcher Timer (every hour on the :00)

[Timer]
OnCalendar=*-*-* *:00:00
Persistent=true
Unit=garden-weather.service

[Install]
WantedBy=timers.target
EOF

# ---- garden-meter.service ----
cat > "$UNIT_DIR/garden-meter.service" << EOF
[Unit]
Description=Garden – OCR Water Meter Reader
After=network.target

[Service]
Type=oneshot
User=${REAL_USER}
WorkingDirectory=${PROJECT}
ExecStart=${PROJECT}/venv/bin/python3 ${PROJECT}/meter_reader.py
StandardOutput=journal
StandardError=journal
EnvironmentFile=${PROJECT}/.env
EOF

# ---- garden-meter.timer ----
cat > "$UNIT_DIR/garden-meter.timer" << EOF
[Unit]
Description=Garden – OCR Water Meter Timer (daily at 00:05)

[Timer]
OnCalendar=*-*-* 00:05:00
Persistent=true
Unit=garden-meter.service

[Install]
WantedBy=timers.target
EOF

# ---- garden-main.service ----
cat > "$UNIT_DIR/garden-main.service" << EOF
[Unit]
Description=Garden – Main Irrigation Brain
After=network-online.target garden-weather.service
Wants=network-online.target

[Service]
Type=notify
User=${REAL_USER}
WorkingDirectory=${PROJECT}
ExecStart=${PROJECT}/venv/bin/python3 ${PROJECT}/main_program.py
Restart=on-failure
RestartSec=120s
StandardOutput=journal
StandardError=journal
EnvironmentFile=${PROJECT}/.env
TimeoutStopSec=30
WatchdogSec=300
NotifyAccess=main
EOF

# ---- garden-main.timer ----
cat > "$UNIT_DIR/garden-main.timer" << EOF
[Unit]
Description=Garden – Main Irrigation Brain Timer (daily at 03:00)

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
Unit=garden-main.service

[Install]
WantedBy=timers.target
EOF

echo ">>> Reloading systemd daemon"
systemctl daemon-reload

echo ">>> Enabling and starting timers"
systemctl enable --now garden-weather.timer
systemctl enable --now garden-meter.timer
systemctl enable --now garden-main.timer

echo ""
echo ">>> Done. Check status with:"
echo "    systemctl list-timers --all | grep garden"
echo "    journalctl -u garden-main.service -f"