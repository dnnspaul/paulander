"""Pillow renderer for the 7.5" B/W panel.

The layout is ported from the former ESP32 sketch (GxEPD2, setRotation(3)): a portrait
480x800 canvas. Coordinates are the sketch's; text y values are baselines (GFX setCursor
semantics), hence anchor="ls"/"ms". Pure Pillow + pytz: no hardware, no network.
"""
import functools
import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytz
from PIL import Image, ImageDraw, ImageFont

CANVAS_SIZE = (480, 800)      # portrait, as the panel is mounted
PANEL_ROTATION = 90           # PIL degrees counter-clockwise; equals GxEPD2 setRotation(3).
                              # If the panel shows the layout upside down, use 270.
DISPLAY_TZ = pytz.timezone("Europe/Berlin")
FONT_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"
FONT_REGULAR = "DejaVuSansMono.ttf"
FONT_BOLD = "DejaVuSansMono-Bold.ttf"
SMALL_PX = 18                 # ~ FreeMono 9pt: 10.8 px advance (sketch assumes 11)
LARGE_PX = 23                 # ~ FreeMonoBold 12pt: 13.9 px advance (sketch assumes 14)
MARGIN = 30
RULE_Y = 755                  # footer rule
OVERFLOW_GAP = 21             # baseline of the "+ N weitere..." line below the last row
OVERFLOW_LIMIT = RULE_Y - 7   # that baseline must stay above this
CARD_Y, CARD_W, CARD_H = 65, 126, 138     # weather cards: title, icon, temperature, label
BLACK, WHITE = 0, 255
LABEL_PAD, LABEL_MIN_PX = 6, 12           # card label: side padding, smallest font size

WEEKDAYS = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
WEEKDAYS_SHORT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
          "September", "Oktober", "November", "Dezember"]


@functools.lru_cache(maxsize=None)
def _font(bold: bool, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / (FONT_BOLD if bold else FONT_REGULAR)), size)


def _clean(s: Any) -> str:
    return " ".join(str(s or "").split())


def _box(x: int, y: int, w: int, h: int) -> Tuple[int, int, int, int]:
    """GFX rect (x, y, w, h) as an inclusive Pillow box"""
    return (x, y, x + w - 1, y + h - 1)


def _temp_text(t_min: Any, t_max: Any) -> str:
    lo = str(int(round(float(t_min))))   # int(): no "-0" for values between -0.5 and 0
    hi = str(int(round(float(t_max))))
    return f"{lo}°C" if lo == hi else f"{lo}/{hi}°"   # "/": "-1-5°" would read badly


# --- weather icons -----------------------------------------------------------------------------
# Drawn with Pillow primitives (no image assets or emoji fonts). Every icon fits a 48x44 box.
ICON_W, ICON_H = 48, 44
LINE = 2

# OpenWeather condition id -> (icon kind, German label); a label wider than the card is drawn smaller
_CONDITION_GROUPS = [
    (200, 232, "thunder", "Gewitter"),
    (300, 321, "drizzle", "Nieseln"),
    (500, 501, "rain", "Regen"),
    (502, 504, "heavy_rain", "Starkregen"),
    (511, 511, "sleet", "Eisregen"),
    (520, 531, "shower", "Schauer"),
    (600, 602, "snow", "Schnee"),
    (611, 616, "sleet", "Schneeregen"),
    (620, 622, "snow", "Schnee"),
    (701, 701, "fog", "Dunst"),
    (711, 711, "fog", "Rauch"),
    (721, 721, "fog", "Dunst"),
    (731, 731, "fog", "Staub"),
    (741, 741, "fog", "Nebel"),
    (751, 751, "fog", "Sand"),
    (761, 761, "fog", "Staub"),
    (762, 762, "fog", "Asche"),
    (771, 771, "wind", "Böen"),
    (781, 781, "wind", "Tornado"),
    (801, 801, "partly", "Heiter"),
    (802, 802, "partly", "Wolkig"),
    (803, 803, "cloud", "Bewölkt"),
    (804, 804, "overcast", "Bedeckt"),
]
# fallback when only the icon code ("10d", "01n", ...) is known
_ICON_CODE_IDS = {"01": 800, "02": 801, "03": 802, "04": 803, "09": 520, "10": 500, "11": 200, "13": 600, "50": 741}


