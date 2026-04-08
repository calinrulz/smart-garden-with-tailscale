#!/bin/bash
# ============================================================
# Garden Irrigation System – Raspberry Pi Zero 2W Setup
# Run as root: sudo bash setup.sh
# ============================================================
set -e

echo ">>> Setting timezone to Europe/Bucharest"
timedatectl set-timezone Europe/Bucharest

echo ">>> Updating package list"
apt-get update -y

echo ">>> Installing system dependencies"
apt-get install -y \
    python3-venv \
    python3-dev \
    sqlite3 \
    tesseract-ocr \
    libopenblas-dev \
    libcap-dev \
    libcamera-apps \
    git \
    python3-numpy \
    python3-opencv \
    python3-rpi.gpio \
    python3-spidev

echo ">>> Creating project directory"
PROJECT_DIR="/home/pi/garden"
mkdir -p "$PROJECT_DIR"
cd "$PROJECT_DIR"

echo ">>> Creating Python virtual environment"
python3 -m venv venv

echo ">>> Generating requirements.txt"
cat > requirements.txt << 'EOF'
requests==2.31.0
pytz==2024.1
schedule==1.2.1
pytesseract==0.3.10
python-dotenv==1.0.1
sdnotify==0.3.2
# numpy, opencv, RPi.GPIO and spidev come from apt — do NOT add them here.
# Compiling them via pip OOM-crashes the Pi Zero 2W (512MB RAM).
EOF

echo ">>> Installing Python packages into venv"
venv/bin/pip install --upgrade pip
venv/bin/pip install -r requirements.txt

echo ">>> Removing any pip-installed compiled packages (prevent numpy version conflicts)"
# Do NOT use 'pip uninstall' for these — if cv2/numpy are already symlinked to
# system dirs (owned by root), pip fails with a cross-device permission error.
# sudo rm is the only reliable approach.
PYTHON_VER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
SITE_PKG="$PROJECT_DIR/venv/lib/python${PYTHON_VER}/site-packages"
sudo rm -rf \
    "$SITE_PKG"/cv2 \
    "$SITE_PKG"/cv2*.dist-info \
    "$SITE_PKG"/opencv* \
    "$SITE_PKG"/numpy \
    "$SITE_PKG"/numpy*.dist-info \
    "$SITE_PKG"/numpy*.egg-info
venv/bin/pip uninstall -y opencv-python-headless opencv-python 2>/dev/null || true

echo ">>> Linking system packages into venv (GPIO, SPI, numpy, opencv)"
# Venvs isolate from system site-packages by default. We symlink the apt-installed
# compiled packages in so imports work without recompiling anything.
PYTHON_VER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
SITE_PKG="$PROJECT_DIR/venv/lib/python${PYTHON_VER}/site-packages"
SYS_SITE="/usr/lib/python3/dist-packages"

for pkg in RPi spidev numpy cv2; do
    for item in "$SYS_SITE"/${pkg}* "$SYS_SITE"/${pkg,,}*; do
        if [ -e "$item" ]; then
            dest="$SITE_PKG/$(basename "$item")"
            sudo rm -rf "$dest"
            sudo ln -sf "$item" "$dest" && echo "  Linked: $item"
        fi
    done
done

# numpy also ships a .libs or extra top-level directory on some builds
for item in "$SYS_SITE"/numpy*.dist-info "$SYS_SITE"/numpy*.egg-info; do
    if [ -e "$item" ]; then
        dest="$SITE_PKG/$(basename "$item")"
        sudo rm -rf "$dest"
        sudo ln -sf "$item" "$dest" && echo "  Linked: $item"
    fi
done

echo ">>> Verifying imports inside venv"
venv/bin/python3 -c "import numpy; print('  numpy:', numpy.__version__)"   || echo "  WARNING: numpy import failed"
venv/bin/python3 -c "import cv2;   print('  cv2:  ', cv2.__version__)"     || echo "  WARNING: cv2 import failed"
venv/bin/python3 -c "import RPi.GPIO; print('  RPi.GPIO: ok')"             || echo "  WARNING: RPi.GPIO import failed"
venv/bin/python3 -c "import spidev;   print('  spidev:   ok')"             || echo "  WARNING: spidev import failed"

echo ">>> Creating .env file (fill in your values!)"
cat > .env << 'EOF'
OPENWEATHER_API_KEY=your_api_key_here
LAT=44.4268
LON=26.1025
NOTIFICATION_EMAIL=your_email@gmail.com
GMAIL_APP_PASSWORD=your_gmail_app_password
NOTIFICATION_FROM=your_email@gmail.com
EOF
chmod 600 .env

echo ""
echo ">>> Installing Tailscale (remote access via VPN)"
curl -fsSL https://tailscale.com/install.sh | sh

echo ">>> Enabling Tailscale service"
systemctl enable --now tailscaled

echo ""
echo ">>> Setup complete."
echo "    Edit /home/pi/garden/.env with your real credentials before running scripts."
echo ""
echo ">>> Tailscale next steps:"
echo "    1. Run: sudo tailscale up"
echo "    2. Open the printed URL in a browser and log in to authorise this device."
echo "    3. After authorisation, run: tailscale ip -4"
echo "       Copy the 100.x.x.x address — use it to SSH from anywhere:"
echo "       ssh calinrulz@100.x.x.x"
echo ""
echo "    To make SSH available over Tailscale on every boot, no extra config is needed."
echo "    Tailscale runs as a systemd service and reconnects automatically."
