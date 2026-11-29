"""Hardware test: drive both e-ink displays directly from the Pi.

Color 7.3" (E) on SPI0/CE0, B/W 7.5" V2 on SPI1 (dtoverlay=spi1-1cs,cs0_pin=16).
See docs/wiring.png for the pin map.

Run on the Pi from a root shell (`sudo -i`, then `cd /root/paulander`), with the app stopped:
    systemctl stop paulander
    /root/.local/bin/uv run python scripts/dual_display_test.py [color|bw|both|layout]

`layout` renders the real B/W layout with sample data through the app's Panel code
(lock, BUSY timeout, retries) and is the orientation check (compare with
`uv run python -m src.services.bw_renderer`).
"""
import sys
import time
from datetime import datetime
from pathlib import Path

import pytz
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.services import bw_renderer  # noqa: E402
from src.services.epd_hardware import BW_PINS, COLOR_PINS, EPDBus, Panel, load_drivers  # noqa: E402

epd7in3e, epd7in5_V2 = load_drivers()


def font(size):
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default()


def color_image(w, h):
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    colors = [(0, 0, 0), (255, 255, 255), (255, 255, 0), (255, 0, 0), (0, 0, 255), (0, 255, 0)]
    bw = w // len(colors)
    for i, c in enumerate(colors):
        d.rectangle((i * bw, 0, (i + 1) * bw, h // 2), fill=c, outline=(0, 0, 0))
    d.text((40, h // 2 + 40), "COLOR OK - SPI0 / CE0", font=font(56), fill=(255, 0, 0))
    d.text((40, h // 2 + 130), datetime.now().strftime("%Y-%m-%d %H:%M:%S"), font=font(40), fill=(0, 0, 255))
    return img


def bw_image(w, h):
    img = Image.new("1", (w, h), 255)
    d = ImageDraw.Draw(img)
    d.rectangle((10, 10, w - 10, h - 10), outline=0, width=8)
    for i in range(0, w, 40):
        d.line((i, h - 80, i + 40, h - 30), fill=0, width=4)
    d.text((50, 80), "B/W OK - SPI1", font=font(80), fill=0)
    d.text((50, 220), datetime.now().strftime("%Y-%m-%d %H:%M:%S"), font=font(48), fill=0)
    return img


def run(name, module, bus, make_image):
    print(f"[{name}] init")
    module.epdconfig = bus
    epd = module.EPD()
    t = time.time()
    if epd.init() != 0:
        raise RuntimeError(f"{name}: init failed")
    print(f"[{name}] display")
    epd.display(epd.getbuffer(make_image(epd.width, epd.height)))
    print(f"[{name}] sleep (refresh took {time.time() - t:.1f}s)")
    epd.sleep()


def main():
    which = sys.argv[1] if len(sys.argv) > 1 else "both"
    if which == "layout":
        weather, events = bw_renderer.sample_data(datetime.now(pytz.UTC))
        portrait = bw_renderer.render_bw_image(weather, events, datetime.now(pytz.UTC))
        panel = Panel("bw", epd7in5_V2, BW_PINS, clear_before_display=False)
        try:
            panel.show(bw_renderer.to_panel_image(portrait))
        finally:
            panel.close()
        print("done")
        return
    color_bus = EPDBus(COLOR_PINS)
    bw_bus = EPDBus(BW_PINS)
    try:
        if which in ("color", "both"):
            run("color", epd7in3e, color_bus, color_image)
        if which in ("bw", "both"):
            run("bw", epd7in5_V2, bw_bus, bw_image)
    finally:
        color_bus.close()
        bw_bus.close()
    print("done")


if __name__ == "__main__":
    main()
