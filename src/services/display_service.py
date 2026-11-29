import os
from PIL import Image
import numpy as np
from datetime import datetime
from typing import Dict, Any, List, Optional
from io import BytesIO
from google import genai
from google.genai import types
from google.genai import errors as genai_errors
import tempfile
import threading
import time
import random
import re
import pytz
import httpx2 as httpx  # google-genai 3 uses httpx2 for transport errors; httpx2 keeps the httpx names
from src.services.config_service import ConfigService
from src.services.weather_service import WeatherService
from src.services.calendar_service import CalendarService, CalendarError, CalendarNotConfigured
from src.services.weather_translations import translate_weather_description, translate_ui_text
from src.services.epd_hardware import get_panel, panel_status
from src.services.bw_renderer import render_bw_image, to_panel_image

BW_PREVIEW_FILE = 'bw_display.png'

# Gemini models for the daily color image. Chosen for cost: the prompt-writing step is easy,
# so the lite model is enough; the image model receives a finished, detailed prompt, so it
# needs only minimal thinking (thinking tokens are billed).
PROMPT_MODEL = "gemini-3.5-flash-lite"
PROMPT_THINKING_LEVEL = types.ThinkingLevel.MEDIUM
IMAGE_MODEL = "gemini-nano-banana-2.1"
IMAGE_THINKING_LEVEL = types.ThinkingLevel.MINIMAL
IMAGE_SIZE = "1K"

# How far ahead the B/W panel looks for events. Wider than the web UI's list (7 days) on
# purpose: the panel shows what fits and counts the rest as "+ N weitere...".
BW_CALENDAR_DAYS_AHEAD = 14

# One in-flight refresh per panel type, shared by the API and scheduler instances: a second
# Gemini generation on a small device costs money and memory and gains nothing.
_REFRESH_GUARDS = {'color': threading.Lock(), 'bw': threading.Lock()}


class RefreshAlreadyRunning(Exception):
    """Raised by update_*_display when a refresh of that panel type is already in flight"""

