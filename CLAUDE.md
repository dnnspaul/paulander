# Paulander
## General
Paulander is a flask app running on a Raspberry Pi Zero 2 W that drives two e-ink displays directly over SPI:
a 7.3" color display on SPI0 and a 7.5" black and white display on SPI1. See the "Wiring" section in README.md for the exact pins.

The color display is used to show a daily AI-generated image (from Gemini)based on a prompt that includes the todays calendar events and the weather.
The black and white display is used to show the weather and upcomingcalendar events.

Paulander runs unattended, so everything needs to be very robust with automatic restarts in case of crashes.

## Hardware
- Raspberry Pi Zero 2 WH [Amazon](https://amzn.to/3V2a7Xa)
- Display 1: [Waveshare 7.5" black and white e-ink display (800x480](https://amzn.to/41QK9cH))
- Display 2: [Waveshare 7.3" color e-ink display (800x480)](https://www.amazon.de/dp/B0D9K193FY)

## Hardware Documentation
- Black and white display: E-Ink Python Example: https://raw.githubusercontent.com/waveshareteam/e-Paper/refs/heads/master/RaspberryPi_JetsonNano/python/lib/waveshare_epd/epd7in5_V2.py
- Black and white display: E-Ink Documentation: https://www.waveshare.com/wiki/7.5inch_e-Paper_HAT_Manual#Working_With_Raspberry_Pi
- Color display: E-Ink Python Example: https://github.com/waveshareteam/e-Paper/blob/master/RaspberryPi_JetsonNano/python/examples/epd_7in3e_test.py
- Color display: E-Ink Documentation: https://www.waveshare.com/wiki/7.3inch_e-Paper_HAT_(E)_Manual#Working_With_Raspberry_Pi

## Software
Paulander is a flask app serving a small web app to the end-user to setup the calendar authentication and set the weather location.
The flask app serves the backend that will be used by VueJS in the frontend. The backend also drives both e-ink displays.
The frontend is using TailwindCSS and VueJS. It's built for mobile first and should be responsive.
The application should be started by `uv`.

### Calendar
To load the calendar data, we use the CalDAV protocol. The user needs to create an app-specific password for the iCloud account
and put it into the web interface along with the apple id.

### Weather
The weather data is fetched from the OpenWeatherMap API. The user can set the location in the web interface.

### Deployment and Testing
The application will run bare-metal on the Raspberry Pi. DON'T START THE APP ON THE DEVELOPMENT MACHINE. I WILL COMMIT AND PUSH TO GITHUB AND THEN PULL IT TO THE RASPBERRY PI.

### Black and white display
The display is fully refreshed every 30 minutes (at :00 and :30). The Raspberry Pi fetches the data from iCloud and OpenWeatherMap,
renders the layout with Pillow (`src/services/bw_renderer.py`, portrait 480x800, rotated to the panel's 800x480) and sends it
with the Waveshare `epd7in5_V2` driver over SPI1. `uv run python -m src.services.bw_renderer` renders the layout with sample data
to `bw_sample.png` without any hardware.

### Display hardware
Both displays are driven from one process through `src/services/epd_hardware.py`. The Waveshare `epdconfig` module claims GPIO pins
at import time and is shared by all drivers, so it is replaced by a stub before the drivers are imported, and every driver module
gets its own `EPDBus` (own gpiozero pins, own spidev device). Never import `waveshare_epd.epdconfig` directly. A process-wide lock
makes sure only one display refreshes at a time. `FORCE_MOCK_DISPLAY=true` skips the hardware and only writes the PNGs.

### Color display
The display is refreshed every 24 hours at 06:00 in the morning with an AI-generated image (Gemini, based on the weather and today's calendar events), dithered to the panel's six colors with Floyd-Steinberg.
I added the git submodule `github.com/waveshareteam/e-Paper` to the project. It contains the examples and the library for the display. Use `epd_7in3e_test.py` as a starting point.