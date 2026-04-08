#!/usr/bin/env python3
"""
main_program.py – Garden Irrigation Brain
==========================================
Responsibilities:
  • Reads soil sensors (4x capacitive via MCP3008 ADC over SPI)
  • Reads weather data from garden.db (with staleness fallback)
  • Schedules watering at sunrise-30 min and sunset-30 min
  • Controls a 12V solenoid valve via relay on GPIO pin
  • Lockfile prevents double-watering after power outage / reboot
  • threading.Timer kill-switch forces valve OFF after 120 minutes
  • Systemd watchdog integration — process hang triggers auto-restart
  • Email notification on kill-switch trigger and fallback events

Fallback behaviour:
  • Internet down / stale weather (>24 h old) → safe default durations
  • Power outage mid-session → lockfile prevents re-watering within 6 h
  • Code crash / GPIO reset on reboot → active-LOW relay closes valve
  • Process hang → systemd watchdog kills and restarts after 300 s
  • Valve stuck open → threading.Timer hard-cuts at 120 min regardless
"""

import os
import sys
import time
import sqlite3
import smtplib
import logging
import threading
import requests
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from dotenv import load_dotenv

try:
    import RPi.GPIO as GPIO
    import spidev
except ImportError:
    pass

try:
    import sdnotify

    _sdnotify = sdnotify.SystemdNotifier()
except ImportError:
    _sdnotify = None

from capabilities import caps

ON_PI = caps.gpio

# ------------------------------------------------------------------ #
# Config                                                               #
# ------------------------------------------------------------------ #
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "garden.db")
LOG_FILE = os.path.join(BASE_DIR, "logs", "main_program.log")
LOCKFILE = os.path.join(BASE_DIR, "watering.lock")

os.makedirs(os.path.join(BASE_DIR, "logs"), exist_ok=True)
load_dotenv(os.path.join(BASE_DIR, ".env"))

API_KEY = os.getenv("OPENWEATHER_API_KEY", "")
LAT = float(os.getenv("LAT", "44.4268"))
LON = float(os.getenv("LON", "26.1025"))
NOTIFY_TO = os.getenv("NOTIFICATION_EMAIL", "")
NOTIFY_FROM = os.getenv("NOTIFICATION_FROM", "")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "")

RELAY_PIN = 17
RELAY_ON = GPIO.LOW if ON_PI else 0
RELAY_OFF = GPIO.HIGH if ON_PI else 1

SENSOR_CHANNELS = [0, 1, 2, 3]
DRY_THRESHOLD = 700
NUM_SENSORS = len(SENSOR_CHANNELS)
DRY_SENSORS_NEEDED = 3

BASE_DURATION_MIN = 30
MAX_DURATION_MIN = 90
KILL_SWITCH_MIN = 120
WATCHDOG_PING_SECS = 60  # pet systemd watchdog every 60 s (limit is 300 s)
LOCKFILE_TTL_HOURS = 6  # ignore lockfile older than this

