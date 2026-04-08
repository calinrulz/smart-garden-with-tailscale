#!/usr/bin/env python3
"""
water_now.py – Manual watering control.

Usage:
  python3 water_now.py start [minutes]   # start watering (default 10 min)
  python3 water_now.py stop              # stop immediately
  python3 water_now.py status            # show current state
"""

import os
import sys
import time
import signal
import logging
from datetime import datetime

BASE_DIR  = os.path.dirname(os.path.abspath(__file__))
LOCKFILE  = os.path.join(BASE_DIR, "watering.lock")
MANUALFILE = os.path.join(BASE_DIR, "manual_watering.lock")
LOG_FILE  = os.path.join(BASE_DIR, "logs", "manual_watering.log")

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

DEFAULT_DURATION_MIN = 10
MAX_DURATION_MIN     = 90
RELAY_PIN            = 17  # BCM — must match main_program.py

try:
    import RPi.GPIO as GPIO
    ON_PI = True
except ImportError:
    ON_PI = False


# ------------------------------------------------------------------ #
# GPIO                                                                 #
# ------------------------------------------------------------------ #

def setup_gpio():
    if not ON_PI:
        log.warning("RPi.GPIO not available — GPIO calls will be skipped.")
        return
    GPIO.setmode(GPIO.BCM)
    GPIO.setwarnings(False)
    GPIO.setup(RELAY_PIN, GPIO.OUT, initial=GPIO.HIGH)  # HIGH = OFF (active-LOW)


def cleanup_gpio():
    if ON_PI:
        GPIO.output(RELAY_PIN, GPIO.HIGH)  # ensure OFF
        GPIO.cleanup()


def valve_on():
    log.info(">>> VALVE ON")
    if ON_PI:
        GPIO.output(RELAY_PIN, GPIO.LOW)


def valve_off():
    log.info("<<< VALVE OFF")
    if ON_PI:
        GPIO.output(RELAY_PIN, GPIO.HIGH)


# ------------------------------------------------------------------ #
# Lock helpers                                                         #
# ------------------------------------------------------------------ #

def is_auto_running() -> bool:
    """Returns True if main_program.py has a session in progress."""
    if not os.path.exists(LOCKFILE):
        return False
    try:
        age_h = (datetime.now() -
                 datetime.fromtimestamp(os.path.getmtime(LOCKFILE))
                 ).total_seconds() / 3600
        return age_h < 6
    except Exception:
        return False


def is_manual_running() -> bool:
    if not os.path.exists(MANUALFILE):
        return False
    try:
        age_h = (datetime.now() -
                 datetime.fromtimestamp(os.path.getmtime(MANUALFILE))
                 ).total_seconds() / 3600
        return age_h < 4
    except Exception:
        return False


def write_manual_lock(duration_min: int):
    with open(MANUALFILE, "w") as f:
        f.write(f"{datetime.now().isoformat()}|manual|{duration_min}min")


def remove_manual_lock():
    try:
        os.remove(MANUALFILE)
    except FileNotFoundError:
        pass


# ------------------------------------------------------------------ #
# Commands                                                             #
# ------------------------------------------------------------------ #

def cmd_status():
    print()
    if is_auto_running():
        mtime = datetime.fromtimestamp(os.path.getmtime(LOCKFILE))
        elapsed = (datetime.now() - mtime).total_seconds() / 60
        content = open(LOCKFILE).read().strip()
        print(f"  AUTO session running ({elapsed:.0f} min ago): {content}")
    elif is_manual_running():
        mtime = datetime.fromtimestamp(os.path.getmtime(MANUALFILE))
        elapsed = (datetime.now() - mtime).total_seconds() / 60
        content = open(MANUALFILE).read().strip()
        print(f"  MANUAL session running ({elapsed:.0f} min ago): {content}")
    else:
        print("  No active watering session.")

    if ON_PI:
        GPIO.setmode(GPIO.BCM)
        GPIO.setwarnings(False)
        GPIO.setup(RELAY_PIN, GPIO.IN)
        pin_state = GPIO.input(RELAY_PIN)
        GPIO.cleanup()
        valve_state = "ON (LOW)" if pin_state == GPIO.LOW else "OFF (HIGH)"
        print(f"  Relay pin BCM {RELAY_PIN}: {valve_state}")
    print()


def cmd_stop():
    print()
    if not is_manual_running() and not is_auto_running():
        print("  Nothing is running.")
        # Still force GPIO off as a safety measure
        setup_gpio()
        valve_off()
        cleanup_gpio()
        return

    log.info("Manual STOP requested.")
    setup_gpio()
    valve_off()
    cleanup_gpio()
    remove_manual_lock()

    # Also clear the auto lockfile so main_program doesn't get confused
    if is_auto_running():
        try:
            os.remove(LOCKFILE)
            log.info("Auto session lockfile cleared.")
        except FileNotFoundError:
            pass

    print("  Valve stopped. Lockfiles cleared.")
    print()


def cmd_start(duration_min: int):
    print()

    if duration_min < 1 or duration_min > MAX_DURATION_MIN:
        print(f"  Duration must be between 1 and {MAX_DURATION_MIN} minutes.")
        sys.exit(1)

    if is_auto_running():
        print("  An automatic session is currently running.")
        print("  Use 'python3 water_now.py stop' to stop it first.")
        sys.exit(1)

    if is_manual_running():
        print("  A manual session is already running.")
        print("  Use 'python3 water_now.py stop' to stop it first.")
        sys.exit(1)

    log.info("Manual START: %d minutes.", duration_min)
    setup_gpio()

    # Handle Ctrl+C gracefully
    def _sigint_handler(sig, frame):
        print("\n  Interrupted — stopping valve.")
        valve_off()
        remove_manual_lock()
        cleanup_gpio()
        sys.exit(0)

    signal.signal(signal.SIGINT,  _sigint_handler)
    signal.signal(signal.SIGTERM, _sigint_handler)

    write_manual_lock(duration_min)
    valve_on()

    print(f"  Watering for {duration_min} minute(s). Press Ctrl+C to stop early.")
    print()

    end_time = time.monotonic() + duration_min * 60
    try:
        while time.monotonic() < end_time:
            remaining = end_time - time.monotonic()
            mins, secs = divmod(int(remaining), 60)
            print(f"  Time remaining: {mins:02d}:{secs:02d}", end="\r", flush=True)
            time.sleep(1)
    finally:
        print()
        valve_off()
        remove_manual_lock()
        cleanup_gpio()
        log.info("Manual session complete.")
        print("  Done. Valve is OFF.")
        print()


# ------------------------------------------------------------------ #
# Entry point                                                          #
# ------------------------------------------------------------------ #

def usage():
    print()
    print("  Usage:")
    print("    python3 water_now.py start [minutes]   start watering (default 10 min, max 90)")
    print("    python3 water_now.py stop               stop immediately")
    print("    python3 water_now.py status             show what is running")
    print()


if __name__ == "__main__":
    args = sys.argv[1:]

    if not args:
        usage()
        sys.exit(0)

    command = args[0].lower()

    if command == "status":
        cmd_status()

    elif command == "stop":
        cmd_stop()

    elif command == "start":
        duration = DEFAULT_DURATION_MIN
        if len(args) > 1:
            try:
                duration = int(args[1])
            except ValueError:
                print(f"  Invalid duration '{args[1]}' — must be a number.")
                usage()
                sys.exit(1)
        cmd_start(duration)

    else:
        print(f"  Unknown command: '{command}'")
        usage()
        sys.exit(1)
