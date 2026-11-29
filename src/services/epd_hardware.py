"""Direct SPI/GPIO access for both e-ink panels from one process.

The vendor waveshare epdconfig module is a process-wide singleton that claims GPIO pins at
import time, so it is stubbed out before the drivers are imported. Every driver module is then
bound to its own EPDBus: each panel owns its own pins and its own SPI device.
"""
import os
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any, Dict, NamedTuple, Optional, Tuple

from PIL import Image

WAVESHARE_LIB = Path(__file__).resolve().parents[2] / "waveshare-epaper" / "RaspberryPi_JetsonNano" / "python" / "lib"


class PanelPins(NamedTuple):
    spi_bus: int
    spi_dev: int
    rst: int
    dc: int
    busy: int
    pwr: Optional[int]
    cs: int


# Color 7.3" (E) on SPI0 / CE0 (GPIO 8)
COLOR_PINS = PanelPins(spi_bus=0, spi_dev=0, rst=17, dc=25, busy=24, pwr=18, cs=8)
# B/W 7.5" V2 on SPI1, CS on GPIO 16 via dtoverlay=spi1-1cs,cs0_pin=16
BW_PINS = PanelPins(spi_bus=1, spi_dev=0, rst=6, dc=5, busy=13, pwr=26, cs=16)

SPI_SPEED_HZ = 4_000_000
BUSY_TIMEOUT_S = 120      # max wait for BUSY per driver step (init/Clear/display/sleep)
LOCK_TIMEOUT_S = 900      # max wait for the other panel to finish
REFRESH_ATTEMPTS = 3
RETRY_DELAY_S = 2

# Process-wide: only one panel refreshes at a time (both panels share the 3.3 V rail and
# the scheduler and the web API run refreshes in different threads).
PANEL_LOCK = threading.Lock()

_DRIVERS: Optional[Tuple[types.ModuleType, types.ModuleType]] = None


def mock_mode() -> bool:
    """FORCE_MOCK_DISPLAY, read at call time (load_dotenv runs after our import)."""
    return os.getenv('FORCE_MOCK_DISPLAY', 'false').lower() == 'true'


def load_drivers() -> Tuple[types.ModuleType, types.ModuleType]:
    """Import the vendor drivers (color, B/W) with a stubbed epdconfig"""
    global _DRIVERS
    if _DRIVERS is not None:
        return _DRIVERS

    if str(WAVESHARE_LIB) not in sys.path:
        sys.path.insert(0, str(WAVESHARE_LIB))

    # The vendor epdconfig.py grabs GPIO 17/25/18/24 the moment it is imported.
    # Stub it out before importing the drivers, then give each driver its own bus.
    import waveshare_epd  # type: ignore[import-not-found]

    existing = sys.modules.get("waveshare_epd.epdconfig")
    if existing is not None and not getattr(existing, "_paulander_stub", False):
        raise RuntimeError("waveshare_epd.epdconfig was imported before the stub; it claims GPIO pins at import time")
    if existing is None:
        stub = types.ModuleType("waveshare_epd.epdconfig")
        setattr(stub, "_paulander_stub", True)
        sys.modules["waveshare_epd.epdconfig"] = stub
        setattr(waveshare_epd, "epdconfig", stub)

    from waveshare_epd import epd7in3e, epd7in5_V2  # type: ignore[import-not-found]

    _DRIVERS = (epd7in3e, epd7in5_V2)
    return _DRIVERS


