# Garden Irrigation System – Raspberry Pi Zero 2W

A fully automated garden irrigation system with weather-aware scheduling,
soil moisture sensing, water meter OCR, and multiple hardware/software
failsafes. Runs headlessly on a Raspberry Pi Zero 2W via systemd.

---

## Project Structure

```
/home/calinrulz/SmartGarden/
├── .env                      ← Secrets (API key, email, GPS) — never commit this
├── garden.db                 ← SQLite database (auto-created by init_db.py)
├── init_db.py                ← Run once to create DB tables
├── capabilities.py           ← Hardware probe — detects what's connected at boot
├── weather_fetcher.py        ← Runs hourly, writes weather data to DB
├── meter_reader.py           ← Runs daily at 00:05, OCR reads water meter
├── main_program.py           ← Irrigation brain: schedule, GPIO, kill-switch
├── water_now.py              ← Manual watering control (start / stop / status)
├── relay_test.py             ← Interactive relay click test
├── setup.sh                  ← Full system setup script (run once as root)
├── install_services.sh       ← Installs and enables systemd timers
├── requirements.txt
├── venv/                     ← Python virtual environment
├── logs/
│   ├── weather_fetcher.log
│   ├── meter_reader.log
│   ├── main_program.log
│   └── manual_watering.log
├── meter_images/             ← Timestamped meter photos (kept for debugging)
└── watering.lock             ← Written during active sessions, deleted on finish
```

---

## Fresh Install on a New Pi — Step by Step

### 1 — Flash & first boot

- Flash **Raspberry Pi OS Lite 64-bit** (Bookworm) to a microSD card
- In Raspberry Pi Imager → Advanced settings:
  - Set hostname (e.g. `smart-garden`)
  - Enable SSH
  - Set username to `calinrulz` and a password
  - Configure Wi-Fi SSID and password
- Boot, wait ~60 s, then SSH in:

```bash
ssh calinrulz@smart-garden.local
```

### 2 — Copy project files

```bash
# Option A: clone from your repo
git clone <your-repo-url> /home/calinrulz/SmartGarden

# Option B: copy files manually from another machine
scp -r ./SmartGarden calinrulz@smart-garden.local:/home/calinrulz/
```

### 3 — Fix ownership before anything else

If files were copied as root or transferred via sudo, reset ownership now.
This prevents pip and Python from hitting permission errors later.

```bash
sudo chown -R calinrulz:calinrulz /home/calinrulz/SmartGarden
```

### 4 — Run setup

```bash
cd /home/calinrulz/SmartGarden
sudo bash setup.sh
```

This installs all apt packages (numpy, opencv, GPIO, SPI, tesseract),
creates the venv, installs pip packages, symlinks compiled packages into
the venv, and scaffolds the `.env` file.

### 5 — Enable SPI (required for MCP3008 soil sensors)

Only needed if you have soil sensors wired up. Skip if running relay-only.

```bash
sudo raspi-config
# Interface Options → SPI → Enable → reboot
```

### 6 — Fill in .env

```bash
nano /home/calinrulz/SmartGarden/.env
```

| Variable              | Description                                                                                               |
| --------------------- | --------------------------------------------------------------------------------------------------------- |
| `OPENWEATHER_API_KEY` | Free API key from openweathermap.org                                                                      |
| `LAT` / `LON`         | GPS coordinates of your garden                                                                            |
| `NOTIFICATION_EMAIL`  | Where to send alerts                                                                                      |
| `NOTIFICATION_FROM`   | Gmail address used to send                                                                                |
| `GMAIL_APP_PASSWORD`  | Gmail App Password — not your login password. Generate at myaccount.google.com → Security → App passwords |

### 7 — Initialise the database

```bash
cd /home/calinrulz/SmartGarden
source venv/bin/activate
python3 init_db.py
```

### 8 — Test each script manually before enabling timers

```bash
source venv/bin/activate

# Check what hardware was detected
python3 -c "from capabilities import caps; print(caps)"

# Test relay click (safe — does not need 12V connected)
python3 relay_test.py

# Fetch weather and write to DB
python3 weather_fetcher.py

# Attempt meter OCR (exits cleanly if no camera connected)
python3 meter_reader.py

# Run the irrigation brain (waits for next sun event — Ctrl+C to exit)
python3 main_program.py
```

