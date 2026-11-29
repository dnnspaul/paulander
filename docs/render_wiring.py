"""Render docs/wiring.png: Pi Zero 2 W header -> both e-ink displays.

Run from the repo root: `uv run python docs/render_wiring.py`
"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).with_name("wiring.png")

# Physical pin -> header name (Raspberry Pi 40-pin header)
PIN_NAMES = {
    1: "3V3", 2: "5V", 3: "GPIO2", 4: "5V", 5: "GPIO3", 6: "GND", 7: "GPIO4", 8: "GPIO14",
    9: "GND", 10: "GPIO15", 11: "GPIO17", 12: "GPIO18", 13: "GPIO27", 14: "GND", 15: "GPIO22",
    16: "GPIO23", 17: "3V3", 18: "GPIO24", 19: "GPIO10", 20: "GND", 21: "GPIO9", 22: "GPIO25",
    23: "GPIO11", 24: "GPIO8", 25: "GND", 26: "GPIO7", 27: "ID_SD", 28: "ID_SC", 29: "GPIO5",
    30: "GND", 31: "GPIO6", 32: "GPIO12", 33: "GPIO13", 34: "GND", 35: "GPIO19", 36: "GPIO16",
    37: "GPIO26", 38: "GPIO20", 39: "GND", 40: "GPIO21",
}

# Display signal -> physical Pi pin (connector order of the Waveshare boards)
COLOR = [("VCC", 1), ("GND", 6), ("DIN", 19), ("CLK", 23), ("CS", 24),
         ("DC", 22), ("RST", 11), ("BUSY", 18), ("PWR", 12)]
BW = [("VCC", 17), ("GND", 20), ("DIN", 38), ("CLK", 40), ("CS", 36),
      ("DC", 29), ("RST", 31), ("BUSY", 33), ("PWR", 37)]
RESERVED = {35: "keep free"}  # SPI1 MISO, claimed by the overlay

C_COLOR = (226, 120, 40)
C_BW = (45, 110, 220)
C_SHARED = (130, 60, 170)
BG = (250, 250, 247)
INK = (30, 30, 30)
PCB = (34, 110, 64)

W, H = 1800, 1420
img = Image.new("RGB", (W, H), BG)
d = ImageDraw.Draw(img)


REPO = Path(__file__).resolve().parents[1]
FONT_CANDIDATES = {
    False: [("/System/Library/Fonts/Helvetica.ttc", 0),
            ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0),
            (str(REPO / "assets/fonts/DejaVuSansMono.ttf"), 0)],
    True: [("/System/Library/Fonts/Helvetica.ttc", 1),
           ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
           (str(REPO / "assets/fonts/DejaVuSansMono-Bold.ttf"), 0)],
}


def font(size, bold=False):
    for path, index in FONT_CANDIDATES[bold]:
        try:
            return ImageFont.truetype(path, size, index=index)
        except OSError:
            continue
    raise SystemExit("no usable font found (Helvetica or DejaVu)")


F_TITLE, F_SUB = font(40, True), font(22)
F_PIN, F_NAME, F_TAG = font(17, True), font(16), font(15, True)
F_TH, F_TD = font(22, True), font(21)


def ctext(xy, text, f, fill=INK):
    d.text(xy, text, font=f, fill=fill, anchor="mm")


# Which tags each pin gets
tags = {}
for sig, p in COLOR:
    tags.setdefault(p, []).append(("C: " + sig, C_COLOR))
for sig, p in BW:
    tags.setdefault(p, []).append(("BW: " + sig, C_BW))
for p, label in RESERVED.items():
    tags.setdefault(p, []).append((label, (200, 30, 30)))

d.text((60, 40), "Paulander wiring - both displays on the Raspberry Pi", font=F_TITLE, fill=INK)
d.text((60, 95), "Pi Zero 2 W seen from the top, SD card on the LEFT, header along the top edge. "
       "Pin 1 = the square pad, inner row, SD-card end.", font=F_SUB, fill=(90, 90, 90))

# Board outline
bx0, by0, bx1, by1 = 60, 300, W - 60, 760
d.rounded_rectangle((bx0, by0, bx1, by1), 30, fill=PCB)
d.rounded_rectangle((bx0 - 10, 590, bx0 + 70, 690), 8, fill=(190, 190, 190), outline=INK)
ctext((bx0 + 30, 640), "SD", F_PIN)
ctext((1140, 640), "Raspberry Pi Zero 2 W", font(19, True), (220, 235, 225))

# Header: top row (board edge) = even pins, bottom row = odd pins
x0, dx = 140, 80
y_top, y_bot, r = 400, 470, 24
d.rounded_rectangle((x0 - 40, y_top - 40, x0 + 19 * dx + 40, y_bot + 40), 8, fill=(20, 20, 20))

for col in range(20):
    x = x0 + col * dx
    for pin, y, up in ((2 * col + 2, y_top, True), (2 * col + 1, y_bot, False)):
        used = pin in tags
        ring = (240, 200, 80) if used else (170, 150, 90)
        if pin == 1:
            d.rectangle((x - r, y - r, x + r, y + r), fill=ring, outline=(255, 255, 255), width=3)
        else:
            d.ellipse((x - r, y - r, x + r, y + r), fill=ring, outline=(255, 255, 255) if used else None, width=3)
        ctext((x, y), str(pin), F_PIN, INK)

        # Name + tags outside the board: above for even pins, below for odd pins
        name = PIN_NAMES[pin]
        ncol = (200, 30, 30) if name in ("3V3", "5V") else INK
        if up:
            ny = by0 - 25
            ctext((x, ny), name, F_NAME, ncol)
            ty = ny - 34
            step = -30
        else:
            ny = by1 + 25
            ctext((x, ny), name, F_NAME, ncol)
            ty = ny + 34
            step = 30
        if used:
            d.line((x, y - r if up else y + r, x, ny + (12 if up else -12)), fill=(255, 255, 255), width=2)
        for label, colr in tags.get(pin, []):
            d.rounded_rectangle((x - 38, ty - 13, x + 38, ty + 13), 6, fill=colr)
            ctext((x, ty), label, F_TAG, (255, 255, 255))
            ty += step

# Tables
def table(x, y, title, rows, colr):
    d.rounded_rectangle((x, y, x + 520, y + 60), 10, fill=colr)
    d.text((x + 20, y + 15), title, font=F_TH, fill=(255, 255, 255))
    y += 75
    for i, h in enumerate(("Display", "Pi pin", "GPIO")):
        d.text((x + 20 + i * 170, y), h, font=F_TH, fill=(90, 90, 90))
    y += 38
    for sig, p in rows:
        d.text((x + 20, y), sig, font=F_TH, fill=INK)
        d.text((x + 190, y), f"pin {p}", font=F_TD, fill=INK)
        d.text((x + 360, y), PIN_NAMES[p], font=F_TD, fill=INK)
        y += 40
    return y


ty = 900
table(60, ty, "Color 7.3\" (E) - SPI0", COLOR, C_COLOR)
table(620, ty, "B/W 7.5\" V2 - SPI1", BW, C_BW)

nx, ny = 1180, ty
d.text((nx, ny), "Notes", font=F_TH, fill=INK)
notes = [
    ("One wire per pin, nothing shared.", INK),
    ("Color on SPI0, B/W on SPI1.", INK),
    ("", INK),
    ("config.txt: dtparam=spi=on +", INK),
    ("dtoverlay=spi1-1cs,cs0_pin=16", INK),
    ("Pin 35 (SPI1 MISO): leave free.", (200, 30, 30)),
    ("", INK),
    ("PWR: only if your board has the pin.", INK),
    ("", INK),
    ("Never connect VCC to 5V (pins 2, 4).", (200, 30, 30)),
]
for i, (line, colr) in enumerate(notes):
    d.text((nx, ny + 45 + i * 30), line, font=F_TD, fill=colr)

img.save(OUT)
print(OUT)
