from flask import Blueprint, request, jsonify, send_file
from PIL import Image, ImageDraw
from datetime import datetime
import subprocess
import os
from src.services.calendar_service import CalendarService, CalendarNotConfigured
from src.services.weather_service import WeatherService
from src.services.config_service import ConfigService
from src.services.display_service import DisplayService

api_bp = Blueprint('api', __name__)

config_service = ConfigService()
calendar_service = CalendarService()
weather_service = WeatherService()
display_service = DisplayService()

@api_bp.route('/config', methods=['GET'])
def get_config():
    """Get current configuration"""
    try:
        config = config_service.get_config()
        return jsonify(config)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/config', methods=['POST'])
def update_config():
    """Update configuration"""
    try:
        data = request.get_json()
        config_service.update_config(data)
        return jsonify({'message': 'Configuration updated successfully'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/config/default-prompt', methods=['GET'])
def get_default_prompt():
    """Get default AI prompt template"""
    try:
        return jsonify({'ai_prompt_template': config_service.default_config['ai_prompt_template']})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/calendar/test', methods=['POST'])
def test_calendar():
    """Test calendar connection"""
    try:
        data = request.get_json()
        apple_id = data.get('apple_id')
        app_password = data.get('app_password')
        
        result = calendar_service.test_connection(apple_id, app_password)
        return jsonify({'success': result['success'], 'message': result['message']})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/calendar/events', methods=['GET'])
def get_calendar_events():
    """Get upcoming calendar events"""
    try:
        events = calendar_service.get_upcoming_events()
        return jsonify({'events': events})
    except CalendarNotConfigured:
        return jsonify({'error': 'not_configured'}), 409
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/weather', methods=['GET'])
def get_weather():
    """Get current weather data"""
    try:
        weather = weather_service.get_current_weather()
        return jsonify(weather)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/weather/forecast', methods=['GET'])
def get_weather_forecast():
    """Get weather forecast"""
    try:
        forecast = weather_service.get_forecast()
        return jsonify(forecast)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/display/refresh', methods=['POST'])
def refresh_display():
    """Manually refresh displays"""
    try:
        display_type = request.get_json().get('type', 'both')
        result = display_service.refresh_display(display_type)
        if result.get('already_running') and not any('successfully' in m for m in result['messages']):
            return jsonify({'error': 'A refresh is already running, please wait for it to finish'}), 409
        return jsonify(result)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/display/image/<display_type>', methods=['GET'])
def get_display_image(display_type):
    """Serve the latest rendered image for a display ('color' or 'bw')"""
    try:
        if display_type not in ('color', 'bw'):
            return jsonify({'error': 'Invalid display type'}), 400
        path = display_service.get_output_image_path(display_type)
        if not path:
            return jsonify({'error': 'No rendered image available yet'}), 404
        response = send_file(path, mimetype='image/png')
        # Always serve the freshest render; never let the browser cache it.
        response.headers['Cache-Control'] = 'no-store, max-age=0'
        return response
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/display/status', methods=['GET'])
def get_display_status():
    """Get display status"""
    try:
        status = display_service.get_status()
        return jsonify(status)
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/system/shutdown', methods=['POST'])
def shutdown_device():
    """Shutdown the Raspberry Pi"""
    try:
        subprocess.Popen(['sudo', 'shutdown', '-h', 'now'])
        return jsonify({'message': 'Shutdown initiated successfully'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@api_bp.route('/system/restart', methods=['POST'])
def restart_device():
    """Restart the Raspberry Pi"""
    try:
        subprocess.Popen(['sudo', 'reboot'])
        return jsonify({'message': 'Restart initiated successfully'})
    except Exception as e:
        return jsonify({'error': str(e)}), 500