def weather_kind(condition_id: Any, icon: Any = None, allow_night: bool = True) -> Tuple[str, str]:
    """Map an OpenWeather condition id (or, without one, the icon code) to (icon kind, label)

    The label comes only from this table, never from the free-text description, so it is
    always short enough for the card. Unknown conditions give ("none", "--").
    allow_night=False ignores the night flag of the icon code: the HEUTE and MORGEN cards summarise a
    whole day, whose first forecast slot is often a night one.
    """
    night = allow_night and str(icon or "").endswith("n")
    try:
        cid = int(condition_id)
    except (TypeError, ValueError):
        cid = _ICON_CODE_IDS.get(str(icon or "")[:2])
        if cid is None:
            return "none", "--"
    if cid == 800:
        return ("moon", "Klar") if night else ("sun", "Sonnig")
    for lo, hi, kind, label in _CONDITION_GROUPS:
        if lo <= cid <= hi:
            if night and kind == "partly":
                kind = "moon_cloud"
            elif night and kind == "shower":
                kind = "moon_shower"
            return kind, label
    return "none", "--"


def _grown(box: Tuple[float, float, float, float], e: int) -> Tuple[int, int, int, int]:
    return (round(box[0]) - e, round(box[1]) - e, round(box[2]) + e, round(box[3]) + e)


def _cloud(draw: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int) -> None:
    """Outlined cloud in the box (x, y, w, h): the union of its shapes, grown for the outline and
    then filled white again, so whatever is behind the cloud is hidden"""
    rr = h * 0.32
    big = h * 0.85
    bx = w * 0.40 - big / 2
    small = h * 0.62
    sx = w * 0.70 - small / 2
    parts = [
        ("e", (0, h - 2 * rr, 2 * rr, h)),
        ("e", (w - 2 * rr, h - 2 * rr, w, h)),
        ("r", (rr, h - 2 * rr, w - rr, h)),
        ("e", (bx, 0, bx + big, big)),
        ("e", (sx, h * 0.18, sx + small, h * 0.18 + small)),
    ]
    for fill, grow in ((BLACK, LINE), (WHITE, 0)):
        for kind, (x0, y0, x1, y1) in parts:
            box = _grown((x + x0, y + y0, x + x1, y + y1), grow)
            if kind == "e":
                draw.ellipse(box, fill=fill)
            else:
                draw.rectangle(box, fill=fill)


def _sun(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int, ray_in: int, ray_out: int) -> None:
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=WHITE, outline=BLACK, width=LINE)
    for i in range(8):
        a = math.radians(i * 45)
        draw.line((cx + ray_in * math.cos(a), cy + ray_in * math.sin(a),
                   cx + ray_out * math.cos(a), cy + ray_out * math.sin(a)), fill=BLACK, width=LINE)


def _moon(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int) -> None:
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=BLACK)
    ox, oy, r2 = cx + r * 0.55, cy - r * 0.35, r * 0.85
    draw.ellipse((ox - r2, oy - r2, ox + r2, oy + r2), fill=WHITE)


def _rain(draw: ImageDraw.ImageDraw, xs: List[int], y0: int, length: int) -> None:
    for x in xs:
        draw.line((x + 2, y0, x - 2, y0 + length), fill=BLACK, width=LINE)


def _flake(draw: ImageDraw.ImageDraw, cx: int, cy: int, r: int = 3) -> None:
    for a in (0, 45, 90, 135):
        dx, dy = r * math.cos(math.radians(a)), r * math.sin(math.radians(a))
        draw.line((cx - dx, cy - dy, cx + dx, cy + dy), fill=BLACK, width=1)


