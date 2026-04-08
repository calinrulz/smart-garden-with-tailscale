#!/usr/bin/env python3
"""
meter_reader.py – Captures a photo of the water meter, runs OCR via
pytesseract to extract the current reading, then stores the value and the
daily delta in garden.db.

Expects to be called once per day (e.g. at midnight) by its systemd timer.

Camera priority:
  1. libcamera / Pi Camera Module 3  (libcamera-still CLI)
  2. OpenCV USB webcam fallback
"""

import os
import re
import sys
import sqlite3
import logging
import subprocess
from datetime import datetime, date

import cv2
import pytesseract
from dotenv import load_dotenv
from capabilities import caps

# ------------------------------------------------------------------ #
# Config                                                               #
# ------------------------------------------------------------------ #
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "garden.db")
IMAGE_DIR = os.path.join(BASE_DIR, "meter_images")
LOG_FILE = os.path.join(BASE_DIR, "logs", "meter_reader.log")

os.makedirs(IMAGE_DIR, exist_ok=True)
os.makedirs(os.path.join(BASE_DIR, "logs"), exist_ok=True)
load_dotenv(os.path.join(BASE_DIR, ".env"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger(__name__)


# ------------------------------------------------------------------ #
# Camera capture                                                       #
# ------------------------------------------------------------------ #


def capture_image(save_path: str) -> str:
    """
    Capture a single frame. Returns path to the saved image.
    Tries libcamera-still first, falls back to OpenCV.
    """
    # --- Attempt 1: libcamera (Pi Camera Module 3) ---
    cmd = [
        "libcamera-still",
        "--output",
        save_path,
        "--timeout",
        "2000",  # 2 s autofocus + capture
        "--width",
        "1920",
        "--height",
        "1080",
        "--nopreview",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode == 0 and os.path.exists(save_path):
        log.info("Image captured via libcamera-still: %s", save_path)
        return save_path

    log.warning(
        "libcamera-still failed (%s). Falling back to OpenCV.", result.stderr.strip()
    )

    # --- Attempt 2: USB webcam via OpenCV ---
    cap = cv2.VideoCapture(0)
    if not cap.isOpened():
        raise RuntimeError(
            "No camera available (libcamera failed and /dev/video0 not found)."
        )
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1920)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 1080)
    ret, frame = cap.read()
    cap.release()
    if not ret:
        raise RuntimeError("OpenCV: failed to read a frame from the webcam.")
    cv2.imwrite(save_path, frame)
    log.info("Image captured via OpenCV webcam: %s", save_path)
    return save_path


# ------------------------------------------------------------------ #
# Image preprocessing                                                  #
# ------------------------------------------------------------------ #


def preprocess_for_ocr(image_path: str) -> str:
    """
    Sharpen, convert to greyscale, threshold.
    Returns path to the preprocessed image.
    """
    img = cv2.imread(image_path)
    if img is None:
        raise ValueError(f"Could not load image: {image_path}")

    # Resize for better OCR (upscale if small)
    h, w = img.shape[:2]
    if w < 1000:
        img = cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)

    # Greyscale → CLAHE (contrast limited adaptive histogram equalisation)
    grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    grey = clahe.apply(grey)

    # Gaussian blur to reduce noise, then Otsu threshold
    blur = cv2.GaussianBlur(grey, (5, 5), 0)
    _, proc = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    proc_path = image_path.replace(".jpg", "_proc.jpg")
    cv2.imwrite(proc_path, proc)
    return proc_path


# ------------------------------------------------------------------ #
# OCR                                                                  #
# ------------------------------------------------------------------ #


def extract_reading(image_path: str) -> float:
    """
    Run Tesseract and return the largest plausible number found in the image.
    Water meters typically read 0–99999.999 m³.
    """
    config = "--oem 3 --psm 7 -c tessedit_char_whitelist=0123456789."
    raw = pytesseract.image_to_string(image_path, config=config).strip()
    log.info("Raw OCR output: '%s'", raw)

    # Extract all numeric tokens (integers or decimals)
    tokens = re.findall(r"\d+\.?\d*", raw)
    if not tokens:
        raise ValueError(f"OCR found no numeric tokens in: {image_path}")

    # Pick the token that looks most like a meter reading (largest plausible value)
    candidates = [float(t) for t in tokens if 0 < float(t) < 1_000_000]
    if not candidates:
        raise ValueError(f"No plausible meter reading in OCR output: {tokens}")

    reading = max(candidates)
    log.info("Extracted meter reading: %.3f", reading)
    return reading


# ------------------------------------------------------------------ #
# Database                                                             #
# ------------------------------------------------------------------ #


def get_previous_reading(conn: sqlite3.Connection) -> float | None:
    cur = conn.cursor()
    cur.execute(
        """
        SELECT meter_reading FROM water_consumption
        WHERE date < date('now','localtime')
        ORDER BY date DESC LIMIT 1
    """
    )
    row = cur.fetchone()
    return row[0] if row else None


def save_reading(conn: sqlite3.Connection, reading: float, daily_total: float):
    today = date.today().isoformat()
    conn.execute(
        """
        INSERT INTO water_consumption (date, meter_reading, daily_total)
        VALUES (?, ?, ?)
        ON CONFLICT(date) DO UPDATE SET
            meter_reading = excluded.meter_reading,
            daily_total   = excluded.daily_total
    """,
        (today, reading, daily_total),
    )
    conn.commit()
    log.info("Saved reading %.3f | delta %.3f for %s", reading, daily_total, today)


# ------------------------------------------------------------------ #
# Entry point                                                          #
# ------------------------------------------------------------------ #


def run():
    if not caps.camera:
        log.info(
            "Camera not available – meter_reader.py skipping run. "
            "Water consumption will not be logged until a camera is connected."
        )
        sys.exit(0)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    image_path = os.path.join(IMAGE_DIR, f"meter_{timestamp}.jpg")

    log.info("=== meter_reader starting ===")

    # 1. Capture
    capture_image(image_path)

    # 2. Preprocess
    proc_path = preprocess_for_ocr(image_path)

    # 3. OCR
    reading = extract_reading(proc_path)

    # 4. Store
    conn = sqlite3.connect(DB_PATH)
    previous = get_previous_reading(conn)
    if previous is None:
        log.warning("No previous reading found. Storing reading with delta=0.")
        daily_total = 0.0
    else:
        daily_total = round(reading - previous, 3)
        if daily_total < 0:
            log.warning(
                "Negative delta (%.3f). Meter may have rolled over or OCR error.",
                daily_total,
            )
            daily_total = 0.0

    save_reading(conn, reading, daily_total)
    conn.close()
    log.info("=== meter_reader done ===")


if __name__ == "__main__":
    run()