class DisplayService:
    def __init__(self):
        self.config_service = ConfigService()
        self.weather_service = WeatherService()
        self.calendar_service = CalendarService()
        
        # Display dimensions
        self.COLOR_WIDTH = 800
        self.COLOR_HEIGHT = 480
        
        # Data caching for B&W display
        self.cached_weather_data = None
        self.cached_calendar_data = None
        self.calendar_error: Optional[str] = None  # None, 'unreachable' or 'not_configured'
        self.calendar_attempt: Optional[int] = None  # time of the last calendar fetch
        self.last_api_fetch = 0
        self.API_CACHE_DURATION = 1500  # 25 min: every :00/:30 run fetches fresh data
        
        # Don't load the display module during init - wait until actually needed
        print("Display service initialized (hardware will be loaded on first use)")
    
    def get_status(self) -> Dict[str, str]:
        """Get display status"""
        color_status = panel_status('color')
        bw_status = panel_status('bw')
        
        return {
            'color': color_status,
            'bw': bw_status,
            'last_color_refresh': self._get_last_refresh_time('color'),
            'last_bw_refresh': self._get_last_refresh_time('bw')
        }
    
    def get_output_image_path(self, display_type: str) -> Optional[str]:
        """Return the absolute path to the latest rendered image.

        'color' -> the dithered AI image sent to the color panel.
        'bw' -> the portrait preview of the B&W layout.
        Returns None for any other type, or if no image has been rendered yet.
        """
        if display_type == 'color':
            filename = 'debug_generated_image.png'
        elif display_type == 'bw':
            filename = BW_PREVIEW_FILE
        else:
            return None
        path = os.path.abspath(filename)
        return path if os.path.exists(path) else None

    def _get_last_refresh_time(self, display_type: str) -> str:
        """Get last refresh time from file"""
        filename = f"last_refresh_{display_type}.txt"
        try:
            if os.path.exists(filename):
                with open(filename, 'r') as f:
                    return f.read().strip()
        except:
            pass
        return "Never"
    
    def _set_last_refresh_time(self, display_type: str):
        """Set last refresh time to file"""
        filename = f"last_refresh_{display_type}.txt"
        try:
            with open(filename, 'w') as f:
                f.write(datetime.now().isoformat())
        except:
            pass
    
    def refresh_display(self, display_type: str = 'both') -> Dict[str, Any]:
        """Refresh display(s); a panel type that is already refreshing is skipped, not queued"""
        result = {'success': True, 'messages': [], 'refreshed': [], 'skipped': [], 'failed': []}
        
        for kind, label, update in (('color', 'Color', self.update_color_display),
                                    ('bw', 'B&W', self.update_bw_display)):
            if display_type not in (kind, 'both'):
                continue
            try:
                update()
                result['refreshed'].append(kind)
                result['messages'].append(f'{label} display refreshed successfully')
            except RefreshAlreadyRunning:
                result['success'] = False
                result['skipped'].append(kind)
                result['messages'].append(f'{label} display refresh already running')
            except Exception as e:
                result['success'] = False
                result['failed'].append(kind)
                result['messages'].append(f'{label} display refresh failed: {str(e)}')
        
        return result
    
    def update_color_display(self):
        """Update the color e-ink display with AI-generated image (one at a time, see RefreshAlreadyRunning)"""
        if not _REFRESH_GUARDS['color'].acquire(blocking=False):
            raise RefreshAlreadyRunning('color')
        try:
            self._update_color_display()
        finally:
            _REFRESH_GUARDS['color'].release()
    
    def _update_color_display(self):
        try:
            print("=== Starting color display update ===")
            
            # Generate AI image based on today's events and weather
            print("Generating AI image...")
            image = self.generate_daily_image()
            print(f"✓ Image generated: {image.size[0]}x{image.size[1]} pixels, mode: {image.mode}")
            
            # Rotate image by 180 degrees for display orientation
            print("Rotating image 180 degrees...")
            image = image.rotate(180)
            print(f"✓ Image rotated: {image.size[0]}x{image.size[1]} pixels, mode: {image.mode}")
            
            panel = get_panel('color')
            if panel:
                print("Hardware display detected, refreshing color panel...")
                try:
                    panel.show(image)
                    print("✓ Color display updated successfully")
                except Exception as panel_error:
                    filename = 'color_display_output_gpio_error.png'
                    image.save(filename)
                    print(f"✓ Image saved as {filename} due to display error")
                    raise Exception(f"Display hardware error: {panel_error}")
            else:
                filename = 'color_display_output.png'
                image.save(filename)
                print(f"✓ Color display mocked - image saved as {filename}")
                print(f"  Image details: {image.size[0]}x{image.size[1]} pixels, {image.mode} mode")
            
            self._set_last_refresh_time('color')
            print("✓ Last refresh time updated")
            print("=== Color display update completed ===")
            
        except Exception as e:
            print(f"✗ Color display update failed: {str(e)}")
            import traceback
            print(f"Traceback: {traceback.format_exc()}")
            raise Exception(f"Color display update failed: {str(e)}")
    
    def update_bw_display(self):
        """Render weather and calendar with Pillow and refresh the B&W panel (one at a time)"""
        if not _REFRESH_GUARDS['bw'].acquire(blocking=False):
            raise RefreshAlreadyRunning('bw')
        try:
            self._update_bw_display()
        finally:
            _REFRESH_GUARDS['bw'].release()
    
    def _update_bw_display(self):
        try:
            print("=== Starting B&W display update ===")
            
            current_time = time.time()
            if (current_time - self.last_api_fetch) >= self.API_CACHE_DURATION:
                print("Fetching fresh data from APIs...")
                self._fetch_and_cache_data()
                self._fetch_calendar_data()
                self.last_api_fetch = current_time
            else:
                print("Using cached data (API cache still valid)")

            portrait = render_bw_image(self.cached_weather_data, self.cached_calendar_data, datetime.now(pytz.UTC),
                                      calendar_error=self.calendar_error, calendar_attempt=self.calendar_attempt)
            self._save_png_atomic(portrait, BW_PREVIEW_FILE)
            print(f"✓ B&W image rendered ({portrait.size[0]}x{portrait.size[1]}) and saved as {BW_PREVIEW_FILE}")

            panel = get_panel('bw')
            if panel:
                panel.show(to_panel_image(portrait))
            else:
                print(f"✓ B&W display mocked - image saved as {BW_PREVIEW_FILE}")

            self._set_last_refresh_time('bw')
            print("✓ B&W display update completed")

        except Exception as e:
            print(f"✗ B&W display update failed: {e}")
            raise Exception(f"B&W display update failed: {str(e)}")
    
    def _save_png_atomic(self, image: Image.Image, path: str) -> None:
        """Write to a temp file and rename, so the web preview never reads a half-written PNG"""
        # unique temp name, so a leftover temp file from a crashed run never collides
        fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path) or '.', prefix=f"{os.path.basename(path)}.",
                                        suffix='.tmp')
        try:
            with os.fdopen(fd, 'wb') as f:
                image.save(f, format='PNG')
            os.replace(tmp_path, path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def _fetch_and_cache_data(self):
        """Fetch fresh weather data from the API and cache it"""
        try:
            # Fetch enhanced weather data (current temp, today min/max, tomorrow forecast)
            print("Fetching enhanced weather data...")
            weather = self.weather_service.get_enhanced_weather_for_display()
            
            # Also fetch current weather for additional data (humidity, wind, icon)
            print("Fetching current weather details for modern display...")
            current_weather = self.weather_service.get_current_weather()
            
            if weather.get('error') or current_weather.get('error'):
                # the weather service returns a zero-filled dict instead of raising: never cache
                # that as fresh data, keep the previous cache (and its timestamp) if there is one
                raise RuntimeError("weather service returned an error result")
            
            # Translate weather descriptions to German before caching
            current_desc = weather.get('current_description', 'N/A')
            today_desc = weather.get('today_description', 'N/A')
            tomorrow_desc = weather.get('tomorrow_description', 'N/A') if weather.get('tomorrow_description') else None
            
            self.cached_weather_data = {
                'current_temperature': weather.get('current_temperature', 0.0),
                'current_description': translate_weather_description(current_desc)[:63],  # Translate and limit to 63 chars
                'today_min': weather.get('today_min', 0.0),
                'today_max': weather.get('today_max', 0.0),
                'today_description': translate_weather_description(today_desc)[:63],  # Translate and limit
                'tomorrow_min': weather.get('tomorrow_min'),
                'tomorrow_max': weather.get('tomorrow_max'),
                'tomorrow_description': translate_weather_description(tomorrow_desc)[:63] if tomorrow_desc else None,  # Translate if available
                'current_condition_id': weather.get('current_condition_id'),
                'current_icon': weather.get('current_icon'),
                'today_condition_id': weather.get('today_condition_id'),
                'today_icon': weather.get('today_icon'),
                'tomorrow_condition_id': weather.get('tomorrow_condition_id'),
                'tomorrow_icon': weather.get('tomorrow_icon'),
                'location': (weather.get('location') or '')[:31],  # Limit to 31 chars
                # Enhanced data for modern display (no icons)
                'humidity': int(current_weather.get('humidity', 0)),
                'wind_speed': float(current_weather.get('wind_speed', 0.0)),
                'timestamp': int(time.time())
            }
            print(f"✓ Enhanced weather cached:")
            print(f"  Current: {self.cached_weather_data['current_temperature']}°C, {self.cached_weather_data['current_description']}")
            print(f"  Today: {self.cached_weather_data['today_min']}-{self.cached_weather_data['today_max']}°C, {self.cached_weather_data['today_description']}")
            if self.cached_weather_data['tomorrow_min'] is not None:
                print(f"  Tomorrow: {self.cached_weather_data['tomorrow_min']}-{self.cached_weather_data['tomorrow_max']}°C, {self.cached_weather_data['tomorrow_description']}")
            print(f"  Modern data: Humidity={self.cached_weather_data.get('humidity', 0)}%, Wind={self.cached_weather_data.get('wind_speed', 0)}m/s")
            
        except Exception as e:
            print(f"✗ Error fetching API data: {e}")
            import traceback
            print(f"Full traceback: {traceback.format_exc()}")
            
            # Keep the previous cache with its old timestamp so the panel shows its real age;
            # without one the renderer shows "Keine Daten" instead of made-up values.
            if self.cached_weather_data:
                print("Keeping previously cached weather data")
    
    def _fetch_calendar_data(self):
        """Fetch calendar events; failures are reported through calendar_error, never raised"""
        # Fetch calendar data
        print("Fetching calendar events...")
        self.calendar_error = None
        self.calendar_attempt = int(time.time())
        cached = []
        try:
            events = self.calendar_service.get_upcoming_events(days_ahead=BW_CALENDAR_DAYS_AHEAD)
            for event in events or []:
                event_start = event.get('start')
                title = event.get('title', '')
                if event_start is None or not title:
                    continue
                cached.append({
                    'title': title,
                    'location': event.get('location') or '',
                    'start': event_start,
                    'all_day': bool(event.get('all_day', False)),
                })
        except CalendarNotConfigured:
            cached = []
            self.calendar_error = 'not_configured'
            print("✗ Calendar not configured")
        except CalendarError:
            cached = []
            self.calendar_error = 'unreachable'
            print("✗ Calendar not reachable")
        except Exception as e:
            cached = []
            self.calendar_error = 'unreachable'
            print(f"✗ Calendar fetch failed: {type(e).__name__}")
        
        self.cached_calendar_data = cached

        print(f"✓ Calendar cached: {len(self.cached_calendar_data)} events")

    def generate_daily_image(self) -> Image.Image:
        """Generate AI image based on calendar events and weather"""
        print("=== Starting daily image generation ===")
        
        # Get today's data
        print("Fetching weather data...")
        weather_summary = self.weather_service.get_weather_summary_for_ai()
        print(f"✓ Weather summary: {weather_summary}")
        
        print("Fetching calendar events...")
        events = self.calendar_service.get_today_events()
        print(f"✓ Found {len(events)} events for today")
        
        # Generate image with Gemini
        gemini_api_key = self.config_service.get('gemini_api_key')
        
        if not gemini_api_key:
            raise ValueError("Gemini API key is required for image generation")
            
        print("✓ Gemini API key found, attempting AI image generation...")
        result = self._generate_gemini_image(weather_summary, events)
        print("✓ AI image generation completed successfully")
        return result
    
    @staticmethod
    def _log_gemini_usage(step: str, response) -> None:
        """Log token counts of one Gemini call (no content), to compute real cost from the journal"""
        usage = getattr(response, 'usage_metadata', None)
        if usage is None:
            print(f"Gemini usage ({step}): not reported")
            return
        print(
            f"Gemini usage ({step}): "
            f"prompt_tokens={getattr(usage, 'prompt_token_count', None)} "
            f"candidates_tokens={getattr(usage, 'candidates_token_count', None)} "
            f"thoughts_tokens={getattr(usage, 'thoughts_token_count', None)} "
            f"total_tokens={getattr(usage, 'total_token_count', None)}"
        )

    def _generate_gemini_image(self, weather_summary: str, events: List[Dict]) -> Image.Image:
        """Generate image using Gemini API with two-step process"""
        gemini_api_key = self.config_service.get('gemini_api_key')
        print(f"Starting Gemini image generation process...")
        print(f"Weather summary: {weather_summary}")
        print(f"Events count: {len(events)}")
        
        # Step 1: Generate detailed prompt using the prompt model
        prompt_generation_text = self._create_prompt_generation_request(weather_summary, events)
        print(f"Step 1: Generating detailed prompt with {PROMPT_MODEL}...")
        
        try:
            # Configure the new Gemini client
            client = genai.Client(
                api_key=gemini_api_key,
                # google-genai 3 defaults to API v1; keep v1beta, which the configured models were chosen on
                http_options=types.HttpOptions(timeout=300_000, api_version='v1beta')
            )

            print(f"Gemini client configured successfully")
            
            # Generate the detailed prompt with retry logic
            print(f"Calling {PROMPT_MODEL} for prompt generation...")
            prompt_response = self._retry_gemini_api_call(
                client.models.generate_content,
                model=PROMPT_MODEL,
                contents=[prompt_generation_text],
                config=types.GenerateContentConfig(
                    thinking_config=types.ThinkingConfig(thinking_level=PROMPT_THINKING_LEVEL)
                )
            )
            
            self._log_gemini_usage("prompt", prompt_response)
            detailed_prompt = prompt_response.text.strip()
            print(f"✓ Step 1 completed - Generated prompt: {detailed_prompt}")
            
            # Step 2: Generate image using the detailed prompt with retry logic
            print(f"Step 2: Generating image with {IMAGE_MODEL}...")
            print(f"Using prompt: {detailed_prompt[:100]}...")
            
            image_response = self._retry_gemini_api_call(
                client.models.generate_content,
                model=IMAGE_MODEL,
                contents=[detailed_prompt],
                config=types.GenerateContentConfig(
                    image_config=types.ImageConfig(image_size=IMAGE_SIZE),
                    thinking_config=types.ThinkingConfig(thinking_level=IMAGE_THINKING_LEVEL)
                )
            )
            
            print(f"✓ Gemini API call completed, processing response...")
            self._log_gemini_usage("image", image_response)
            print(f"Response object type: {type(image_response)}")
            print(f"Response candidates count: {len(image_response.candidates) if hasattr(image_response, 'candidates') else 'No candidates'}")
            
            if hasattr(image_response, 'candidates') and image_response.candidates:
                candidate = image_response.candidates[0]
                print(f"First candidate content parts count: {len(candidate.content.parts) if hasattr(candidate.content, 'parts') else 'No parts'}")
                
                # Extract and process the generated image
                for i, part in enumerate(candidate.content.parts):
                    print(f"Processing part {i+1}: type={type(part)}")
                    if getattr(part, 'thought', None):
                        # interim thought parts (text or image) are never the final image
                        continue
                    if hasattr(part, 'inline_data') and part.inline_data is not None:
                        print(f"✓ Found inline image data in part {i+1}")
                        print(f"Image data size: {len(part.inline_data.data)} bytes")
                        print(f"Image mime type: {getattr(part.inline_data, 'mime_type', 'unknown')}")
                        
                        try:
                            image = Image.open(BytesIO(part.inline_data.data))
                            print(f"✓ Image loaded successfully: {image.size[0]}x{image.size[1]} pixels, mode: {image.mode}")
                            
                            # Resize and crop to fit 800x480 display
                            print(f"Resizing and cropping image to {self.COLOR_WIDTH}x{self.COLOR_HEIGHT}...")
                            resized_image = self._resize_and_crop_image(image, self.COLOR_WIDTH, self.COLOR_HEIGHT)
                            print(f"✓ Image resized successfully")
                            
                            # Apply Floyd-Steinberg dithering for e-ink display
                            print(f"Applying Floyd-Steinberg dithering...")
                            dithered_image = self._apply_floyd_steinberg_dithering(resized_image)
                            print(f"✓ Dithering completed successfully")
                            
                            # Save debug copy
                            dithered_image.save('debug_generated_image.png')
                            print(f"✓ Debug image saved as debug_generated_image.png")
                            
                            return dithered_image
                            
                        except Exception as img_error:
                            print(f"✗ Error processing image data: {img_error}")
                            continue
                    else:
                        print(f"Part {i+1} has no inline_data or inline_data is None")
                        if hasattr(part, 'text'):
                            print(f"Part {i+1} contains text: {(part.text or '')[:100]}...")
            else:
                print(f"✗ No candidates found in response")
            
            # If no image was generated, raise an error
            print("✗ No image generated from Gemini API")
            raise RuntimeError("Failed to generate image from Gemini API response")
            
        except Exception as e:
            print(f"✗ Gemini image generation error: {e}")
            print(f"Exception type: {type(e)}")
            import traceback
            print(f"Traceback: {traceback.format_exc()}")
            raise
    
    # Matches {random:a|b|c} placeholders. The body may contain spaces, commas
    # and pipes, but no braces, so it never swallows other {variable} fields.
    _RANDOM_PLACEHOLDER_RE = re.compile(r'\{random:([^{}]+)\}', re.IGNORECASE)

    def _resolve_random_placeholders(self, text: str) -> str:
        """Resolve {random:a|b|c} placeholders by picking one option at random.

        This runs before the regular .format() substitution so the generated
        prompt varies from day to day (e.g. the protagonist's clothing colour),
        instead of the LLM defaulting to the first listed option every time.

        Syntax:
          {random:bordeaux red|pink|violet}      -> uniform pick
          {random:bordeaux red*3|pink|violet*1}  -> weighted pick (default 1)

        Each placeholder is resolved independently, so a template may contain
        several of them. Whitespace around options is trimmed and empty options
        are ignored.
        """
        def _pick(match: 're.Match') -> str:
            choices: List[str] = []
            weights: List[float] = []
            for raw_option in match.group(1).split('|'):
                option = raw_option.strip()
                if not option:
                    continue
                weight = 1.0
                weight_match = re.search(r'\*\s*([0-9]+(?:\.[0-9]+)?)\s*$', option)
                if weight_match:
                    weight = float(weight_match.group(1))
                    option = option[:weight_match.start()].strip()
                if not option:
                    continue
                choices.append(option)
                weights.append(weight)

            if not choices:
                # Nothing usable inside the braces - leave the original intact.
                return match.group(0)

            chosen = random.choices(choices, weights=weights, k=1)[0]
            print(f"🎲 Random placeholder resolved: one of {choices} -> '{chosen}'")
            return chosen

        return self._RANDOM_PLACEHOLDER_RE.sub(_pick, text)

    def _create_prompt_generation_request(self, weather_summary: str, events: List[Dict]) -> str:
        """Create the prompt generation request for Gemini"""
        # Get today's date
        today_date = datetime.now().strftime("%Y-%m-%d")
        
        # Format calendar events
        event_texts = []
        if events:
            for event in events[:3]:  # Limit to 3 events
                if event['title']:
                    event_text = event['title']
                    if event['location']:
                        event_text += f" ({event['location']})"
                    # Add time if available
                    if event.get('start'):
                        try:
                            time_str = event['start'].strftime("%I%p").lower()
                            event_text += f" {time_str}"
                        except:
                            pass
                    event_texts.append(event_text)
        
        events_text = "\n".join([f"- {event}" for event in event_texts]) if event_texts else "- No events scheduled"
        
        # Get the configurable prompt template from config
        prompt_template = self.config_service.get('ai_prompt_template')
        if not prompt_template:
            # Fallback to default template if not configured
            prompt_template = self.config_service.default_config['ai_prompt_template']
        
        # Resolve {random:a|b|c} placeholders first so each generation can pick
        # a different option (must happen before .format(), which would choke on
        # the unknown 'random' field otherwise).
        prompt_template = self._resolve_random_placeholders(prompt_template)

        # Replace variables in the template
        prompt_request = prompt_template.format(
            today_date=today_date,
            weather_summary=weather_summary,
            events_text=events_text
        )

        return prompt_request
    
    def _resize_and_crop_image(self, image: Image.Image, target_width: int, target_height: int) -> Image.Image:
        """Resize and crop image to fit target dimensions, cropping from center"""
        # Calculate the aspect ratios
        original_width, original_height = image.size
        target_ratio = target_width / target_height
        original_ratio = original_width / original_height
        
        if original_ratio > target_ratio:
            # Image is wider than target, crop width from center
            new_height = original_height
            new_width = int(original_height * target_ratio)
            left = (original_width - new_width) // 2
            top = 0
            right = left + new_width
            bottom = original_height
        else:
            # Image is taller than target, crop height from center
            new_width = original_width
            new_height = int(original_width / target_ratio)
            left = 0
            top = (original_height - new_height) // 2
            right = original_width
            bottom = top + new_height
        
        # Crop the image from center
        cropped_image = image.crop((left, top, right, bottom))
        
        # Resize to exact target dimensions
        final_image = cropped_image.resize((target_width, target_height), Image.Resampling.LANCZOS)
        
        return final_image
    
    def _apply_floyd_steinberg_dithering(self, image: Image.Image) -> Image.Image:
        """Apply highly optimized vectorized Floyd-Steinberg dithering for e-ink display"""
        import time
        start_time = time.time()
        
        # Define the 6 colors supported by the e-ink display (RGB values)
        eink_colors = np.array([
            [0, 0, 0],       # Black
            [255, 255, 255], # White
            [255, 0, 0],     # Red
            [0, 255, 0],     # Green
            [0, 0, 255],     # Blue
            [255, 255, 0],   # Yellow
        ], dtype=np.float32)
        
        # Pre-compute Floyd-Steinberg weights as constants
        WEIGHT_RIGHT = 7.0 / 16.0      # 0.4375
        WEIGHT_BOTTOM_LEFT = 3.0 / 16.0 # 0.1875  
        WEIGHT_BOTTOM = 5.0 / 16.0      # 0.3125
        WEIGHT_BOTTOM_RIGHT = 1.0 / 16.0 # 0.0625
        
        # Convert image to RGB if not already
        if image.mode != 'RGB':
            image = image.convert('RGB')
        
        # Convert to numpy array for easier manipulation
        img_array = np.array(image, dtype=np.float32)
        height, width = img_array.shape[:2]
        
        print(f"Starting vectorized Floyd-Steinberg dithering on {width}x{height} image...")
        
        # Highly optimized Floyd-Steinberg dithering
        # Process row by row to maintain error propagation order
        for y in range(height):
            # Process entire row pixels for closest color finding (vectorized)
            row_pixels = img_array[y].reshape(-1, 3)  # Shape: (width, 3)
            
            # Vectorized distance calculation for entire row
            # Broadcasting: (width, 1, 3) - (1, 6, 3) -> (width, 6, 3) -> (width, 6)
            pixel_distances = np.sum((row_pixels[:, np.newaxis, :] - eink_colors[np.newaxis, :, :]) ** 2, axis=2)
            closest_indices = np.argmin(pixel_distances, axis=1)
            new_row_pixels = eink_colors[closest_indices]
            
            # Calculate quantization errors for entire row
            row_errors = row_pixels - new_row_pixels
            
            # Process each pixel in the row for error distribution
            for x in range(width):
                # Update current pixel
                img_array[y, x] = new_row_pixels[x]
                
                # Get quantization error for current pixel
                quant_error = row_errors[x]
                
                # Optimized error distribution with pre-computed weights
                # Right pixel (x+1, y)
                if x + 1 < width:
                    img_array[y, x + 1] += quant_error * WEIGHT_RIGHT
                
                # Bottom row pixels (only if next row exists)
                if y + 1 < height:
                    # Bottom-left (x-1, y+1)
                    if x > 0:
                        img_array[y + 1, x - 1] += quant_error * WEIGHT_BOTTOM_LEFT
                    
                    # Bottom (x, y+1)
                    img_array[y + 1, x] += quant_error * WEIGHT_BOTTOM
                    
                    # Bottom-right (x+1, y+1)
                    if x + 1 < width:
                        img_array[y + 1, x + 1] += quant_error * WEIGHT_BOTTOM_RIGHT
        
        # Clamp values to valid range and convert back to PIL Image
        img_array = np.clip(img_array, 0, 255).astype(np.uint8)
        
        end_time = time.time()
        print(f"✓ Vectorized dithering completed in {end_time - start_time:.2f} seconds")
        
        return Image.fromarray(img_array, 'RGB')
    
    def _retry_gemini_api_call(self, func, *args, max_retries=3, initial_delay=1.0, **kwargs):
        """
        Retry Gemini API calls with exponential backoff on timeouts, transport errors and
        transient API status codes (408/429/5xx)
        
        Args:
            func: The function to call
            *args: Arguments to pass to the function
            max_retries: Maximum number of retry attempts (default: 3)
            initial_delay: Initial delay in seconds (default: 1.0)
            **kwargs: Keyword arguments to pass to the function
            
        Returns:
            The result of the successful function call
            
        Raises:
            The last exception encountered if all retries fail
        """
        last_exception = None
        delay = initial_delay
        
        for attempt in range(max_retries + 1):  # +1 for initial attempt
            try:
                print(f"Gemini API call attempt {attempt + 1}/{max_retries + 1}")
                return func(*args, **kwargs)
                
            except httpx.TimeoutException as e:
                last_exception = e
                if attempt < max_retries:
                    print(f"✗ Gemini API timeout (attempt {attempt + 1}): {type(e).__name__}: {e}")
                    print(f"Retrying in {delay:.1f} seconds...")
                    time.sleep(delay)
                    delay *= 2  # Exponential backoff
                else:
                    print(f"✗ Gemini API timeout after {max_retries + 1} attempts: {type(e).__name__}: {e}")
                    raise e
                    
            except httpx.HTTPError as e:
                last_exception = e
                if attempt < max_retries:
                    print(f"✗ Gemini API HTTP error (attempt {attempt + 1}): {type(e).__name__}: {e}")
                    print(f"Retrying in {delay:.1f} seconds...")
                    time.sleep(delay)
                    delay *= 2  # Exponential backoff
                else:
                    print(f"✗ Gemini API HTTP error after {max_retries + 1} attempts: {type(e).__name__}: {e}")
                    raise e
                    
            except genai_errors.APIError as e:
                # google-genai raises APIError (not httpx HTTPStatusError) for HTTP error responses.
                # Log code and type here; the caller's handler logs the full error.
                last_exception = e
                if e.code in (408, 429, 500, 502, 503, 504):
                    if attempt < max_retries:
                        # quota windows and overload outlast a few seconds; this is a daily job
                        delay = max(delay, 10.0)
                        print(f"✗ Gemini API error (attempt {attempt + 1}): {type(e).__name__} code={e.code}")
                        print(f"Retrying in {delay:.1f} seconds...")
                        time.sleep(delay)
                        delay *= 2  # Exponential backoff
                    else:
                        print(f"✗ Gemini API error after {max_retries + 1} attempts: {type(e).__name__} code={e.code}")
                        raise e
                else:
                    print(f"✗ Gemini API non-retryable error: {type(e).__name__} code={e.code}")
                    raise e

            except Exception as e:
                # For non-timeout/non-HTTP errors, don't retry
                print(f"✗ Gemini API non-retryable error: {type(e).__name__}: {e}")
                raise e
        
        # This should never be reached, but just in case
        if last_exception:
            raise last_exception
