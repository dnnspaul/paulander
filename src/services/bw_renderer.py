"""Pillow renderer for the 7.5" B/W panel.

The layout is ported from the former ESP32 sketch (GxEPD2, setRotation(3)): a portrait
480x800 canvas. Coordinates are the sketch's; text y values are baselines (GFX setCursor
semantics), hence anchor="ls"/"ms". Pure Pillow + pytz: no hardware, no network.
"""
import functools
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
BLACK, WHITE = 0, 255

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
    lo = f"{float(t_min):.0f}"
    hi = f"{float(t_max):.0f}"
    return f"{lo}°C" if lo == hi else f"{lo}-{hi}°"


def _weather_card(draw: ImageDraw.ImageDraw, x: int, title: str, t_min: Any, t_max: Any, desc: Any) -> None:
    y, card_w, card_h = 65, 126, 130
    cx = x + card_w // 2
    draw.rectangle(_box(x, y, card_w, card_h), outline=BLACK)
    draw.text((cx, y + 20), title, font=_font(False, SMALL_PX), fill=BLACK, anchor="ms")
    draw.text((cx, y + 60), _temp_text(t_min, t_max), font=_font(True, LARGE_PX), fill=BLACK, anchor="ms")
    text = _clean(desc)
    if len(text) > 11:
        text = text[:9] + ".."
    draw.text((cx, y + card_h - 20), text, font=_font(False, SMALL_PX), fill=BLACK, anchor="ms")


def _info_card(draw: ImageDraw.ImageDraw, x: int, title: str, text: str) -> None:
    y, card_w, card_h = 65, 126, 130
    cx = x + card_w // 2
    draw.rectangle(_box(x, y, card_w, card_h), outline=BLACK)
    draw.text((cx, y + 20), title, font=_font(False, SMALL_PX), fill=BLACK, anchor="ms")
    draw.text((cx, y + 65 + 5), text, font=_font(False, SMALL_PX), fill=BLACK, anchor="ms")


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
                    calendar_error: Optional[str] = None) -> Image.Image:
    """Draw the portrait 480x800 layout (mode "1")

    calendar_error: None, 'unreachable' or 'not_configured'; replaces the events list with a notice.
    """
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
    card_w = (W - 60 - 40) // 3
    xs = [MARGIN, MARGIN + card_w + 20, MARGIN + 2 * card_w + 40]
    current = weather.get('current_temperature') or 0
    _weather_card(draw, xs[0], "JETZT", current, current, weather.get('current_description'))
    _weather_card(draw, xs[1], "HEUTE", weather.get('today_min') or 0, weather.get('today_max') or 0,
                  weather.get('today_description'))
    if weather.get('tomorrow_min') is None or weather.get('tomorrow_max') is None:
        _info_card(draw, xs[2], "MORGEN", "Keine Daten")
    else:
        _weather_card(draw, xs[2], "MORGEN", weather.get('tomorrow_min'), weather.get('tomorrow_max'),
                      weather.get('tomorrow_description'))

    # 3. Details bar
    bar_x, bar_y, bar_w, bar_h = MARGIN, 205, 420, 25
    draw.rectangle(_box(bar_x, bar_y, bar_w, bar_h), outline=BLACK)
    base = bar_y + 18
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
    draw.text((MARGIN, 270), "TERMINE", font=large_bold, fill=BLACK, anchor="ls")
    y = 295
    bottom = H - 60
    valid_events = [e for e in events if e.get('start') is not None and _clean(e.get('title'))]
    if calendar_error:
        draw.rectangle(_box(MARGIN, y, 420, 60), outline=BLACK, width=2)
        if calendar_error == 'not_configured':
            draw.text((W // 2, y + 26), "Kalender nicht eingerichtet", font=small_bold, fill=BLACK, anchor="ms")
            draw.text((W // 2, y + 48), "Bitte im Webinterface einrichten", font=small, fill=BLACK, anchor="ms")
        else:
            attempt = datetime.fromtimestamp(ts, DISPLAY_TZ).strftime("%H:%M")
            draw.text((W // 2, y + 26), "Kalender nicht erreichbar", font=small_bold, fill=BLACK, anchor="ms")
            draw.text((W // 2, y + 48), f"Letzter Versuch {attempt}", font=small, fill=BLACK, anchor="ms")
    elif not valid_events:
        draw.rectangle(_box(MARGIN, y, 420, 40), outline=BLACK)
        draw.text((W // 2, y + 25), "Keine Termine heute", font=small, fill=BLACK, anchor="ms")
    else:
        today = now_local.date()
        last_date: Optional[date] = None
        drawn = 0
        for event in valid_events[:8]:
            start = event['start']
            all_day = bool(event.get('all_day'))
            if all_day:
                event_date = start.astimezone(pytz.UTC).date()
            else:
                event_date = start.astimezone(DISPLAY_TZ).date()
            needs_header = event_date != last_date
            required = (28 if needs_header else 0) + 40
            if y + required > bottom:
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
            draw.text((110, y + (18 if loc else 25)), title, font=small_bold, fill=BLACK, anchor="ls")
            if loc:
                draw.text((110, y + 32), f"@ {loc}", font=small, fill=BLACK, anchor="ls")
            y += 50
            drawn += 1
        remaining = len(valid_events) - drawn
        if remaining > 0 and y < bottom:
            draw.text((MARGIN, y), f"+ {remaining} weitere...", font=small, fill=BLACK, anchor="ls")

    # 5. Footer
    footer_y = H - 25
    draw.line((MARGIN, 755, W - MARGIN, 755), fill=BLACK)
    draw.text((MARGIN, footer_y), "PAULANDER", font=small, fill=BLACK, anchor="ls")
    hhmm = datetime.fromtimestamp(ts, DISPLAY_TZ).strftime("%H:%M")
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
        'today_min': 3.2,
        'today_max': 9.6,
        'today_description': "Überwiegend bewölkt",
        'tomorrow_min': -1.0,
        'tomorrow_max': 5.0,
        'tomorrow_description': "Schnee",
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
        timed(next_year, 12, 0, "Jahrestermin"),
    ]
    return weather, events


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

    for path, image in ((out, full), (empty_path, empty), (panel_path, panel), (error_path, error)):
        print(f"✓ {path} ({image.size[0]}x{image.size[1]})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