### 9 — Install systemd services

```bash
sudo bash install_services.sh
```

`install_services.sh` auto-detects the username and project path from
`$SUDO_USER` — no hardcoded paths to edit.

### 10 — Verify timers are running

```bash
systemctl list-timers --all | grep garden
journalctl -u garden-weather.service -f
```

---

## Manual Watering — water_now.py

Use this to start, stop, or check watering at any time without touching
the automatic schedule.

```bash
cd /home/calinrulz/SmartGarden
source venv/bin/activate

# Start watering for the default 10 minutes
python3 water_now.py start

# Start for a specific duration (1–90 minutes)
python3 water_now.py start 25

# Stop immediately — works on both manual and auto sessions
python3 water_now.py stop

# Show what is currently running and the relay pin state
python3 water_now.py status
```

**How it interacts with the automatic schedule:**

- If an auto session is running, `start` refuses and asks you to stop first
- A completed manual session writes a lockfile — if the next scheduled
  auto session falls within 6 hours it will be skipped to prevent
  double-watering
- `Ctrl+C` during a manual session closes the valve cleanly before exiting

---

## Relay Test — relay_test.py

Verifies relay wiring before connecting the 12V valve circuit. Safe to run
with only the Pi and relay module connected.

```bash
source venv/bin/activate
python3 relay_test.py
```

Runs three tests: a 2-second single click, three rapid clicks, and a manual
toggle mode. You should hear a click and see the relay LED change on each.

---

## Hardware Operating Modes

The system auto-detects connected hardware at startup via `capabilities.py`
and adjusts behaviour accordingly. No config changes needed when adding or
removing hardware.

| Hardware present | Mode            | What changes                                            |
| ---------------- | --------------- | ------------------------------------------------------- |
| Relay only       | Minimal         | Weather-only duration, no sensor override, no meter OCR |
| Relay + sensors  | Relay + Sensors | Full duration algorithm including soil override         |
| Relay + camera   | Relay + Camera  | Weather-only duration, meter OCR runs                   |
| All connected    | Full            | Everything active                                       |

To see what was detected on the last boot:

```bash
journalctl -u garden-main.service | grep "\[caps\]"
```

---

## Fallback & Safety Systems

### Internet outage

`weather_fetcher.py` retries every 5 minutes internally. If the outage
lasts more than 24 hours, `main_program.py` falls back to safe defaults
(25°C, no rain, base 30 min duration) and sends an email alert.

### Power outage mid-session

The solenoid valve is Normally Closed — it springs shut immediately with
no power. On reboot, a lockfile check prevents re-watering within 6 hours.

### Process hang

The systemd watchdog (`WatchdogSec=300`) kills and restarts `main_program.py`
if it stops responding for 5 minutes. GPIO resets on restart, closing the valve.

### Valve stuck open in software

A `threading.Timer` hard-cuts the valve after 120 minutes regardless of
what the rest of the code is doing. Sends a critical email when triggered.

### Sun times API failure

Falls back to fixed times: 06:00 and 20:00 local time (UTC+3 EEST).
Adjust the fallback hours in `get_sun_times_with_fallback()` in
`main_program.py` if your timezone offset changes.

### Hardware-level safety (recommended)

Fit a **mechanical 24-hour outlet timer** (€5–10) on the 12V PSU.
Set the ON window to cover only the watering hours (e.g. 05:00–21:00).
This cuts power to the valve completely outside that window, independent
of all software.

---

## Wiring Summary

