"""Current regional weather; missing observations never masquerade as clear skies."""
import math
import os
import time
from threading import Lock
from datetime import datetime, timezone
import httpx

_cache = {}
_lock = Lock()

def get_weather_features(lat, lon):
    fallback = dict(known=False, rain=0., humidity=0., condition='unknown', bad_weather=False,
                    source='OpenWeatherMap', observed_at=None, message='Chưa có dữ liệu thời tiết; không cộng điểm thời tiết.')
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        return fallback
    api_key = os.getenv('OPENWEATHER_API_KEY', '').strip()
    if not api_key: return fallback
    key = (round(lat, 2), round(lon, 2))
    with _lock:
        cached = _cache.get(key)
        if cached and cached[0] > time.monotonic(): return dict(cached[1])
    result = fallback
    try:
        response = httpx.get('https://api.openweathermap.org/data/2.5/weather',
            params=dict(lat=lat, lon=lon, appid=api_key, units='metric', lang='vi'), timeout=3.)
        response.raise_for_status()
        data = response.json()
        rain = float(data.get('rain', {}).get('1h', 0))
        humidity = float(data['main']['humidity'])
        code = int(data['weather'][0]['id'])
        observed = datetime.fromtimestamp(float(data['dt']), timezone.utc)
        age = (datetime.now(timezone.utc)-observed).total_seconds()
        if not all(math.isfinite(v) for v in (rain, humidity)) or rain < 0 or not 0 <= humidity <= 100 or not -300 <= age <= 7200:
            raise ValueError('Invalid or stale weather')
        result = dict(known=True, rain=rain, humidity=humidity,
            condition=str(data['weather'][0]['description'])[:160], bad_weather=200 <= code < 700,
            source='OpenWeatherMap', observed_at=observed.isoformat(), message='Thời tiết hiện tại; không phải dự báo thời tiết từng mốc.')
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, OverflowError):
        pass  # Do not log URLs containing appid.
    with _lock:
        if len(_cache) >= 256: _cache.pop(next(iter(_cache)))
        _cache[key] = (time.monotonic()+600, dict(result))
    return result

def weather_vector(weather):
    """Versioned auxiliary features, separate from existing trained feature matrices."""
    return [float(weather['rain']), float(weather['humidity'])/100,
            float(weather['bad_weather']), float(weather['known'])]

def weather_warning(weather):
    features = weather_vector(weather)
    return min(.15, features[0]*.02 + .03*features[2]) if features[3] else 0.
