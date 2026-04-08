#!/usr/bin/env python3
"""
weather_fetcher.py – Fetches weather data from OpenWeatherMap and stores it in
garden.db.  Designed to be run every hour by systemd (OnCalendar=*:00:00).
On network failure it retries every 5 minutes indefinitely so systemd does
not need to restart it.

Environment variables (loaded from .env):
    OPENWEATHER_API_KEY  – OWM API key
    LAT, LON             – Location coordinates
"""

import os
import sys
import time
import sqlite3
import logging
import requests
from datetime import datetime, timezone
from dotenv import load_dotenv

# ------------------------------------------------------------------ #
# Config                                                               #
# ------------------------------------------------------------------ #
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(BASE_DIR, ".env")
DB_PATH = os.path.join(BASE_DIR, "garden.db")
OWM_BASE = "https://api.openweathermap.org/data/2.5"
RETRY_SECS = 300  # 5 minutes between retries on failure
LOG_FILE = os.path.join(BASE_DIR, "logs", "weather_fetcher.log")

os.makedirs(os.path.join(BASE_DIR, "logs"), exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)

load_dotenv(ENV_PATH)
API_KEY = os.getenv("OPENWEATHER_API_KEY", "")
LAT = float(os.getenv("LAT", "44.4268"))
LON = float(os.getenv("LON", "26.1025"))


# ------------------------------------------------------------------ #
# API helpers                                                          #
# ------------------------------------------------------------------ #


def fetch_current() -> dict:
    """Fetch current conditions: humidity, wind, clouds, rain in last hour."""
    url = f"{OWM_BASE}/weather"
    params = {"lat": LAT, "lon": LON, "appid": API_KEY, "units": "metric"}
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    return resp.json()


def fetch_forecast() -> dict:
    """Fetch 3-hourly forecast for the next 24 h (today's max temp + precip)."""
    url = f"{OWM_BASE}/forecast"
    params = {"lat": LAT, "lon": LON, "appid": API_KEY, "units": "metric", "cnt": 8}
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    return resp.json()


def parse_weather(current: dict, forecast: dict) -> dict:
    """Extract and normalise the fields we care about."""
    # --- Current ---
    humidity = current.get("main", {}).get("humidity", 0.0)
    wind_kph = current.get("wind", {}).get("speed", 0.0) * 3.6  # m/s → km/h
    clouds = current.get("clouds", {}).get("all", 0.0)
    precip_1h = current.get("rain", {}).get("1h", 0.0)  # mm last hour

    # --- Forecast next 24 h ---
    temps_max = []
    precip_fcst = 0.0
    for entry in forecast.get("list", []):
        temps_max.append(entry.get("main", {}).get("temp_max", 0.0))
        precip_fcst += entry.get("rain", {}).get("3h", 0.0)

    temp_max = max(temps_max) if temps_max else 0.0

    return {
        # "timestamp":       datetime.now(timezone.utc).isoformat(),
        "timestamp": datetime.now().astimezone().isoformat(),
        "temp_max": round(temp_max, 2),
        "humidity": round(humidity, 2),
        "wind_speed": round(wind_kph, 2),
        "clouds": round(clouds, 2),
        "precip_today": round(
            precip_1h, 2
        ),  # updated each run; accumulates conceptually
        "precip_forecast": round(precip_fcst, 2),
    }


# ------------------------------------------------------------------ #
# Database                                                             #
# ------------------------------------------------------------------ #


def upsert_weather(data: dict):
    """Overwrite the single weather_data row (id = 1)."""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # Carry over yesterday's precip from what's stored, then update today's
    cur.execute("SELECT precip_today, timestamp FROM weather_data WHERE id = 1")
    row = cur.fetchone()
    precip_yesterday = 0.0
    if row:
        stored_ts = datetime.fromisoformat(row[1]).date()
        today_date = datetime.now(timezone.utc).date()
        if stored_ts < today_date:
            # A new day has started – promote today → yesterday
            precip_yesterday = row[0]

    cur.execute(
        """
        UPDATE weather_data SET
            timestamp        = :timestamp,
            temp_max         = :temp_max,
            humidity         = :humidity,
            wind_speed       = :wind_speed,
            clouds           = :clouds,
            precip_yesterday = :precip_yesterday,
            precip_today     = :precip_today,
            precip_forecast  = :precip_forecast
        WHERE id = 1
    """,
        {**data, "precip_yesterday": precip_yesterday},
    )

    conn.commit()
    conn.close()
    log.info("Weather data saved: %s", data)


# ------------------------------------------------------------------ #
# Main loop                                                            #
# ------------------------------------------------------------------ #


def run_once():
    if not API_KEY:
        log.error("OPENWEATHER_API_KEY is not set in .env")
        sys.exit(1)

    while True:
        try:
            log.info("Fetching weather data …")
            current = fetch_current()
            forecast = fetch_forecast()
            data = parse_weather(current, forecast)
            upsert_weather(data)
            log.info("Done. Next run handled by systemd timer.")
            break  # Success – exit so systemd timer handles next run

        except (requests.ConnectionError, requests.Timeout) as exc:
            log.warning("Network error: %s. Retrying in %d s …", exc, RETRY_SECS)
            time.sleep(RETRY_SECS)

        except requests.HTTPError as exc:
            log.error("HTTP error from OWM API: %s", exc)
            time.sleep(RETRY_SECS)

        except Exception as exc:
            log.exception("Unexpected error: %s", exc)
            time.sleep(RETRY_SECS)


if __name__ == "__main__":
    run_once()