| Component           | Pi Zero 2W pin         | Notes                           |
| ------------------- | ---------------------- | ------------------------------- |
| Relay IN            | BCM 17 (Pin 11)        | Active-LOW: GPIO LOW = valve ON |
| Relay VCC           | 5V (Pin 2)             |                                 |
| Relay GND           | GND (Pin 6)            |                                 |
| MCP3008 VDD + VREF  | 3.3V (Pin 1)           | Tie both pins together          |
| MCP3008 AGND + DGND | GND (Pin 9)            | Tie both pins together          |
| MCP3008 CLK         | BCM 11 / SCLK (Pin 23) |                                 |
| MCP3008 DOUT        | BCM 9 / MISO (Pin 21)  |                                 |
| MCP3008 DIN         | BCM 10 / MOSI (Pin 19) |                                 |
| MCP3008 CS/SHDN     | BCM 8 / CE0 (Pin 24)   |                                 |
| Sensors ×4 AOUT     | MCP3008 CH0–CH3        | One sensor per channel          |
| Sensors ×4 VCC      | 3.3V rail              | Share with MCP3008 VDD          |
| Sensors ×4 GND      | GND rail               |                                 |
| Pi Camera Module 3  | CSI ribbon connector   | Top of board, near Pin 1        |
| 12V PSU +           | Relay COM terminal     | Screw terminal on relay board   |
| Relay NO terminal   | Solenoid wire 1        | NO = opens when relay fires     |
| Solenoid wire 2     | 12V PSU −              | Completes the 12V loop          |

**Pin 1 location:** the pin closest to the CSI camera connector, usually
marked with a square pad or a small "1" on the PCB silkscreen.

**MCP3008 orientation:** notch at top, pins 1–8 (CH0–CH7) down the left,
pins 9–16 (GND up to VDD) up the right.

**Flyback diode:** fit a 1N4007 across the solenoid terminals in reverse
polarity to suppress the voltage spike when the valve closes. Many relay
modules include one already — check the PCB for a diode near the output
screw terminals.

---

## Solenoid Valve — RC Snubber Circuit

The valve manufacturer recommends an RC snubber (resistor + capacitor in
series, wired in parallel with the solenoid) to prevent overheating on
prolonged use. The capacitor shorts the resistor on switch-on allowing
full actuation current, then forces current through the resistor once
charged (~20–50 ms), dropping it to the lower holding level.

Component values depend on your valve's coil resistance — consult the
datasheet. A typical 12V valve uses ~10–22Ω and 1000–4700µF. This is
wired entirely on the 12V side; no code changes needed.

---

## Calibrating Soil Sensors

ADC range is 0–1023. Typical values for capacitive v1.2 sensors:

| Condition          | ADC value |
| ------------------ | --------- |
| Submerged in water | 200–350   |
| Wet soil           | 350–500   |
| Moist soil         | 500–650   |
| Dry soil           | 700–900   |

Read raw values in real time:

```bash
source venv/bin/activate
python3 -c "
import spidev, time
spi = spidev.SpiDev()
spi.open(0, 0)
spi.max_speed_hz = 1_350_000
while True:
    vals = [((spi.xfer2([1,(8+ch)<<4,0])[1]&3)<<8) + spi.xfer2([1,(8+ch)<<4,0])[2]
            for ch in range(4)]
    print(vals)
    time.sleep(1)
"
```

Adjust `DRY_THRESHOLD` in `main_program.py` once you have real readings
from your soil and sensor batch.

---

## Watering Algorithm

| Condition                              | Effect           |
| -------------------------------------- | ---------------- |
| Base                                   | 30 min           |
| precip_today + precip_yesterday > 5 mm | Cancel (0 min)   |
| temp_max > 30°C                        | +15 min          |
| clouds > 80% AND wind > 20 km/h        | −10 min          |
| ≥3 of 4 sensors report dry             | +20 min          |
| Maximum cap                            | 90 min           |
| Kill-switch hard limit                 | 120 min absolute |

Sessions run at **sunrise − 30 min** and **sunset − 30 min**.

---

## Logs & Debugging

```bash
# Live log from the irrigation brain
journalctl -u garden-main.service -f

# Live log from the weather fetcher
journalctl -u garden-weather.service -f

# All garden services at once
journalctl -u garden-main.service -u garden-weather.service -u garden-meter.service -f

# Check timer schedule
systemctl list-timers --all | grep garden

# Read the weather row directly
sqlite3 /home/calinrulz/SmartGarden/garden.db "SELECT * FROM weather_data;"

# Last 7 days of water consumption
sqlite3 /home/calinrulz/SmartGarden/garden.db \
  "SELECT * FROM water_consumption ORDER BY date DESC LIMIT 7;"

# Check if a watering session is currently locked
cat /home/calinrulz/SmartGarden/watering.lock 2>/dev/null || echo "No active session"
```