class EPDBus:
    """Per-panel replacement for waveshare's module-level epdconfig."""

    def __init__(self, pins: PanelPins):
        self.RST_PIN, self.DC_PIN, self.BUSY_PIN, self.PWR_PIN, self.CS_PIN = pins.rst, pins.dc, pins.busy, pins.pwr, pins.cs
        self._pins = pins
        self._open = False
        self._deadline: Optional[float] = None
        self._armed_seconds: float = BUSY_TIMEOUT_S
        self._rst: Any = None
        self._dc: Any = None
        self._pwr: Any = None
        self._busy: Any = None
        self.SPI: Any = None
        self._create_devices()

    def _create_devices(self):
        import spidev  # type: ignore[import-not-found]
        from gpiozero import DigitalInputDevice, DigitalOutputDevice  # type: ignore[import-not-found]

        pins = self._pins
        try:
            self._rst = DigitalOutputDevice(pins.rst)
            self._dc = DigitalOutputDevice(pins.dc)
            self._pwr = DigitalOutputDevice(pins.pwr) if pins.pwr is not None else None
            self._busy = DigitalInputDevice(pins.busy, pull_up=False)
            self.SPI = spidev.SpiDev()
        except Exception:
            for dev in (self._rst, self._dc, self._pwr, self._busy):
                if dev is not None:
                    try:
                        dev.close()
                    except Exception:
                        pass
            self._rst = self._dc = self._pwr = self._busy = None
            self.SPI = None
            raise

    def digital_write(self, pin, value):
        if pin == self.RST_PIN:
            self._rst.value = value
        elif pin == self.DC_PIN:
            self._dc.value = value
        elif pin == self.PWR_PIN and self._pwr is not None:
            self._pwr.value = value
        # CS is driven by the SPI controller (hardware chip select)

    def digital_read(self, pin):
        if pin == self.BUSY_PIN:
            value = self._busy.value
            if value == 0 and self._deadline is not None and time.monotonic() > self._deadline:
                raise TimeoutError(f"BUSY (GPIO {self.BUSY_PIN}) still busy after {self._armed_seconds}s")
            if value == 0:
                time.sleep(0.005)  # the vendor ReadBusy loop has no sleep of its own: don't spin a core
            return value
        return 0

    def delay_ms(self, ms):
        time.sleep(ms / 1000.0)

    def spi_writebyte(self, data):
        self.SPI.writebytes(data)

    def spi_writebyte2(self, data):
        self.SPI.writebytes2(data)

    def module_init(self, cleanup=False):
        if self._pwr is not None:
            self._pwr.on()
        if not self._open:
            try:
                self.SPI.open(self._pins.spi_bus, self._pins.spi_dev)
            except Exception as e:
                print(f"✗ SPI{self._pins.spi_bus}.{self._pins.spi_dev} open failed: {e}")
                return -1
            self.SPI.max_speed_hz = SPI_SPEED_HZ
            self.SPI.mode = 0b00
            self._open = True
        return 0

    def module_exit(self, cleanup=False):
        if self._open:
            self.SPI.close()
            self._open = False
        for dev in (self._rst, self._dc, self._pwr):
            if dev is not None:
                dev.off()

    def arm_busy_timeout(self, seconds: float = BUSY_TIMEOUT_S) -> None:
        self._armed_seconds = seconds
        self._deadline = time.monotonic() + seconds

    def disarm_busy_timeout(self) -> None:
        self._deadline = None

    def close(self):
        try:
            self.module_exit()
        except Exception:
            pass
        for dev in (self._rst, self._dc, self._pwr, self._busy):
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass
        self._rst = self._dc = self._pwr = self._busy = None

    def reset_hardware(self):
        """Release and re-claim only this bus's pins"""
        self.close()
        self._create_devices()