# Safe weather defaults used when data is missing or stale
SAFE_WEATHER_DEFAULTS = {
    "temp_max": 25.0,
    "humidity": 50.0,
    "wind_speed": 0.0,
    "clouds": 0.0,
    "precip_today": 0.0,
    "precip_yesterday": 0.0,
    "precip_forecast": 0.0,
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

_kill_timer: threading.Timer | None = None
_watchdog_timer: threading.Timer | None = None


# ------------------------------------------------------------------ #
# Systemd watchdog                                                     #
# ------------------------------------------------------------------ #


def _pet_watchdog():
    """Notify systemd we are alive, then re-arm for the next interval."""
    global _watchdog_timer
    if _sdnotify:
        _sdnotify.notify("WATCHDOG=1")
        log.debug("Watchdog petted.")
    _watchdog_timer = threading.Timer(WATCHDOG_PING_SECS, _pet_watchdog)
    _watchdog_timer.daemon = True
    _watchdog_timer.start()


def start_watchdog():
    if _sdnotify:
        _sdnotify.notify("READY=1")
        log.info("Systemd watchdog active (ping every %d s).", WATCHDOG_PING_SECS)
        _pet_watchdog()
    else:
        log.info(
            "sdnotify not installed — watchdog disabled. "
            "Install with: pip install sdnotify"
        )


def stop_watchdog():
    global _watchdog_timer
    if _watchdog_timer and _watchdog_timer.is_alive():
        _watchdog_timer.cancel()


# ------------------------------------------------------------------ #
# GPIO / SPI                                                           #
# ------------------------------------------------------------------ #


def setup_gpio():
    if not ON_PI:
        log.warning("Not on a Pi – GPIO calls are skipped.")
        return
    GPIO.setmode(GPIO.BCM)
    GPIO.setwarnings(False)
    GPIO.setup(RELAY_PIN, GPIO.OUT, initial=RELAY_OFF)
    log.info("GPIO configured. Relay pin BCM %d — valve is OFF.", RELAY_PIN)


def read_adc(channel: int, spi) -> int:
    if channel < 0 or channel > 7:
        raise ValueError("MCP3008 channel must be 0-7.")
    adc = spi.xfer2([1, (8 + channel) << 4, 0])
    return ((adc[1] & 3) << 8) + adc[2]


def read_soil_sensors() -> list[int] | None:
    if not caps.sensors:
        return None
    spi = spidev.SpiDev()
    spi.open(0, 0)
    spi.max_speed_hz = 1_350_000
    readings = []
    for ch in SENSOR_CHANNELS:
        val = read_adc(ch, spi)
        readings.append(val)
        log.debug("Sensor CH%d: %d", ch, val)
    spi.close()
    log.info("Soil sensor readings: %s", readings)
    return readings


def count_dry_sensors(readings: list[int] | None) -> int:
    if readings is None:
        return 0
    return sum(1 for v in readings if v > DRY_THRESHOLD)


# ------------------------------------------------------------------ #
# Valve control                                                        #
# ------------------------------------------------------------------ #


def valve_on():
    log.info(">>> VALVE ON")
    if ON_PI:
        GPIO.output(RELAY_PIN, RELAY_ON)


def valve_off():
    log.info("<<< VALVE OFF")
    if ON_PI:
        GPIO.output(RELAY_PIN, RELAY_OFF)


# ------------------------------------------------------------------ #
# Kill switch                                                          #
# ------------------------------------------------------------------ #


def _kill_switch_handler():
    log.critical(
        "KILL SWITCH TRIGGERED — valve ON for %d+ min. Forcing OFF.", KILL_SWITCH_MIN
    )
    valve_off()
    _remove_lockfile()
    send_kill_notification()


def arm_kill_switch():
    global _kill_timer
    disarm_kill_switch()
    _kill_timer = threading.Timer(KILL_SWITCH_MIN * 60, _kill_switch_handler)
    _kill_timer.daemon = True
    _kill_timer.start()
    log.info("Kill switch armed: %d min hard limit.", KILL_SWITCH_MIN)


def disarm_kill_switch():
    global _kill_timer
    if _kill_timer and _kill_timer.is_alive():
        _kill_timer.cancel()
        log.info("Kill switch disarmed.")
    _kill_timer = None


# ------------------------------------------------------------------ #
# Email notifications                                                  #
# ------------------------------------------------------------------ #


def _send_email(subject: str, body: str):
    if not all([NOTIFY_FROM, NOTIFY_TO, GMAIL_APP_PASSWORD]):
        log.warning("Email credentials not set — skipping notification: %s", subject)
        return
    try:
        msg = MIMEText(body)
        msg["Subject"] = subject
        msg["From"] = NOTIFY_FROM
        msg["To"] = NOTIFY_TO
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(NOTIFY_FROM, GMAIL_APP_PASSWORD)
            server.send_message(msg)
        log.info("Email sent: %s", subject)
    except Exception as exc:
        log.warning("Failed to send email '%s': %s", subject, exc)


def send_kill_notification():
    _send_email(
        "CRITICAL: WATER SHUTOFF TRIGGERED",
        f"The garden irrigation kill switch triggered at {datetime.now().isoformat()}.\n\n"
        f"The solenoid valve had been ON for more than {KILL_SWITCH_MIN} minutes "
        f"and was forcibly shut off.\n\nPlease inspect the system immediately.",
    )


def send_fallback_notification(reason: str, detail: str):
    _send_email(
        f"Garden warning: {reason}",
        f"{detail}\n\nThe system used safe default values (base {BASE_DURATION_MIN} min watering).",
    )


# ------------------------------------------------------------------ #
# Lockfile — prevents double-watering after reboot / power outage     #
# ------------------------------------------------------------------ #


def _write_lockfile(label: str):
    with open(LOCKFILE, "w") as f:
        f.write(f"{datetime.now().isoformat()}|{label}")
    log.info("Lockfile written: %s", label)


def _remove_lockfile():
    try:
        os.remove(LOCKFILE)
        log.info("Lockfile removed.")
    except FileNotFoundError:
        pass


def session_ran_recently() -> bool:
    """
    Returns True and logs a skip message if a session ran within
    LOCKFILE_TTL_HOURS. Cleans up stale lockfiles from old crashes.
    """
    if not os.path.exists(LOCKFILE):
        return False
    try:
        mtime = datetime.fromtimestamp(os.path.getmtime(LOCKFILE))
        age_h = (datetime.now() - mtime).total_seconds() / 3600
        if age_h < LOCKFILE_TTL_HOURS:
            content = open(LOCKFILE).read().strip()
            log.info("Recent session %.1f h ago (%s) — skipping.", age_h, content)
            return True
        else:
            log.warning("Stale lockfile (%.1f h old) — removing and proceeding.", age_h)
            _remove_lockfile()
            return False
    except Exception as exc:
        log.warning("Could not read lockfile: %s — proceeding.", exc)
        return False


# ------------------------------------------------------------------ #
# Weather data with staleness fallback                                 #
# ------------------------------------------------------------------ #


def get_weather_from_db() -> dict:
    """
    Returns the latest weather row. Falls back to SAFE_WEATHER_DEFAULTS
    if no data exists or data is older than 24 hours (internet outage).
    """
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT * FROM weather_data WHERE id = 1")
        row = cur.fetchone()
        conn.close()
    except Exception as exc:
        log.error("DB read failed: %s — using safe defaults.", exc)
        send_fallback_notification(
            "database read error", f"Could not read weather data from database: {exc}"
        )
        return SAFE_WEATHER_DEFAULTS.copy()

    if not row:
        log.warning("No weather data in DB — using safe defaults.")
        send_fallback_notification(
            "no weather data",
            "No weather data found. Check that weather_fetcher.py is running.",
        )
        return SAFE_WEATHER_DEFAULTS.copy()

    # Staleness check
    try:
        ts = datetime.fromisoformat(row["timestamp"])
        age_hours = (
            datetime.now().astimezone() - ts.astimezone()
        ).total_seconds() / 3600
    except Exception:
        age_hours = 0

    if age_hours > 24:
        log.warning(
            "Weather data is %.1f h old — internet outage? Using safe defaults.",
            age_hours,
        )
        send_fallback_notification(
            "stale weather data",
            f"Weather data is {age_hours:.0f} h old (last: {row['timestamp']}).\n"
            f"Internet may be down.",
        )
        return SAFE_WEATHER_DEFAULTS.copy()

    log.info("Weather data age: %.1f h — OK.", age_hours)
    return dict(row)


# ------------------------------------------------------------------ #
# Sunrise / Sunset with fallback                                       #
# ------------------------------------------------------------------ #


def get_sun_times() -> tuple[datetime, datetime]:
    url = "https://api.openweathermap.org/data/2.5/weather"
    params = {"lat": LAT, "lon": LON, "appid": API_KEY}
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    sys_ = data.get("sys", {})
    sunrise = datetime.fromtimestamp(sys_["sunrise"], tz=timezone.utc)
    sunset = datetime.fromtimestamp(sys_["sunset"], tz=timezone.utc)
    log.info("Sunrise UTC: %s | Sunset UTC: %s", sunrise, sunset)
    return sunrise, sunset


def get_sun_times_with_fallback() -> tuple[datetime, datetime]:
    """
    On API failure, falls back to fixed times: 06:00 and 20:00 local
    (UTC+3 for Europe/Bucharest summer). Adjust UTC offsets if needed.
    """
    try:
        return get_sun_times()
    except Exception as exc:
        log.warning("Sun times fetch failed: %s — using fixed fallback.", exc)
        send_fallback_notification(
            "sun times unavailable",
            f"Could not fetch sunrise/sunset: {exc}\n"
            f"Using fixed fallback: watering at 05:30 and 19:30 UTC.",
        )
        now = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        sunrise = now.replace(hour=3, minute=0)  # 06:00 local (UTC+3 EEST)
        sunset = now.replace(hour=17, minute=0)  # 20:00 local (UTC+3 EEST)
        return sunrise, sunset


# ------------------------------------------------------------------ #
# Watering algorithm                                                   #
# ------------------------------------------------------------------ #


def calculate_duration(weather: dict, dry_sensor_count: int) -> int:
    duration = BASE_DURATION_MIN
    notes = [f"Base: {duration} min"]

    total_rain = (weather.get("precip_today", 0) or 0) + (
        weather.get("precip_yesterday", 0) or 0
    )
    if total_rain > 5.0:
        log.info("Rain factor: %.1f mm — skipping.", total_rain)
        return 0

    temp_max = weather.get("temp_max", 0) or 0
    if temp_max > 30.0:
        duration += 15
        notes.append(f"+15 min (temp {temp_max}°C)")

    clouds = weather.get("clouds", 0) or 0
    wind_speed = weather.get("wind_speed", 0) or 0
    if clouds > 80 and wind_speed > 20:
        duration -= 10
        notes.append(f"-10 min (clouds {clouds}%, wind {wind_speed:.1f} km/h)")

    if not caps.sensors:
        log.info("No sensors — skipping soil override.")
    elif dry_sensor_count >= DRY_SENSORS_NEEDED:
        duration += 20
        notes.append(f"+20 min ({dry_sensor_count}/{NUM_SENSORS} sensors dry)")

    duration = max(0, min(duration, MAX_DURATION_MIN))
    log.info("Duration: %s → %d min", " | ".join(notes), duration)
    return duration


# ------------------------------------------------------------------ #
# Watering session                                                     #
# ------------------------------------------------------------------ #


def run_watering_session(label: str):
    log.info("=== Watering session: %s ===", label)

    if session_ran_recently():
        return

    sensor_readings = read_soil_sensors()
    dry_sensor_count = count_dry_sensors(sensor_readings)
    if sensor_readings is None:
        log.info("No sensors — duration from weather only.")
    else:
        log.info("Dry sensors: %d/%d", dry_sensor_count, NUM_SENSORS)

    weather = get_weather_from_db()
    duration = calculate_duration(weather, dry_sensor_count)

    if duration == 0:
        log.info("Duration 0 — skipping session '%s'.", label)
        return

    # Write lockfile and arm kill switch BEFORE opening the valve
    _write_lockfile(label)
    arm_kill_switch()
    valve_on()
    log.info("Watering for %d minutes …", duration)

    # Sleep in small chunks so the watchdog timer keeps getting petted
    end_time = time.monotonic() + duration * 60
    while time.monotonic() < end_time:
        time.sleep(min(30, end_time - time.monotonic()))

    valve_off()
    disarm_kill_switch()
    _remove_lockfile()
    log.info("=== Session '%s' complete ===", label)


# ------------------------------------------------------------------ #
# Scheduler                                                            #
# ------------------------------------------------------------------ #


def wait_until(target: datetime):
    """Block until target time, sleeping in 60 s chunks for the watchdog."""
    while True:
        diff = (target - datetime.now(timezone.utc)).total_seconds()
        if diff <= 0:
            return
        log.info("Waiting %.0f s until %s …", diff, target.isoformat())
        time.sleep(min(60, diff))


def run_daily_schedule():
    log.info("Fetching today's sun times …")
    sunrise_utc, sunset_utc = get_sun_times_with_fallback()

    morning_target = sunrise_utc - timedelta(minutes=30)
    evening_target = sunset_utc - timedelta(minutes=30)
    now_utc = datetime.now(timezone.utc)

    if morning_target > now_utc:
        wait_until(morning_target)
        run_watering_session("Morning (sunrise-30)")
    else:
        log.info("Morning session already passed (%s).", morning_target)

    if evening_target > now_utc:
        wait_until(evening_target)
        run_watering_session("Evening (sunset-30)")
    else:
        log.info("Evening session already passed (%s).", evening_target)

    log.info("Daily schedule complete.")


# ------------------------------------------------------------------ #
# Entry point                                                          #
# ------------------------------------------------------------------ #


def main():
    log.info("Garden Irrigation Brain starting …")
    setup_gpio()
    start_watchdog()
    try:
        run_daily_schedule()
    except KeyboardInterrupt:
        log.info("Interrupted by user.")
    except Exception as exc:
        log.exception("Unhandled exception in main: %s", exc)
    finally:
        valve_off()
        disarm_kill_switch()
        stop_watchdog()
        if ON_PI:
            GPIO.cleanup()
        log.info("Cleanup done. Exiting.")


if __name__ == "__main__":
    main()