---

## Common Problems & Fixes

### Permission denied errors after running sudo commands

Any `sudo ln -sf` or `sudo rm -rf` inside the venv leaves files owned by
root, which breaks pip and Python. Always fix this after running setup:

```bash
sudo chown -R calinrulz:calinrulz /home/calinrulz/SmartGarden
```

### cv2 import fails with "numpy.core.multiarray" error

pip's opencv wheel was compiled against numpy 1.x but the system has 2.x.
Remove pip's version and symlink the apt-provided one instead:

```bash
SITE="/home/calinrulz/SmartGarden/venv/lib/python3.13/site-packages"
sudo rm -rf "$SITE/cv2" "$SITE/cv2"*.dist-info "$SITE/opencv"*
sudo ln -sf /usr/lib/python3/dist-packages/cv2 "$SITE/cv2"
sudo chown -R calinrulz:calinrulz /home/calinrulz/SmartGarden/venv
```

### pip install gets stuck or OOM-crashes the Pi

The Pi Zero 2W only has 512 MB RAM. Never pip-install compiled packages
(numpy, opencv, RPi.GPIO, spidev). Always use apt for these:

```bash
sudo apt-get install -y python3-numpy python3-opencv python3-rpi.gpio python3-spidev
```

Then symlink them into the venv — see `setup.sh` for the exact commands.

### libatlas-base-dev not found

Renamed in Bookworm. Use `libopenblas-dev` instead:

```bash
sudo apt-get install -y libopenblas-dev
```

### systemd service fails with "No such file or directory"

The service file has wrong paths or username. Check:

```bash
grep -E "User|WorkingDir|ExecStart|EnvironmentFile" \
  /etc/systemd/system/garden-main.service
```

Fix and reload:

```bash
sudo sed -i 's|/home/pi/garden|/home/calinrulz/SmartGarden|g' \
  /etc/systemd/system/garden-*.service
sudo sed -i 's|User=pi|User=calinrulz|g' \
  /etc/systemd/system/garden-*.service
sudo systemctl daemon-reload
sudo systemctl restart garden-weather.service
```

### Timestamps in DB are 2–3 hours behind local time

SQLite's `datetime('now')` returns UTC. Fix the existing row:

```bash
# Replace +3 with your actual UTC offset (Romania summer = UTC+3)
sqlite3 /home/calinrulz/SmartGarden/garden.db \
  "UPDATE weather_data SET timestamp = datetime(timestamp, '+3 hours') WHERE id = 1;"
```

### Camera not detected

```bash
# Check Pi Camera
libcamera-still --list-cameras

# Check USB webcam
ls /dev/video*
```

If `libcamera-still` is missing: `sudo apt-get install -y libcamera-apps`

`meter_reader.py` exits cleanly with a log message when no camera is found —
this is expected behaviour, not an error.

### Relay clicks but valve does not open

Check the 12V circuit:

- Confirm you are wired to **NO** (Normally Open) not **NC** on the relay
- Confirm the 12V PSU is powered and the LED on it is lit
- Confirm both solenoid wires are connected (polarity usually doesn't matter
  for AC solenoids, but some DC ones are polarity-sensitive)

---

## Remote Access — Tailscale

Tailscale creates an encrypted WireGuard tunnel between your devices without
opening any firewall ports or configuring a router. The free plan covers up to
3 users and 100 devices — more than enough for this project.

### What you get

- SSH into the Pi from any network (home, mobile, abroad)
- Live log tailing from your laptop while away
- Direct `sqlite3` queries against `garden.db` over a secure tunnel
- No dynamic-DNS, no port-forwarding, no public IP needed

### Installation (handled automatically by setup.sh)