def draw_weather_icon(draw: ImageDraw.ImageDraw, cx: int, top: int, kind: str) -> None:
    """Draw the icon of `kind` (see weather_kind) centered on cx, from y=top down ICON_H px"""
    ox, oy = cx - ICON_W // 2, top

    if kind == "sun":
        _sun(draw, ox + 24, oy + 22, 10, 14, 20)
    elif kind == "moon":
        _moon(draw, ox + 24, oy + 22, 15)
    elif kind == "partly":
        _sun(draw, ox + 17, oy + 15, 8, 12, 16)
        _cloud(draw, ox + 12, oy + 18, 34, 22)
    elif kind == "moon_cloud":
        _moon(draw, ox + 17, oy + 14, 11)
        _cloud(draw, ox + 12, oy + 18, 34, 22)
    elif kind == "cloud":
        _cloud(draw, ox + 4, oy + 9, 40, 26)
    elif kind == "overcast":
        _cloud(draw, ox + 17, oy + 3, 28, 19)
        _cloud(draw, ox + 3, oy + 14, 36, 24)
    elif kind == "drizzle":
        _cloud(draw, ox + 5, oy + 2, 38, 24)
        for x, y in ((13, 33), (24, 33), (35, 33), (18, 39), (29, 39)):
            draw.rectangle((ox + x, oy + y, ox + x + 1, oy + y + 2), fill=BLACK)
    elif kind == "rain":
        _cloud(draw, ox + 5, oy + 2, 38, 24)
        _rain(draw, [ox + 15, ox + 24, ox + 33], oy + 33, 9)
    elif kind == "heavy_rain":
        _cloud(draw, ox + 5, oy + 2, 38, 24)
        _rain(draw, [ox + 12, ox + 20, ox + 28, ox + 36], oy + 32, 11)
    elif kind == "shower":
        _sun(draw, ox + 14, oy + 11, 7, 10, 13)
        _cloud(draw, ox + 13, oy + 9, 33, 21)
        _rain(draw, [ox + 20, ox + 29, ox + 38], oy + 35, 8)
    elif kind == "moon_shower":
        _moon(draw, ox + 14, oy + 11, 8)
        _cloud(draw, ox + 13, oy + 9, 33, 21)
        _rain(draw, [ox + 20, ox + 29, ox + 38], oy + 35, 8)
    elif kind == "wind":
        draw.line((ox + 6, oy + 14, ox + 33, oy + 14), fill=BLACK, width=LINE)
        draw.arc((ox + 28, oy + 4, ox + 38, oy + 14), 180, 450, fill=BLACK, width=LINE)
        draw.line((ox + 2, oy + 24, ox + 40, oy + 24), fill=BLACK, width=LINE)
        draw.line((ox + 10, oy + 34, ox + 31, oy + 34), fill=BLACK, width=LINE)
        draw.arc((ox + 26, oy + 34, ox + 36, oy + 44), 270, 540, fill=BLACK, width=LINE)
    elif kind == "thunder":
        _cloud(draw, ox + 5, oy + 1, 38, 24)
        draw.polygon([(ox + 27, oy + 27), (ox + 17, oy + 37), (ox + 23, oy + 37), (ox + 20, oy + 44),
                      (ox + 32, oy + 33), (ox + 26, oy + 33)], fill=BLACK)
    elif kind == "snow":
        _cloud(draw, ox + 5, oy + 1, 38, 24)
        for x, y in ((13, 34), (24, 40), (35, 34)):
            _flake(draw, ox + x, oy + y)
    elif kind == "sleet":
        _cloud(draw, ox + 5, oy + 1, 38, 24)
        _rain(draw, [ox + 14, ox + 35], oy + 31, 9)
        _flake(draw, ox + 24, oy + 37)
    elif kind == "fog":
        for y, x0, x1 in ((8, 8, 36), (18, 12, 44), (28, 4, 34), (38, 10, 40)):
            draw.line((ox + x0, oy + y, ox + x1, oy + y), fill=BLACK, width=LINE + 1)
    # "none": nothing is drawn


