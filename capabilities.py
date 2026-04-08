#!/usr/bin/env python3
"""
capabilities.py – Hardware capability probe for the Garden Irrigation System.

Imported by main_program.py and meter_reader.py at startup.
Each probe is wrapped in a try/except so a missing component never
raises — it just sets its flag to False and logs a warning.

Usage:
    from capabilities import caps
    if caps.sensors:
        readings = read_soil_sensors()
    if caps.camera:
        capture_image(path)

The `caps` singleton is built once on first import and cached.
"""

import logging
import subprocess
import sys
import os

log = logging.getLogger(__name__)


class Capabilities:
    """Immutable snapshot of what hardware is reachable right now."""

    def __init__(self):
        self.gpio    = self._probe_gpio()
        self.spi     = self._probe_spi()     # depends on gpio
        self.sensors = self._probe_sensors() # depends on spi
        self.camera  = self._probe_camera()
        self._report()

    # ---------------------------------------------------------------- #
    # Individual probes                                                  #
    # ---------------------------------------------------------------- #

    def _probe_gpio(self) -> bool:
        """RPi.GPIO must import and the process must be allowed to use it."""
        try:
            import RPi.GPIO as GPIO          # noqa: F401
            return True
        except (ImportError, RuntimeError) as exc:
            log.warning("[caps] GPIO unavailable: %s", exc)
            return False

    def _probe_spi(self) -> bool:
        """
        SPI bus must be enabled (/dev/spidev0.0 must exist) and
        spidev must import cleanly.
        """
        if not self.gpio:
            return False
        if not os.path.exists("/dev/spidev0.0"):
            log.warning("[caps] SPI unavailable: /dev/spidev0.0 not found. "
                        "Run 'sudo raspi-config' → Interface Options → SPI → Enable.")
            return False
        try:
            import spidev
            spi = spidev.SpiDev()
            spi.open(0, 0)
            spi.close()
            return True
        except Exception as exc:
            log.warning("[caps] SPI open failed: %s", exc)
            return False

    def _probe_sensors(self) -> bool:
        """
        Try to read MCP3008 CH0. A plausible 0-1023 response means
        the chip and at least one sensor are wired up.
        """
        if not self.spi:
            return False
        try:
            import spidev
            spi = spidev.SpiDev()
            spi.open(0, 0)
            spi.max_speed_hz = 1_350_000
            adc = spi.xfer2([1, (8 + 0) << 4, 0])
            spi.close()
            value = ((adc[1] & 3) << 8) + adc[2]
            if 0 <= value <= 1023:
                return True
            log.warning("[caps] MCP3008 returned out-of-range value %d — "
                        "check wiring.", value)
            return False
        except Exception as exc:
            log.warning("[caps] Sensor probe failed: %s", exc)
            return False

    def _probe_camera(self) -> bool:
        """
        Prefer libcamera-still (Pi Camera Module 3).
        Fall back to checking for a /dev/video* USB webcam.
        """
        # libcamera-still: --list-cameras exits 0 and lists cameras if any found
        try:
            result = subprocess.run(
                ["libcamera-still", "--list-cameras"],
                capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0 and "Available" in result.stdout:
                return True
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass

        # USB webcam fallback
        import glob
        if glob.glob("/dev/video*"):
            try:
                import cv2
                cap = cv2.VideoCapture(0)
                ok = cap.isOpened()
                cap.release()
                if ok:
                    return True
            except Exception:
                pass

        log.warning("[caps] Camera unavailable: neither libcamera nor USB webcam found.")
        return False

    # ---------------------------------------------------------------- #
    # Summary                                                           #
    # ---------------------------------------------------------------- #

    def _report(self):
        status = {
            "GPIO":    self.gpio,
            "SPI bus": self.spi,
            "Sensors": self.sensors,
            "Camera":  self.camera,
        }
        lines = ["[caps] Hardware capability scan:"]
        for name, ok in status.items():
            icon = "✓" if ok else "✗"
            lines.append(f"  {icon} {name}")
        log.info("\n".join(lines))

        # Summarise operating mode for the log
        if not self.gpio:
            log.info("[caps] Mode: SIMULATION (no GPIO — running on non-Pi hardware)")
        elif not self.sensors and not self.camera:
            log.info("[caps] Mode: MINIMAL (relay + valve only)")
        elif not self.sensors:
            log.info("[caps] Mode: RELAY + CAMERA (no soil sensors)")
        elif not self.camera:
            log.info("[caps] Mode: RELAY + SENSORS (no camera / meter OCR)")
        else:
            log.info("[caps] Mode: FULL")

    def __repr__(self):
        return (f"Capabilities(gpio={self.gpio}, spi={self.spi}, "
                f"sensors={self.sensors}, camera={self.camera})")


# Module-level singleton — probed once on first import, cached forever.
caps = Capabilities()