class Panel:
    def __init__(self, name: str, driver: types.ModuleType, pins: PanelPins, clear_before_display: bool):
        self.name = name
        self.driver = driver
        self.clear_before_display = clear_before_display
        self.bus = EPDBus(pins)
        self.last_error: Optional[str] = None
        self.size = (driver.EPD_WIDTH, driver.EPD_HEIGHT)
        driver.epdconfig = self.bus

    def show(self, image: Image.Image) -> None:
        """Refresh the panel with image, retrying with a hardware reset between attempts"""
        if image.size != self.size:
            raise ValueError(f"{self.name}: image is {image.size}, panel needs {self.size}")

        if not PANEL_LOCK.acquire(blocking=False):
            print(f"{self.name}: waiting for the other panel to finish...")
            if not PANEL_LOCK.acquire(timeout=LOCK_TIMEOUT_S):
                raise RuntimeError(f"{self.name}: panel lock not free after {LOCK_TIMEOUT_S}s")
        try:
            last_exc: Optional[Exception] = None
            for attempt in range(1, REFRESH_ATTEMPTS + 1):
                print(f"{self.name}: refresh attempt {attempt}/{REFRESH_ATTEMPTS}")
                started = time.time()
                try:
                    self._refresh_once(image)
                    self.last_error = None
                    print(f"✓ {self.name} panel refreshed in {time.time() - started:.1f}s")
                    return
                except Exception as e:
                    last_exc = e
                    print(f"✗ {self.name} refresh attempt {attempt} failed: {e}")
                    try:
                        self.bus.reset_hardware()
                    except Exception as reset_error:
                        print(f"✗ {self.name} hardware reset failed: {reset_error}")
                    if attempt < REFRESH_ATTEMPTS:
                        time.sleep(RETRY_DELAY_S)
            self.last_error = str(last_exc)
            raise RuntimeError(f"{self.name} panel refresh failed after {REFRESH_ATTEMPTS} attempts: {last_exc}")
        finally:
            PANEL_LOCK.release()

    def _refresh_once(self, image: Image.Image) -> None:
        self.driver.epdconfig = self.bus          # defensive re-bind
        if self.bus._rst is None:                 # a failed reset_hardware left the bus without devices
            self.bus._create_devices()
        epd = self.driver.EPD()                   # reads *_PIN attributes from the bus
        try:
            self.bus.arm_busy_timeout()
            if epd.init() != 0:
                raise RuntimeError("init failed (module_init returned non-zero)")
            if self.clear_before_display:
                self.bus.arm_busy_timeout()
                epd.Clear()
            buffer = epd.getbuffer(image)
            self.bus.arm_busy_timeout()
            epd.display(buffer)
            self.bus.arm_busy_timeout()
            epd.sleep()                           # vendor sleep() calls module_exit()
        finally:
            self.bus.disarm_busy_timeout()

    def close(self) -> None:
        self.bus.close()


_PANELS: Dict[str, Panel] = {}
_PANEL_ERRORS: Dict[str, str] = {}
_REGISTRY_LOCK = threading.Lock()


def get_panel(kind: str) -> Optional[Panel]:
    """Process-wide panel singleton ('color' or 'bw'); None in mock mode or if unavailable"""
    if kind not in ('color', 'bw'):
        raise ValueError(f"unknown panel: {kind}")
    if mock_mode():
        return None
    with _REGISTRY_LOCK:
        if kind in _PANELS:
            return _PANELS[kind]
        try:
            epd7in3e, epd7in5_V2 = load_drivers()
            if kind == 'color':
                panel = Panel('color', epd7in3e, COLOR_PINS, clear_before_display=True)
            else:
                panel = Panel('bw', epd7in5_V2, BW_PINS, clear_before_display=False)
            _PANELS[kind] = panel
            _PANEL_ERRORS.pop(kind, None)
            print(f"✓ {kind} panel hardware ready")
            return panel
        except Exception as e:
            _PANEL_ERRORS[kind] = str(e)
            print(f"✗ {kind} panel unavailable: {e}")
            return None


def panel_status(kind: str) -> str:
    """'mock', 'unavailable', 'error' or 'active'"""
    if mock_mode():
        return 'mock'
    # read-only: hardware construction is left to the refresh path
    panel = _PANELS.get(kind)
    if panel is None:
        return 'error' if kind in _PANEL_ERRORS else 'unavailable'
    if panel.last_error:
        return 'error'
    return 'active'