def _weather_card(draw: ImageDraw.ImageDraw, x: int, title: str, t_min: Any, t_max: Any,
                  condition_id: Any, icon: Any, allow_night: bool = True) -> None:
    y, card_w = CARD_Y, CARD_W
    kind, label = weather_kind(condition_id, icon, allow_night)
    cx = x + card_w // 2
    draw.rectangle(_box(x, y, card_w, CARD_H), outline=BLACK)
    draw.text((cx, y + 20), title, font=_font(False, SMALL_PX), fill=BLACK, anchor="ms")
    draw_weather_icon(draw, cx, y + 30, kind)
    draw.text((cx, y + 100), _temp_text(t_min, t_max), font=_font(True, LARGE_PX), fill=BLACK, anchor="ms")
    px = SMALL_PX     # never truncate or abbreviate: a wide label gets a smaller font instead
    while px > LABEL_MIN_PX and _font(False, px).getlength(label) > card_w - 2 * LABEL_PAD:
        px -= 1
    draw.text((cx, y + CARD_H - 15), label, font=_font(False, px), fill=BLACK, anchor="ms")


def _info_card(draw: ImageDraw.ImageDraw, x: int, title: str, lines: List[str]) -> None:
    y, card_w = CARD_Y, CARD_W
    cx = x + card_w // 2
    draw.rectangle(_box(x, y, card_w, CARD_H), outline=BLACK)
    draw.text((cx, y + 20), title, font=_font(False, SMALL_PX), fill=BLACK, anchor="ms")
    base = y + CARD_H // 2 + 12 - 11 * (len(lines) - 1)
    for i, line in enumerate(lines):
        draw.text((cx, base + 22 * i), line, font=_font(False, SMALL_PX), fill=BLACK, anchor="ms")


def _date_label(event_date: date, today: date) -> str:
    wd = WEEKDAYS_SHORT[event_date.weekday()]
    dm = f"{event_date.day:02d}.{event_date.month:02d}."
    if event_date == today:
        return f"HEUTE - {wd}, {dm}"
    if event_date == today + timedelta(days=1):
        return f"MORGEN - {wd}, {dm}"
    if event_date.year == today.year:
        return f"{wd}, {dm}"
    return f"{wd}, {dm}{event_date.year}"


