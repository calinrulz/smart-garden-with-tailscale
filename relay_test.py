#!/usr/bin/env python3
"""
relay_test.py – Interactive relay test.
Toggles the relay ON/OFF so you can verify the click and LED.
Run with: python3 relay_test.py
"""

import time
import sys

RELAY_PIN = 17  # BCM — change if you wired to a different pin

try:
    import RPi.GPIO as GPIO
except ImportError:
    print("RPi.GPIO not available — are you running this on the Pi?")
    sys.exit(1)

GPIO.setmode(GPIO.BCM)
GPIO.setwarnings(False)
GPIO.setup(RELAY_PIN, GPIO.OUT, initial=GPIO.HIGH)  # HIGH = OFF for active-LOW relay

print(f"Relay test on BCM GPIO {RELAY_PIN}")
print("Active-LOW relay: HIGH = valve OFF, LOW = valve ON\n")

def relay_on():
    GPIO.output(RELAY_PIN, GPIO.LOW)
    print("  >>> RELAY ON  (you should hear a click and see the LED)")

def relay_off():
    GPIO.output(RELAY_PIN, GPIO.HIGH)
    print("  <<< RELAY OFF (click again)")

try:
    # Test 1: single click
    input("Press Enter to turn relay ON for 2 seconds...")
    relay_on()
    time.sleep(2)
    relay_off()
    print()

    # Test 2: three quick clicks to confirm it's responsive
    input("Press Enter to do 3 quick clicks...")
    for i in range(3):
        relay_on()
        time.sleep(0.5)
        relay_off()
        time.sleep(0.5)
    print()

    # Test 3: manual toggle
    print("Manual toggle mode — press Enter to toggle, Ctrl+C to quit.")
    state = False
    while True:
        input(f"  Current state: {'ON ' if state else 'OFF'} — press Enter to toggle...")
        state = not state
        if state:
            relay_on()
        else:
            relay_off()

except KeyboardInterrupt:
    print("\nTest interrupted.")

finally:
    relay_off()
    GPIO.cleanup()
    print("GPIO cleaned up. Relay left in OFF state.")
