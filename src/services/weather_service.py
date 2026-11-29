import requests
from typing import Dict, Any, List
from src.services.config_service import ConfigService

class WeatherService:
    def __init__(self):
        self.config_service = ConfigService()
        self.base_url = "http://api.openweathermap.org/data/2.5"
    
    def _get_api_key(self) -> str:
        """Get OpenWeather API key from config"""
        api_key = self.config_service.get('openweather_api_key')
        if not api_key:
            raise ValueError("OpenWeather API key not configured")
        return api_key
    
    def _get_location(self) -> str:
        """Get weather location from config"""
        location = self.config_service.get('weather_location', 'Berlin')
        return location
    
    def _make_request(self, endpoint: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Make API request to OpenWeather"""
        params['appid'] = self._get_api_key()
        params['units'] = 'metric'  # Use Celsius
        
        url = f"{self.base_url}/{endpoint}"
        
        try:
            response = requests.get(url, params=params, timeout=10)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            # str(e) contains the request URL including the API key, so report only the type/status
            status = getattr(getattr(e, 'response', None), 'status_code', None)
            detail = f"HTTP {status}" if status else type(e).__name__
            raise Exception(f"Weather API request failed: {detail}") from None
    
    def get_current_weather(self) -> Dict[str, Any]:
        """Get current weather data"""
        try:
            location = self._get_location()
            
            data = self._make_request('weather', {'q': location})
            
            return {
                'location': data['name'],
                'country': data['sys']['country'],
                'temperature': round(data['main']['temp']),
                'feels_like': round(data['main']['feels_like']),
                'humidity': data['main']['humidity'],
                'pressure': data['main']['pressure'],
                'description': data['weather'][0]['description'].title(),
                'main': data['weather'][0]['main'],
                'icon': data['weather'][0]['icon'],
                'condition_id': data['weather'][0]['id'],
                'wind_speed': round(data['wind']['speed'], 1),
                'wind_direction': data['wind'].get('deg', 0),
                'visibility': data.get('visibility', 10000) / 1000,  # Convert to km
                'uv_index': None,  # Current weather doesn't include UV index
                'timestamp': data['dt']
            }
            
        except Exception as e:
            print(f"Error fetching current weather: {e}")
            return {
                'location': 'Unknown',
                'temperature': 0,
                'feels_like': 0,
                'humidity': 0,
                'description': 'Weather data unavailable',
                'error': str(e)
            }
    
    def get_forecast(self, days: int = 5) -> Dict[str, Any]:
        """Get weather forecast"""
        try:
            location = self._get_location()
            
            data = self._make_request('forecast', {'q': location})
            
            # Process forecast data (OpenWeather gives 5-day forecast with 3-hour intervals)
            forecasts = []
            current_date = None
            daily_data = []
            
            for item in data['list']:
                forecast_date = item['dt_txt'].split(' ')[0]
                
                if current_date != forecast_date:
                    if daily_data:
                        # Process previous day's data
                        daily_forecast = self._process_daily_forecast(daily_data)
                        daily_forecast['date'] = current_date
                        forecasts.append(daily_forecast)
                    
                    current_date = forecast_date
                    daily_data = []
                
                daily_data.append(item)
            
            # Don't forget the last day
            if daily_data:
                daily_forecast = self._process_daily_forecast(daily_data)
                daily_forecast['date'] = current_date
                forecasts.append(daily_forecast)
            
            return {
                'location': data['city']['name'],
                'country': data['city']['country'],
                'forecasts': forecasts[:days]  # Limit to requested days
            }
            
        except Exception as e:
            print(f"Error fetching weather forecast: {e}")
            return {
                'location': 'Unknown',
                'forecasts': [],
                'error': str(e)
            }
    
    def _process_daily_forecast(self, day_data: List[Dict]) -> Dict[str, Any]:
        """Process 3-hourly data into daily summary"""
        if not day_data:
            return {}
        
        # Extract temperatures
        temps = [item['main']['temp'] for item in day_data]
        
        # Find the most common weather condition
        weather_counts = {}
        for item in day_data:
            weather = item['weather'][0]['main']
            weather_counts[weather] = weather_counts.get(weather, 0) + 1
        
        most_common_weather = max(weather_counts, key=weather_counts.get)
        
        # Get the corresponding description and icon
        # prefer a daytime slot: the first slot of a UTC day is usually a night one ("01n")
        matching = [item['weather'][0] for item in day_data if item['weather'][0]['main'] == most_common_weather]
        weather_item = next((w for w in matching if str(w.get('icon', '')).endswith('d')),
                            matching[0] if matching else day_data[0]['weather'][0])
        
        return {
            'temp_min': round(min(temps)),
            'temp_max': round(max(temps)),
            'temp_avg': round(sum(temps) / len(temps)),
            'humidity': round(sum(item['main']['humidity'] for item in day_data) / len(day_data)),
            'description': weather_item['description'].title(),
            'main': weather_item['main'],
            'icon': weather_item['icon'],
            'condition_id': weather_item.get('id'),
            'wind_speed': round(sum(item['wind']['speed'] for item in day_data) / len(day_data), 1)
        }
    
    def get_enhanced_weather_for_display(self) -> Dict[str, Any]:
        """Get enhanced weather data for display: current temp, today min/max, tomorrow forecast"""
        try:
            current = self.get_current_weather()
            forecast = self.get_forecast(days=2)  # Get today and tomorrow
            
            result = {
                'location': current['location'],
                'current_temperature': current['temperature'],
                'current_description': current['description'],
                'current_condition_id': current.get('condition_id'),
                'current_icon': current.get('icon'),
                'timestamp': current['timestamp']
            }
            
            if forecast['forecasts'] and len(forecast['forecasts']) >= 1:
                today_forecast = forecast['forecasts'][0]
                result.update({
                    'today_min': today_forecast['temp_min'],
                    'today_max': today_forecast['temp_max'],
                    'today_description': today_forecast['description'],
                    'today_condition_id': today_forecast.get('condition_id'),
                    'today_icon': today_forecast.get('icon')
                })
                
                # Add tomorrow's forecast if available
                if len(forecast['forecasts']) >= 2:
                    tomorrow_forecast = forecast['forecasts'][1]
                    result.update({
                        'tomorrow_min': tomorrow_forecast['temp_min'],
                        'tomorrow_max': tomorrow_forecast['temp_max'], 
                        'tomorrow_description': tomorrow_forecast['description'],
                        'tomorrow_condition_id': tomorrow_forecast.get('condition_id'),
                        'tomorrow_icon': tomorrow_forecast.get('icon')
                    })
                else:
                    # No tomorrow data available
                    result.update({
                        'tomorrow_min': None,
                        'tomorrow_max': None,
                        'tomorrow_description': 'No forecast available'
                    })
            else:
                # No forecast data available, use current weather as fallback
                result.update({
                    'today_min': current['temperature'],
                    'today_max': current['temperature'],
                    'today_description': current['description'],
                    'today_condition_id': current.get('condition_id'),
                    'today_icon': current.get('icon'),
                    'tomorrow_min': None,
                    'tomorrow_max': None,
                    'tomorrow_description': 'No forecast available'
                })
            
            return result
            
        except Exception as e:
            print(f"Error fetching enhanced weather data: {e}")
            return {
                'location': 'Unknown',
                'current_temperature': 0,
                'current_description': 'Weather data unavailable',
                'today_min': 0,
                'today_max': 0,
                'today_description': 'Data unavailable',
                'tomorrow_min': None,
                'tomorrow_max': None,
                'tomorrow_description': 'Data unavailable',
                'error': str(e)
            }

    def get_weather_summary_for_ai(self) -> str:
        """Get weather summary for AI image generation"""
        try:
            current = self.get_current_weather()
            forecast = self.get_forecast(days=1)
            
            # Use max temperature from today's forecast instead of current temp
            if forecast['forecasts']:
                today_forecast = forecast['forecasts'][0]
                summary_parts = [
                    f"Weather in {current['location']}: Expected high {today_forecast['temp_max']}°C, {today_forecast['description']}"
                ]
                if today_forecast['temp_min'] != today_forecast['temp_max']:
                    summary_parts[0] = f"Weather in {current['location']}: {today_forecast['temp_min']}-{today_forecast['temp_max']}°C, {today_forecast['description']}"
            else:
                # Fallback to current weather if forecast unavailable
                summary_parts = [
                    f"Current weather in {current['location']}: {current['temperature']}°C, {current['description']}"
                ]
            
            return ". ".join(summary_parts)
            
        except Exception as e:
            return f"Weather information unavailable: {str(e)}"