def render_bw_image(weather: Optional[Dict[str, Any]], events: Optional[List[Dict[str, Any]]], now: datetime,
                    calendar_error: Optional[str] = None, calendar_attempt: Optional[int] = None) -> Image.Image:
    """Draw the portrait 480x800 layout (mode "1")

    calendar_error: None, 'unreachable' or 'not_configured'; replaces the events list with a notice.
    calendar_attempt: epoch seconds of the calendar fetch, shown as "Letzter Versuch" (default: now).
    Empty weather (no data ever fetched) is drawn as "Keine Daten" cards.
    """
    no_weather = not weather
    weather = weather or {}
    events = events or []
    if now.tzinfo is None:
        now = pytz.UTC.localize(now)
    now_local = now.astimezone(DISPLAY_TZ)
    W, H = CANVAS_SIZE

    small = _font(False, SMALL_PX)
    small_bold = _font(True, SMALL_PX)
    large_bold = _font(True, LARGE_PX)

    img = Image.new("1", CANVAS_SIZE, WHITE)
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"  # crisp, non-antialiased glyphs on a 1-bit canvas

    # 1. Header
    draw.text((W // 2, 24), WEEKDAYS[now_local.weekday()], font=large_bold, fill=BLACK, anchor="ms")
    date_line = f"{now_local.day}. {MONTHS[now_local.month - 1]} {now_local.year}"
    location = _clean(weather.get('location'))
    if location:
        date_line += f" - {location}"
    draw.text((W // 2, 46), date_line[:39], font=small, fill=BLACK, anchor="ms")
    draw.line((MARGIN, 56, W - MARGIN, 56), fill=BLACK)

    # 2. Weather cards
    card_w = CARD_W
    xs = [MARGIN, MARGIN + card_w + 20, MARGIN + 2 * card_w + 40]
    if no_weather:
        for x, title in zip(xs, ("JETZT", "HEUTE", "MORGEN")):
            _info_card(draw, x, title, ["Keine", "Daten"])
    else:
        current = weather.get('current_temperature') or 0
        _weather_card(draw, xs[0], "JETZT", current, current,
                      weather.get('current_condition_id'), weather.get('current_icon'))
        _weather_card(draw, xs[1], "HEUTE", weather.get('today_min') or 0, weather.get('today_max') or 0,
                      weather.get('today_condition_id'), weather.get('today_icon'), allow_night=False)
        if weather.get('tomorrow_min') is None or weather.get('tomorrow_max') is None:
            _info_card(draw, xs[2], "MORGEN", ["Keine", "Daten"])
        else:
            _weather_card(draw, xs[2], "MORGEN", weather.get('tomorrow_min'), weather.get('tomorrow_max'),
                          weather.get('tomorrow_condition_id'), weather.get('tomorrow_icon'), allow_night=False)

    # 3. Details bar
    bar_x, bar_y, bar_w, bar_h = MARGIN, CARD_Y + CARD_H + 10, 420, 25
    draw.rectangle(_box(bar_x, bar_y, bar_w, bar_h), outline=BLACK)
    base = bar_y + 18
    if no_weather:
        draw.text((bar_x + bar_w // 2, base), "Wetter nicht erreichbar", font=small, fill=BLACK, anchor="ms")
    else:
        humidity = int(weather.get('humidity') or 0)
        if humidity > 0:
            draw.text((40, base), f"F:{humidity}%", font=small, fill=BLACK, anchor="ls")
        wind = float(weather.get('wind_speed') or 0)
        if wind > 0:
            draw.text((110, base), f"W:{wind:.1f}m/s", font=small, fill=BLACK, anchor="ls")
        ts = int(weather.get('timestamp') or now.timestamp())
        minutes = max(0, (int(now.timestamp()) - ts) // 60)
        age = f"vor {minutes}m" if minutes < 60 else f"vor {minutes // 60}h"
        draw.text((bar_x + bar_w - 100, base), age, font=small, fill=BLACK, anchor="ls")

    # 4. Events
    draw.text((MARGIN, bar_y + 65), "TERMINE", font=large_bold, fill=BLACK, anchor="ls")
    y = bar_y + 90
    bottom = RULE_Y - 15
    valid_events = [e for e in events if e.get('start') is not None and _clean(e.get('title'))]
    if calendar_error:
        draw.rectangle(_box(MARGIN, y, 420, 60), outline=BLACK, width=2)
        if calendar_error == 'not_configured':
            draw.text((W // 2, y + 26), "Kalender nicht eingerichtet", font=small_bold, fill=BLACK, anchor="ms")
            draw.text((W // 2, y + 48), "Bitte im Webinterface einrichten", font=small, fill=BLACK, anchor="ms")
        else:
            attempt = datetime.fromtimestamp(calendar_attempt or int(now.timestamp()), DISPLAY_TZ).strftime("%H:%M")
            draw.text((W // 2, y + 26), "Kalender nicht erreichbar", font=small_bold, fill=BLACK, anchor="ms")
            draw.text((W // 2, y + 48), f"Letzter Versuch {attempt}", font=small, fill=BLACK, anchor="ms")
    elif not valid_events:
        draw.rectangle(_box(MARGIN, y, 420, 40), outline=BLACK)
        draw.text((W // 2, y + 25), "Keine anstehenden Termine", font=small, fill=BLACK, anchor="ms")
    else:
        today = now_local.date()
        last_date: Optional[date] = None
        drawn = 0
        for i, event in enumerate(valid_events):
            start = event['start']
            all_day = bool(event.get('all_day'))
            if all_day:
                event_date = start.astimezone(pytz.UTC).date()
            else:
                event_date = start.astimezone(DISPLAY_TZ).date()
            needs_header = event_date != last_date
            required = (28 if needs_header else 0) + 40
            # keep room for the "+ N weitere..." line only when events are left over
            if i < len(valid_events) - 1:
                fits = y + required + OVERFLOW_GAP <= OVERFLOW_LIMIT
            else:
                fits = y + required <= bottom
            if not fits:
                break
            if needs_header:
                draw.text((MARGIN, y + 16), _date_label(event_date, today), font=small_bold, fill=BLACK, anchor="ls")
                draw.line((MARGIN, y + 24, W - MARGIN, y + 24), fill=BLACK)
                y += 28
                last_date = event_date
            draw.rectangle(_box(MARGIN, y, 70, 40), fill=BLACK)
            time_text = "--:--" if all_day else start.astimezone(DISPLAY_TZ).strftime("%H:%M")
            draw.text((38, y + 26), time_text, font=small_bold, fill=WHITE, anchor="ls")
            title = _clean(event.get('title'))
            if len(title) > 30:
                title = title[:28] + ".."
            loc = _clean(event.get('location'))
            if loc == "None":
                loc = ""
            if len(loc) > 28:
                loc = loc[:26] + ".."
            draw.text((110, y + (15 if loc else 25)), title, font=small_bold, fill=BLACK, anchor="ls")
            if loc:
                draw.text((110, y + 36), f"@ {loc}", font=small, fill=BLACK, anchor="ls")
            y += 50
            drawn += 1
        remaining = len(valid_events) - drawn
        if remaining > 0:
            draw.text((MARGIN, y - 10 + OVERFLOW_GAP), f"+ {remaining} weitere...", font=small, fill=BLACK, anchor="ls")

    # 5. Footer
    footer_y = H - 25
    draw.line((MARGIN, RULE_Y, W - MARGIN, RULE_Y), fill=BLACK)
    draw.text((MARGIN, footer_y), "PAULANDER", font=small, fill=BLACK, anchor="ls")
    if calendar_error != 'unreachable':   # the notice already shows the time of the last attempt
        hhmm = now_local.strftime("%H:%M")
        draw.text((W // 2, footer_y), f"Update:{hhmm}", font=small, fill=BLACK, anchor="ms")
    draw.text((430, footer_y), "<3", font=small, fill=BLACK, anchor="ls")

    return img


def to_panel_image(portrait: Image.Image) -> Image.Image:
    """Rotate the portrait canvas to the panel's native 800x480"""
    if portrait.size != CANVAS_SIZE:
        raise ValueError(f"portrait image must be {CANVAS_SIZE}, got {portrait.size}")
    return portrait.rotate(PANEL_ROTATION, expand=True)


def sample_data(now: datetime) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Generic demo data for the mock render and the hardware layout test"""
    weather = {
        'current_temperature': 7.4,
        'current_description': "Leichter Regen",
        'current_condition_id': 500,
        'current_icon': "10d",
        'today_min': 3.2,
        'today_max': 9.6,
        'today_description': "Überwiegend bewölkt",
        'today_condition_id': 801,
        'today_icon': "02d",
        'tomorrow_min': -1.0,
        'tomorrow_max': 5.0,
        'tomorrow_description': "Klarer Himmel",
        'tomorrow_condition_id': 800,
        'tomorrow_icon': "01n",   # first slot of the day is a night one; the card must still show a sun
        'location': "Berlin",
        'humidity': 81,
        'wind_speed': 4.3,
        'timestamp': int(now.timestamp()) - 12 * 60,
    }
    today = now.astimezone(DISPLAY_TZ).date()

    def timed(d: date, hour: int, minute: int, title: str, location: str = "") -> Dict[str, Any]:
        start = DISPLAY_TZ.localize(datetime(d.year, d.month, d.day, hour, minute))
        return {'title': title, 'location': location, 'start': start, 'all_day': False}

    def all_day(d: date, title: str) -> Dict[str, Any]:
        return {'title': title, 'location': '', 'start': datetime(d.year, d.month, d.day, tzinfo=pytz.UTC),
                'all_day': True}

    try:
        next_year = today.replace(year=today.year + 1)
    except ValueError:
        next_year = today.replace(year=today.year + 1, day=28)
    d1, d2, d3 = (today + timedelta(days=n) for n in (1, 2, 3))
    events = [
        all_day(today, "Feiertag"),
        timed(today, 9, 30, "Team-Meeting", "Büro"),
        timed(today, 18, 0, "Wocheneinkauf"),
        timed(d1, 8, 15, "Sehr langer Termintitel, der gekürzt werden muss", "Ein ziemlich langer Ortsname für den Test"),
        timed(d1, 19, 0, "Konzert", "Stadthalle"),
        timed(d2, 10, 0, "Zahnarzt", "Praxis am Markt"),
        timed(d2, 15, 0, "Kaffee"),
        timed(d3, 11, 0, "Fahrradwerkstatt"),
        timed(today + timedelta(days=7), 20, 0, "Kino", "Zentrum"),
        all_day(today + timedelta(days=12), "Urlaub"),
        timed(next_year, 12, 0, "Jahrestermin"),
    ]
    return weather, events


def render_icon_sheet() -> Image.Image:
    """One weather card per icon kind and label, three per row (documentation/layout check)"""
    samples = [(800, "01d"), (800, "01n"), (801, "02d"), (801, "02n"), (802, "03d"), (803, "04d"),
               (804, "04d"), (300, "09d"), (500, "10d"), (502, "10d"), (511, "13d"), (520, "09d"),
               (200, "11d"), (600, "13d"), (611, "13d"), (741, "50d"), (701, "50d"), (771, "50d"), (781, "50d"),
               (521, "09n"), (None, None)]
    rows = (len(samples) + 2) // 3
    sheet = Image.new("1", (CANVAS_SIZE[0], rows * (CARD_H + 10) + 10), WHITE)
    draw = ImageDraw.Draw(sheet)
    draw.fontmode = "1"
    for i, (cid, icon) in enumerate(samples):
        x = MARGIN + (i % 3) * (CARD_W + 20)
        # _weather_card draws at the fixed CARD_Y, so draw each card on a strip and paste it
        strip = Image.new("1", (CANVAS_SIZE[0], CARD_Y + CARD_H + 1), WHITE)
        sdraw = ImageDraw.Draw(strip)
        sdraw.fontmode = "1"
        _weather_card(sdraw, x, str(cid or "?"), 7, 7, cid, icon)
        sheet.paste(strip.crop((x, CARD_Y, x + CARD_W, CARD_Y + CARD_H)),
                    (x, 10 + (i // 3) * (CARD_H + 10)))
    return sheet


def main(argv: List[str]) -> int:
    out = Path(argv[0]) if argv else Path("bw_sample.png")
    now = datetime.now(pytz.UTC)
    weather, events = sample_data(now)

    full = render_bw_image(weather, events, now)
    full.save(out)
    empty_weather = dict(weather, tomorrow_min=None, tomorrow_max=None)
    empty = render_bw_image(empty_weather, [], now)
    empty_path = out.with_name(out.stem + "-empty.png")
    empty.save(empty_path)
    panel = to_panel_image(full)
    panel_path = out.with_name(out.stem + "-panel.png")
    panel.save(panel_path)

    error = render_bw_image(weather, [], now, calendar_error='unreachable')
    error_path = out.with_name(out.stem + "_calendar_error.png")
    error.save(error_path)

    weather_error = render_bw_image(None, events, now)
    weather_error_path = out.with_name(out.stem + "-weather-error.png")
    weather_error.save(weather_error_path)

    icons = render_icon_sheet()
    icons_path = out.with_name(out.stem + "_icons.png")
    icons.save(icons_path)

    for path, image in ((out, full), (empty_path, empty), (panel_path, panel), (error_path, error),
                        (weather_error_path, weather_error),
                        (icons_path, icons)):
        print(f"✓ {path} ({image.size[0]}x{image.size[1]})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
