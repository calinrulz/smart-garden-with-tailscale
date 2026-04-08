#!/usr/bin/env python3
"""
init_db.py – Initialize the SQLite database for the Garden Irrigation System.
Run once: python3 init_db.py
"""

import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "garden.db")


def init_db():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # ------------------------------------------------------------------ #
    # Table 1: weather_data                                                #
    # Only one row ever exists (UPSERT on id=1), always the freshest data. #
    # ------------------------------------------------------------------ #
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS weather_data (
            id                INTEGER PRIMARY KEY DEFAULT 1,
            timestamp         TEXT    NOT NULL,          -- ISO-8601 UTC
            temp_max          REAL,                      -- °C, today's forecast max
            humidity          REAL,                      -- %, current
            wind_speed        REAL,                      -- km/h
            clouds            REAL,                      -- % cloud cover
            precip_yesterday  REAL    DEFAULT 0.0,       -- mm
            precip_today      REAL    DEFAULT 0.0,       -- mm accumulated so far
            precip_forecast   REAL    DEFAULT 0.0        -- mm forecast for rest of day
        )
    """
    )

    # Seed the single row so future UPSERTs can use ON CONFLICT
    # Change the line 40 to stick with UTC timestamps, and use SQLite's datetime function to set it to now. This way we avoid timezone issues and ensure the timestamp is in a consistent format.
    # VALUES (1, datetime('now'))
    cursor.execute(
        """
        INSERT OR IGNORE INTO weather_data (id, timestamp)
        VALUES (1, datetime('now', 'localtime'))
    """
    )

    # ------------------------------------------------------------------ #
    # Table 2: water_consumption                                           #
    # One row per calendar day (UNIQUE on date).                           #
    # ------------------------------------------------------------------ #
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS water_consumption (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            date          TEXT    NOT NULL UNIQUE,   -- YYYY-MM-DD (local time)
            meter_reading REAL,                      -- raw OCR value from meter dial
            daily_total   REAL                       -- meter_reading - previous day's reading (m³ or L)
        )
    """
    )

    conn.commit()
    conn.close()
    print(f"[init_db] Database initialised at: {DB_PATH}")


if __name__ == "__main__":
    init_db()