`setup.sh` now installs and enables Tailscale as part of the standard setup.
If you need to install it manually on an already-running Pi:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo systemctl enable --now tailscaled
```

### First-time authorisation

Run this once on the Pi (you need a keyboard/monitor or local SSH for this
one step only):

```bash
sudo tailscale up
```

Tailscale will print a URL like `https://login.tailscale.com/a/xxxxxxxx`.
Open it on any device, log in with Google, GitHub, or Microsoft, and click
**Authorise**. The Pi will show `Success.` and connect immediately.

### Find the Pi's Tailscale IP

```bash
tailscale ip -4
# → 100.x.x.x
```

This address never changes for this device (unless you explicitly remove it
from your tailnet). Write it down.

### SSH from anywhere

```bash
ssh calinrulz@100.x.x.x
```

No VPN client needed on the Pi side — just install the
[Tailscale app](https://tailscale.com/download) on your laptop or phone,
log in with the same account, and SSH works instantly over any network.

### Useful remote commands via Tailscale SSH

```bash
# Live irrigation log
journalctl -u garden-main.service -f

# Live weather fetcher log
journalctl -u garden-weather.service -f

# All garden services at once
journalctl -u garden-main.service -u garden-weather.service -u garden-meter.service -f

# Check timer schedule
systemctl list-timers --all | grep garden

# Check Tailscale connection status
tailscale status

# Query the DB from your laptop (copy garden.db first, or query in-place)
ssh calinrulz@100.x.x.x "sqlite3 /home/calinrulz/SmartGarden/garden.db 'SELECT * FROM weather_data;'"

# Last 7 days water consumption — one-liner from your laptop
ssh calinrulz@100.x.x.x \
  "sqlite3 /home/calinrulz/SmartGarden/garden.db \
   'SELECT * FROM water_consumption ORDER BY date DESC LIMIT 7;'"

# Start manual watering remotely
ssh calinrulz@100.x.x.x \
  "cd /home/calinrulz/SmartGarden && source venv/bin/activate && python3 water_now.py start 15"

# Stop watering remotely
ssh calinrulz@100.x.x.x \
  "cd /home/calinrulz/SmartGarden && source venv/bin/activate && python3 water_now.py stop"

# Copy today's meter image back to your laptop
scp calinrulz@100.x.x.x:/home/calinrulz/SmartGarden/meter_images/meter_$(date +%Y%m%d)*.jpg .
```

### Tailscale free plan limits

| Limit         | Free tier | This project needs    |
| ------------- | --------- | --------------------- |
| Devices       | 100       | 1 (Pi) + your devices |
| Users         | 3         | 1                     |
| Subnet routes | Yes       | Not required          |
| Exit nodes    | Yes       | Not required          |
| MagicDNS      | Yes       | Optional (see below)  |
| Cost          | **Free**  | ✓                     |

### MagicDNS (optional — human-readable hostname)

In the [Tailscale admin console](https://login.tailscale.com/admin/dns),
enable **MagicDNS**. After that you can SSH using the hostname instead of
the IP:

```bash
ssh calinrulz@smart-garden
```

The hostname is whatever you set in Raspberry Pi Imager (e.g. `smart-garden`).

### Troubleshooting Tailscale

**`tailscale up` hangs or shows "waiting for internet"**

The Pi may not have network yet. Check Wi-Fi:

```bash
ping -c 3 8.8.8.8
```

If no network, fix Wi-Fi first (`/etc/wpa_supplicant/wpa_supplicant.conf`).

**`tailscale status` shows the Pi as offline from another device**

The Pi may have lost Wi-Fi. If you're on the same local network, SSH via
the `.local` name first:

```bash
ssh calinrulz@smart-garden.local
sudo tailscale up   # re-authenticate if needed
```

**Re-authenticate after key expiry**

By default Tailscale keys expire after 90 days (configurable in admin console).
To disable expiry for the Pi (recommended for headless servers):

1. Go to [Tailscale admin console](https://login.tailscale.com/admin/machines)
2. Find the Pi → **…** menu → **Disable key expiry**

Or do it from the Pi itself:

```bash
sudo tailscale up --accept-routes
```

**Remove the Pi from your tailnet**

```bash
sudo tailscale logout
```

---

## Shutdown

```bash
sudo shutdown -h now
```
